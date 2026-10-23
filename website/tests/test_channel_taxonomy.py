import json
import pytest
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).parents[1]))
from catalog_inventory import database, ingest
from channel_matching import Matcher
from channel_reference import Reference
from channel_taxonomy import content_scope, semantic_path
from channel_ai_matching import claim, apply_result
from process_channel_inventory import process, _television_media
from test_channel_matching import add, match
from test_channel_inventory import snapshot, route
from test_channel_ai_matching import answer


def reference(data, rows):
    (data / 'channel-reference.json').write_text(json.dumps({'schemaVersion': 1,
        'countries': {'RO':'Romania','CM':'Cameroon','RU':'Russia','PL':'Poland'}, 'channels': rows}), encoding='utf-8')


def item(name, country, topics=('电影',)):
    return dict(id=name.replace(' ', '') + '.' + country.lower(), name=name, aliases=[], country=country, topics=list(topics))


def path(data, channel):
    categories = {c['id']: c for c in snapshot(data)['categories']}
    result, current = [], channel['categoryId']
    while current:
        result.insert(0, categories[current]['name'])
        current = categories[current]['parentId']
    return ' / '.join(result)


def test_reference_reclassifies_old_pending_and_assigned_with_stable_ids(tmp_path):
    for name in ['CineWow', 'Allo Cine']:
        add(tmp_path, name, name.replace(' ', ''))
    process(tmp_path, verifier=lambda _: True)
    old = {c['name']: (c['id'], c['routes'][0]['id']) for c in snapshot(tmp_path)['channels']}
    with database(tmp_path) as conn:
        conn.execute("UPDATE catalog_channel_routes SET state='assigned' WHERE digest=(SELECT digest FROM routes WHERE name='Allo Cine')")
    reference(tmp_path, [item('CineWow','RO'), item('Allo Cine','CM')])
    assert process(tmp_path, limit=0)['published']
    for channel in snapshot(tmp_path)['channels']:
        assert (channel['id'], channel['routes'][0]['id']) == old[channel['name']]
        assert path(tmp_path, channel).startswith('国际 / ')
        assert path(tmp_path, channel).endswith(' / 电影')
    assert not process(tmp_path, limit=0)['published']


def test_ambiguous_generic_and_conflicting_names_are_not_country_guesses():
    r = Reference({'schemaVersion':1, 'countries':{}, 'channels':[
        item('2x2','RU'),item('2x2','PL'),item('Fashion','RU'),item('CineWow','RO')]})
    assert r.lookup('2x2') is None
    assert r.lookup('2x2 (4)',country='RU')['country'] == 'RU'
    assert r.lookup('Fashion') is None
    assert r.lookup('CineWow',country='RU') is None
    assert content_scope('中文电影台')[0] == 'television'
    assert semantic_path('国际 / 俄罗斯 / 电影')
    assert semantic_path('网络直播 / 主播123') is None
    assert semantic_path('中国 / 主播名字', '主播名字') is None


def test_manual_category_protects_all_siblings(tmp_path):
    first=add(tmp_path,'CCTV-6','one')
    add(tmp_path,'CCTV-6','two')
    process(tmp_path,verifier=lambda _:True)
    identity=snapshot(tmp_path)['channels'][0]['id']
    with database(tmp_path) as conn:
        conn.execute("UPDATE routes SET manual_category=1,group_name='中国 / 我的收藏' WHERE digest=?",(first,))
    process(tmp_path,limit=0)
    channel=snapshot(tmp_path)['channels'][0]
    assert channel['id']==identity
    assert path(tmp_path,channel)=='中国 / 我的收藏'
    assert not process(tmp_path,limit=0)['published']


def test_distinct_rooms_and_tv_with_same_name_and_epg_stay_separate(tmp_path):
    entries=[{**route('Movie Station',url),'group':group,'epgId':'MovieStation.us'} for url,group in [
        ('https://media.example.org/tv.m3u8','国际 / 美国 / 电影'),
        ('https://cdn.ttvb.eu.org/douyu/one','网络直播 / 电影'),
        ('https://cdn.ttvb.eu.org/douyu/two','网络直播 / 电影'),
        ('https://cdn.ttvb.eu.org/douyu/three','轮播 / 电影')]]
    ingest(entries,'a'*64,tmp_path)
    process(tmp_path,verifier=lambda _:True)
    assert len(snapshot(tmp_path)['channels'])==4
    assert not process(tmp_path,limit=0)['published']
    assert all(_television_media(e['name'],e['url']) for e in entries)
    assert not _television_media('Offline','https://material.yang-1989.xyz/v/Ban.mp4')
    assert not _television_media('Page','https://media.example.org/index.html')


