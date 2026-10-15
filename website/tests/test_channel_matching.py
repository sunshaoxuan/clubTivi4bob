import concurrent.futures
import hashlib
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parents[1]))
from catalog_inventory import database, ingest
from channel_matching import Matcher, migrate, name_key, profile
from process_channel_inventory import process
from test_channel_inventory import route, snapshot


def add(data, name, suffix, group='其他', epg=None):
    item = {**route(name, 'https://media.example.org/' + suffix + '.m3u8'),
            'group': group, 'epgId': epg}
    ingest([item], 'a' * 64, data)
    return hashlib.sha256(item['url'].encode()).hexdigest()


def match(data, current=None):
    with database(data) as conn:
        matcher = Matcher(conn, current)
        return {r['digest']: matcher.resolve(r) for r in conn.execute(
            'SELECT * FROM routes WHERE blocked=0 AND deleted=0 ORDER BY received,digest')}


def test_existing_identity_survives_cross_group_alias_and_restart(tmp_path):
    original = add(tmp_path, '北京卫视', 'old', '中国 / 北京', '北京卫视')
    process(tmp_path, verifier=lambda _: True)
    old = snapshot(tmp_path)
    identity = old['channels'][0]['id']
    new = add(tmp_path, 'Beijing TV HD', 'new', '其他 / 上游')
    assert match(tmp_path, old)[new] == identity
    assert match(tmp_path, old)[original] == identity
    process(tmp_path, verifier=lambda _: True)
    assert len(snapshot(tmp_path)['channels']) == 1
    assert len(snapshot(tmp_path)['channels'][0]['routes']) == 2
    assert snapshot(tmp_path)['channels'][0]['id'] == identity


@pytest.mark.parametrize('left,right,epg_left,epg_right', [
    ('News', 'News', 'News.us', 'News.gb'),
    ('BBC One', 'BBC One +1', 'BBCOne.uk', 'BBCOne.uk'),
    ('CCTV-5', 'CCTV-5+', 'cctv5', 'cctv5plus'),
    ('CCTV-5', 'CCTV-5 4K', 'cctv5', 'cctv5'),
    ('CGTN English', 'CGTN French', 'cgtn', 'cgtn'),
    ('News', 'News', 'StationA.us', 'StationB.us'),
    ('News', 'News', 'News.us@East', 'News.us@West'),
])
def test_distinct_signals_do_not_merge(tmp_path, left, right, epg_left, epg_right):
    first = add(tmp_path, left, 'one', epg=epg_left)
    process(tmp_path, verifier=lambda _: True)
    second = add(tmp_path, right, 'two', epg=epg_right)
    result = match(tmp_path, snapshot(tmp_path))
    assert result[first] != result[second]
    assert match(tmp_path, snapshot(tmp_path))[first] != match(tmp_path, snapshot(tmp_path))[second]


def test_conflicting_scope_stays_pending_across_publication(tmp_path):
    first = add(tmp_path, '北京卫视', 'one', epg='BeijingTV.us')
    process(tmp_path, verifier=lambda _: True)
    for _ in range(2):
        match(tmp_path, snapshot(tmp_path))
        with database(tmp_path) as conn:
            row = conn.execute('SELECT * FROM catalog_channel_routes WHERE digest=?', (first,)).fetchone()
            assert row['state'] == 'pending'
            assert row['reason'] == 'conflicting-scope'


def test_ambiguous_existing_channels_stay_separate(tmp_path):
    add(tmp_path, 'News', 'old')
    process(tmp_path, verifier=lambda _: True)
    current = snapshot(tmp_path)
    channel = current['channels'][0]
    channel.update(countryCode='US', epgId=None)
    other = {**channel, 'id': 'channel-distinct', 'countryCode': 'GB', 'routes': []}
    current['channels'].append(other)
    # Rebuild the identity registry to simulate a pre-migration publication.
    with database(tmp_path) as conn:
        conn.execute('DELETE FROM catalog_channel_routes')
        conn.execute('DELETE FROM catalog_channels')
    new = add(tmp_path, 'News', 'new')
    result = match(tmp_path, current)
    assert result[new] not in (channel['id'], other['id'])
    with database(tmp_path) as conn:
        assert conn.execute('SELECT reason FROM catalog_channel_routes WHERE digest=?', (new,)).fetchone()[0] == 'ambiguous-match'


def test_qualified_epg_matches_explicit_alias(tmp_path):
    old = add(tmp_path, 'BBC One', 'old', epg='BBCOne.uk')
    process(tmp_path, verifier=lambda _: True)
    new = add(tmp_path, 'BBC 1', 'new', epg='BBCOne.uk@HD')
    identities = match(tmp_path, snapshot(tmp_path))
    assert identities[old] == identities[new]