def test_live_success_does_not_follow_from_category_and_tombstone_stays(tmp_path):
    entry={**route('Room','https://cdn.ttvb.eu.org/douyu/123'),'group':'网络直播 / 游戏'}
    ingest([entry],'a'*64,tmp_path)
    process(tmp_path,verifier=lambda _:False)
    assert not (tmp_path/'channel-catalog/manifest.json').exists()
    with database(tmp_path) as conn:
        conn.execute('UPDATE routes SET checked_at=0')
    process(tmp_path,verifier=lambda _:True)
    assert path(tmp_path,snapshot(tmp_path)['channels'][0])=='网络直播 / 游戏'
    with database(tmp_path) as conn:
        conn.execute('UPDATE routes SET blocked=1')
    process(tmp_path,limit=0)
    ingest([entry],'a'*64,tmp_path)
    process(tmp_path,limit=0)
    assert not snapshot(tmp_path)['channels']


def test_ai_can_reclassify_assigned_other_without_replacing_identity(tmp_path):
    add(tmp_path,'Local News','old')
    process(tmp_path,verifier=lambda _:True)
    old=snapshot(tmp_path)['channels'][0]['id']
    with database(tmp_path) as conn:
        conn.execute("UPDATE catalog_channel_routes SET state='assigned',reason='published'")
    ticket,groups=claim(tmp_path,'test',now=100)
    assert len(groups)==1
    result=apply_result(tmp_path,ticket,groups,{'items':[answer(categoryPath='国际 / 美国 / 新闻')]},now=101)
    assert result['accepted']==1
    process(tmp_path,limit=0)
    channel=snapshot(tmp_path)['channels'][0]
    assert channel['id']==old
    assert path(tmp_path,channel)=='国际 / 美国 / 新闻'
    assert not process(tmp_path,limit=0)['published']


@pytest.mark.parametrize("canonical_name", ["beIN Sports 1 (MENA)", "beIN Sports 1 English"])
def test_legacy_alias_country_upgrade_keeps_identity_in_one_pass(tmp_path, canonical_name):
    import hashlib
    digest = add(tmp_path, 'beIN Sports 1 (1080p)', 'alias', epg='beINSports1.qa@MENA')
    process(tmp_path, verifier=lambda _: True)
    identity = snapshot(tmp_path)['channels'][0]['id']
    (tmp_path / 'channel-reference.json').write_text(json.dumps({'schemaVersion':1,
        'countries':{'QA':'Qatar'},'channels':[dict(id='beINSports1.qa',name='beIN Sports 1',country='QA',aliases=[],topics=['体育'])]}))
    with database(tmp_path) as conn:
        e = conn.execute('SELECT * FROM catalog_channels WHERE id=?',(identity,)).fetchone()
        p = json.loads(e['profile']); p.update(name='beinsports1(mena)',country='SA',qualified=False)
        p.pop('kind',None); p.pop('scope',None)
        m = json.loads(e['metadata']);m.update(name=canonical_name,countryCode='SA')
        conn.execute('UPDATE catalog_channels SET profile=?,metadata=?,group_name=? WHERE id=?',(json.dumps(p),json.dumps(m),'国际 / 沙特阿拉伯',identity))
        row=conn.execute('SELECT * FROM routes WHERE digest=?',(digest,)).fetchone()
        fields=('name','group_name','epg_id','manual_category','manual_name','merge_id','transferred')
        legacy=hashlib.sha256(json.dumps([row[k] for k in fields],ensure_ascii=False).encode()).hexdigest()
        conn.execute("UPDATE catalog_channel_routes SET signature=?,state='assigned' WHERE digest=?",(legacy,digest))
        conn.execute("DELETE FROM catalog_migrations WHERE name='channel_taxonomy_v1'")
    process(tmp_path,limit=0)
    ch=snapshot(tmp_path)['channels'][0]
    assert ch['id']==identity
    assert ch['countryCode']=='QA'
    assert path(tmp_path,ch)=='国际 / Qatar / 体育'
    assert not process(tmp_path,limit=0)['published']