def test_manual_category_and_name_keep_identity_and_retirement(tmp_path):
    digest = add(tmp_path, 'CCTV1HD', 'old')
    process(tmp_path, verifier=lambda _: True)
    identity = snapshot(tmp_path)['channels'][0]['id']
    with database(tmp_path) as conn:
        conn.execute("UPDATE routes SET name='自定义台名',group_name='中国 / 我的分类',manual_name=1,manual_category=1 WHERE digest=?", (digest,))
    process(tmp_path, limit=0)
    channel = snapshot(tmp_path)['channels'][0]
    assert channel['id'] == identity
    assert channel['name'] == '自定义台名'
    assert any(c['name'] == '我的分类' for c in snapshot(tmp_path)['categories'])
    process(tmp_path, limit=0)
    assert snapshot(tmp_path)['channels'][0]['id'] == identity
    with database(tmp_path) as conn:
        conn.execute('UPDATE routes SET blocked=1 WHERE digest=?', (digest,))
    process(tmp_path, limit=0)
    assert snapshot(tmp_path)['channels'] == []


def test_explicit_merge_and_transfer_are_authoritative(tmp_path):
    first = add(tmp_path, 'CCTV-1', 'one')
    second = add(tmp_path, 'CCTV-2', 'two')
    process(tmp_path, verifier=lambda _: True)
    current = snapshot(tmp_path)
    target_id = match(tmp_path, current)[second]
    with database(tmp_path) as conn:
        conn.execute("UPDATE routes SET name='CCTV-2',manual_name=1,manual_category=1,group_name='中国 / 央视',transferred=1 WHERE digest=?", (first,))
    process(tmp_path, limit=0)
    assert len(snapshot(tmp_path)['channels']) == 1
    assert snapshot(tmp_path)['channels'][0]['id'] == target_id
    merge_id = '12345678-1234-1234-1234-123456789abc'
    with database(tmp_path) as conn:
        conn.execute("UPDATE routes SET name='合并频道',manual_name=1,manual_category=1,merge_id=?,transferred=0", (merge_id,))
    process(tmp_path, limit=0)
    merged = snapshot(tmp_path)['channels'][0]
    assert merged['mergeId'] == merge_id
    assert len(merged['routes']) == 2
    process(tmp_path, limit=0)
    assert snapshot(tmp_path)['channels'][0]['id'] == merged['id']


def test_verifier_failure_does_not_remove_reviewed_routes(tmp_path):
    add(tmp_path, 'CCTV-1', 'one')
    process(tmp_path, verifier=lambda _: True)
    with database(tmp_path) as conn:
        conn.execute('UPDATE routes SET checked_at=0,success_at=1,failures=10')
    process(tmp_path, verifier=lambda _: False)
    assert len(snapshot(tmp_path)['channels'][0]['routes']) == 1


def test_matching_migration_rolls_back_and_retries(tmp_path):
    with database(tmp_path):
        pass
    with pytest.raises(RuntimeError), database(tmp_path) as conn:
        migrate(conn)
        raise RuntimeError('interrupt')
    with database(tmp_path) as conn:
        assert not conn.execute("SELECT 1 FROM sqlite_master WHERE name='catalog_channels'").fetchone()
        assert not conn.execute("SELECT 1 FROM catalog_migrations WHERE name='channel_matching_v1'").fetchone()
        migrate(conn)
        migrate(conn)
        assert conn.execute("SELECT count(*) FROM catalog_migrations WHERE name='channel_matching_v1'").fetchone()[0] == 1


def test_matching_migration_concurrent_and_existing_manual_fields(tmp_path):
    with database(tmp_path) as conn:
        conn.execute('ALTER TABLE routes ADD COLUMN manual_name INTEGER NOT NULL DEFAULT 0')
    def start(_):
        with database(tmp_path) as conn:
            migrate(conn)
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(start, range(8)))
    with database(tmp_path) as conn:
        assert conn.execute("SELECT count(*) FROM catalog_migrations WHERE name='channel_matching_v1'").fetchone()[0] == 1


def test_exported_classification_rules_and_station_normalization():
    assert name_key('CCTV1HD') == 'cctv1'
    assert name_key('Beijing TV HD') == name_key('北京卫视高清')
    assert profile('Hunan TV')['region'] == '湖南'
    assert profile('Zhejiang TV')['country'] == 'CN'
    assert profile('BBC One', 'BBCOne.uk')['country'] == 'GB'
    rules = json.loads((Path(__file__).parents[1] / 'channel_classification_rules.json').read_text())
    assert len(rules['provinces']) == 31
    assert rules['countries']['us'] == '美国'