def test_known_tv_epg_corrects_automatic_radio_group_but_keeps_manual(tmp_path):
    digest=add(tmp_path,'Nuta TV','tv','国际 / 波兰 / 广播',epg='NutaTV.pl@SD')
    reference(tmp_path,[dict(id='NutaTV.pl',name='Nuta TV',country='PL',aliases=[],topics=['音乐'])])
    process(tmp_path,verifier=lambda _:True)
    assert path(tmp_path,snapshot(tmp_path)['channels'][0])=='国际 / 波兰 / 音乐'
    with database(tmp_path) as conn:conn.execute('UPDATE routes SET manual_category=1 WHERE digest=?',(digest,))
    process(tmp_path,limit=0)
    assert path(tmp_path,snapshot(tmp_path)['channels'][0])=='国际 / 波兰 / 广播'


def test_curated_source_is_unique_ipv4_media_not_placeholders():
    from public_source_catalog import parse_playlist,SOURCES
    source=SOURCES['yang-verified']
    data=Path(__file__).parents[1].joinpath('assets/playlists/yang-verified-ipv4.m3u').read_bytes()
    candidates,discovered,skipped=parse_playlist(data,source)
    assert len(candidates)==discovered==72 and skipped==0
    assert len({r['url'] for r in candidates})==72
    assert {r['group'] for r in candidates}=={'网络直播 / 游戏','网络直播 / 娱乐'}
    assert all(_television_media(r['name'],r['url']) for r in candidates)


@pytest.mark.parametrize('display', ['BBC One English', 'BBC One 4K', 'BBC One +1', '北京电影'])
def test_manual_display_name_keeps_assigned_feed_and_siblings(tmp_path, display):
    first = add(tmp_path, 'BBC One', 'first', epg='BBCOne.uk')
    add(tmp_path, 'BBC One', 'second', epg='BBCOne.uk')
    process(tmp_path, verifier=lambda _: True)
    old = snapshot(tmp_path)['channels'][0]
    with database(tmp_path) as conn:
        conn.execute('UPDATE routes SET name=?,manual_name=1 WHERE digest=?', (display, first))
    process(tmp_path, limit=0)
    channels = snapshot(tmp_path)['channels']
    assert len(channels) == 1
    assert channels[0]['id'] == old['id']
    assert channels[0]['name'] == display
    assert channels[0]['countryCode'] == 'GB'
    assert len(channels[0]['routes']) == 2
    assert not process(tmp_path, limit=0)['published']


@pytest.mark.parametrize('country,accepted', [('US', 1), ('GB', 0)])
def test_ai_respects_new_source_country_before_next_publication(tmp_path, country, accepted):
    from test_public_source_catalog import import_one, playlist, entry
    digest = add(tmp_path, 'Local News', 'source-country')
    process(tmp_path, verifier=lambda _: True)
    import_one(tmp_path, body=playlist(entry('Local News',
        url='https://media.example.org/source-country.m3u8', attributes='group-title="国际 / 美国"')))
    ticket, groups = claim(tmp_path, 'test', now=100)
    assert len(groups) == 1
    result = apply_result(tmp_path, ticket, groups, {'items':[answer(country=country)]}, now=101)
    assert result['accepted'] == accepted
    process(tmp_path, limit=0)
    assert snapshot(tmp_path)['channels'][0]['countryCode'] == 'US'


def test_completed_schema_migration_does_not_block_wal_readers(tmp_path):
    import sqlite3
    from channel_matching import migrate
    add(tmp_path, 'BBC One', 'read-path', epg='BBCOne.uk')
    process(tmp_path, verifier=lambda _: True)
    writer = sqlite3.connect(tmp_path / 'channel_inventory.sqlite3')
    reader = sqlite3.connect(tmp_path / 'channel_inventory.sqlite3', timeout=.1)
    try:
        writer.execute('BEGIN IMMEDIATE')
        migrate(reader)
        assert not reader.in_transaction
        assert reader.execute('SELECT count(*) FROM catalog_channels').fetchone()[0] == 1
    finally:
        reader.close()
        writer.rollback()
        writer.close()
