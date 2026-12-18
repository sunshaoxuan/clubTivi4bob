"""Publish one card per station when automatic matching split its routes.

A route whose name matched more than one card used to get a card of its own,
which made the next match ambiguous too. This step only reads the resolved
inventory and groups cards at publication; no stored assignment is rewritten.

Cards join only when the station name, country, region, content kind and feed
variant are equal and no EPG identity contradicts them. Reviewed holds, manual
decisions and room-scoped content always stay separate.

A short reviewed list additionally joins pairs whose labels differ although both
addresses were observed to carry the same broadcast.
"""
from contextlib import closing
from pathlib import Path
import re
import sqlite3
from urllib.parse import unquote, urlsplit

from channel_matching import name_key, profile

_FEED = re.compile(r'(?<![a-z0-9])g?_?(cctv|cetv)[-_]?0*(?:([48]k)|(\d{1,2})(\+|p(?![a-z0-9])|plus)?([48]k)?)', re.I)
_BROADCASTER = re.compile(r'^(?:cctv|cetv|cgtn)|卫视$')
_NAMED = re.compile(r'(cctv|cetv)(?:([48]k)|(\d+)(\+)?([48]k)?)')
# Separate broadcasts that every source lists under the domestic channel's name.
_EDITIONS = {'cctv4america': 'CCTV-4 美洲', 'cctv4europe': 'CCTV-4 欧洲', 'cctv4asia': 'CCTV-4 亚洲'}

# Pairs compared by hand on 2026-12-17: both addresses name the same stream, or
# played the same segment sequence at the same moment. A card joins only through
# an address listed here, so another station of the same name is unaffected.
_SAME_BROADCAST = {
    ('人间卫视', 'TW'): ('/bltvhd/bltv1/',),
    ('无线新闻', 'HK'): ('/iptv.php?id=wxxw', '/iptv.php?id=tvbxw', '/163189/wxxw', '163189.php?id=wxxw'),
    # 2026-12-18: relay addresses that name the station itself (fct/jade = TVB
    # Jade, fhhk = Phoenix Hong Kong, viu = ViuTV; the hrtv paths are base64 of
    # the station name, 0701phk is Phoenix's own Hong Kong feed).
    ('tvb翡翠台', 'HK'): ('/iptv.php?id=fct', '/163189/fct', '/163189/jade', '/163189/hlfct', '163189.php?id=fct'),
    ('凤凰香港', 'HK'): ('/iptv.php?id=fhhk', 'index.m3u8?id=fhhk', '/163189/fhhk', '/hr/5Yek5Yew6aaZ5riv.m3u8',
                     '/live/0701phk72.m3u8'),
    ('viutv', 'HK'): ('/iptv.php?id=viutv', '/163189/viu', '163189.php?id=viu', '/hr/VklVVFY.m3u8'),
    ("dunyobo'ylab", 'UZ'): ('//stream8.cinerama.uz/1006/',),
    ('gulligirl', 'RU'): ('//stream8.cinerama.uz/1445/',),
    ('dwarabic', 'DE'): ('/2015526/dwstream103/',),
    ('dwespanol', 'DE'): ('/2015530/dwstream104/',),
    ('telesurenglish', 'VE'): ('//mblenmain01.telesur.ultrabase.net/mblivev3/',),
    ('bblack!africa', 'FR'): ('/livecast/ik:bblackafrica/',),
    ('bblack!caribbean', 'FR'): ('/livecast/ik:bblackcaribbean/',),
    ('kronehit', 'AT'): ('//bitcdn-kronehit.bitmovin.com/v2/hls/',),
    ('powerdance', 'TR'): ('.powerapp.com.tr/dance/dance.smil/',),
    ('powerlove', 'TR'): ('.powerapp.com.tr/plove/love.smil/',),
    ('radio51tv', 'IT'): ('/canale51/canale51/',),
    ('radiobirikinatv', 'IT'): ('/RadioBirikinaTV/livestream/',),
    ('radiopiterpantv', 'IT'): ('/RadioPiterpanTV/livestream/',),
    ('t13envivo', 'CL'): ('//redirector.dps.live/hls/t13/', '/t13/t13.smil/'),
    ('beinsportsxtra', 'US'): ('/cc-t7en7ol3kq3sp/', '//bein-xtra-bein.amagi.tv/'),
    ('nosey', 'US'): ('/amg00514-noseybaxterllc-', '//nosey-intl-1-samsungau.amagi.tv/'),
    ('traceurban', 'FR'): ('/amg01131-tracetv-traceurban', '//lightning-traceurban-'),
    ('historyhit', 'GB'): ('/ldsAAAAAA-timeline-', '//lds-timeline-'),
    ('younghollywood', 'US'): ('/amg00143-younghollywood', '//younghollywood-rakuten-'),
    ('stingraykaraoke', 'CA'): ('//stream.ads.ottera.tv/playlist.m3u8?network_id=4591', '/karaoke-kar000-'),
    ('stingraynaturescape', 'CA'): ('/240211cn4j7g65sur7fq378vpg/', '/naturescape-a003-'),
}


def _epg(value, name):
    """A source-local number or a bare empty value identifies no station."""
    key = profile('', value)['epg'] if value else ''
    if not key or key.isdecimal():
        return ''
    # "CETV2" followed by its Chinese title is the same national channel.
    if _NAMED.fullmatch(name) and re.fullmatch(re.escape(name) + r'[\u3400-\u9fff]+', key):
        return name
    return key


def endpoint_stations(url):
    """Numbered national channels named by the address itself."""
    parts = urlsplit(url)
    text = unquote(parts.path + '?' + parts.query)

    def parts_of(m):
        # "cctv4k" is the separate 4K channel, not channel 4.
        return m[1].lower(), int(m[3]) if m[3] else None, bool(m[4]), (m[2] or m[5] or '').lower()

    return {parts_of(m) for m in _FEED.finditer(text)}


def endpoint_contradicts(name, url):
    """True when the address names only other numbered national channels."""
    found = endpoint_stations(url) if _NAMED.fullmatch(name) else set()
    return bool(found) and not endpoint_stations('http://x/' + name) & found


def _mislabelled(channel, name):
    """The one ordinary channel a single-route card really addresses, if any."""
    if len(channel['routes']) != 1 or channel.get('epgId') or not endpoint_contradicts(name, channel['routes'][0]['url']):
        return None
    found = endpoint_stations(channel['routes'][0]['url'])
    network, number, plus, quality = next(iter(found))
    return f"{network}{number}{'+' if plus else ''}" if len(found) == 1 and number and not quality else None


def _key(channel, group, p):
    """Compatible cards share this key; None means never combine this card."""
    parts = group.split(' / ')
    if parts[0] not in ('中国', '国际', '数字') or p['conflict'] or p['scope'] or p['kind'] != 'television':
        return None
    country = channel.get('countryCode')
    name = name_key(channel['name'])
    if not country or not name:
        return None
    # The quality in a numbered channel's name already separates its 4K feed.
    variant = tuple(v for v in p['variant'] if not (_NAMED.fullmatch(name) and name.endswith(v)))
    # A satellite station is one nationwide broadcast; some sources state its home
    # province and others do not.
    region = None if country == 'CN' and name.endswith('卫视') else channel.get('regionCode')
    return name, country, region, variant


def _same_broadcast(channels, *, fixed, held, categorized, protected, published):
    """Map each reviewed duplicate to the card that keeps its station."""
    groups = {}
    for identity, channel in channels.items():
        key = name_key(channel['name']), channel.get('countryCode')
        markers = _SAME_BROADCAST.get(key, ())
        if (markers and not channel.get('mergeId') and identity not in held and identity not in protected
                and any(m in r['url'] for m in markers for r in channel['routes'])):
            groups.setdefault(key, []).append(identity)
    absorbed = {}
    for members in groups.values():
        if sum(i in fixed for i in members) > 1 or sum(i in categorized for i in members) > 1:
            continue
        if any(i in categorized for i in members) and any(i in fixed and i not in categorized for i in members):
            continue
        winner = min(members, key=lambda i: (
            i not in fixed, i not in categorized, not channels[i].get('epgId'), i not in published,
            -len(channels[i]['routes']), channels[i].get('sortOrder', 0), i))
        absorbed.update({i: winner for i in members if i != winner})
    return absorbed


def _absorb(channels, result, absorbed):
    for identity, winner in absorbed.items():
        target = result[winner]
        if target['routes'] is channels[winner]['routes']:
            target = result[winner] = {**target, 'routes': list(target['routes'])}
        seen = {r['id'] for r in target['routes']}
        target['routes'] += [r for r in channels[identity]['routes'] if r['id'] not in seen]
        if not target.get('logoUrl') and channels[identity].get('logoUrl'):
            target['logoUrl'] = channels[identity]['logoUrl']
    return result


def coalesce(channels, entities, *, protected=frozenset(), held=frozenset(),
             categorized=frozenset(), preferred=(), published=()):
    """Return the channel mapping with compatible same-station cards combined.

    `preferred` lists identities that other services already refer to, such as
    approved EPG mappings. A `held` card keeps its reviewed geography, so it may
    receive routes but never disappears. Two such cards are never combined.
    `categorized` cards had only their category chosen by a person: that choice
    stays, and it may be repeated on split cards of one national or satellite
    station. `protected` cards were renamed or moved by a person; only a national
    or satellite station among them may still receive routes of its own name.
    `published` keeps a station on its current identity between publications.
    """
    fixed = set(preferred) | set(held) | set(protected)
    published = set(published)
    groups, relabelled = {}, {}
    for identity, channel in channels.items():
        entity = entities.get(identity)
        # A card a person merged, renamed or moved stays as it is; only a national
        # or satellite station among them may receive routes of its own name.
        if entity is None or (channel.get('mergeId') or identity in protected) and not (
                identity in protected and _BROADCASTER.search(name_key(channel['name']))):
            continue
        key = _key(channel, entity['group'], entity['profile'])
        if key is not None and (identity not in held or key[1] == 'CN'):
            groups.setdefault(key, []).append(identity)
            actual = _mislabelled(channel, key[0]) if identity not in fixed else None
            if actual:
                relabelled[identity] = (actual, *key[1:])
    absorbed = {}
    for (name, country, _, _), members in groups.items():
        if len(members) < 2:
            continue
        identities = {i: _epg(channels[i].get('epgId'), name) for i in members}
        stated = {value for value in identities.values() if value}
        if country != 'CN' and len(set(identities.values())) > 1:
            # Elsewhere an equal name without an equal guide identity is weak.
            buckets = [[i for i in members if identities[i] == value] for value in sorted(stated)]
        elif len(stated) <= 1:
            buckets = [members]
        else:
            own = {value for value in stated if value == name}
            if len(own) != 1:
                buckets = [[i for i in members if identities[i] == value] for value in sorted(stated)]
            else:
                buckets = [[i for i in members if identities[i] in ('', name)]]
                buckets += [[i for i in members if identities[i] == value] for value in sorted(stated - own)]
        for bucket in buckets:
            chosen = {entities[i]['group'] for i in bucket if i in categorized}
            repeated = sum(i in categorized for i in bucket)
            if (len(bucket) < 2 or sum(i in fixed for i in bucket) > 1 or len(chosen) > 1
                    or repeated > 1 and not _BROADCASTER.search(name)):
                continue
            # A chosen category cannot disappear into a card that lacks it.
            if chosen and any(i in fixed and i not in categorized for i in bucket):
                continue
            winner = min(bucket, key=lambda i: (
                i not in fixed, i not in categorized, i not in published, not identities[i],
                -len(channels[i]['routes']), channels[i].get('sortOrder', 0), i))
            # A mislabelled address must not become a fallback for this station.
            absorbed.update({i: winner for i in bucket if i != winner and not any(
                endpoint_contradicts(name, r['url']) for r in channels[i]['routes'])})
    for identity, key in relabelled.items():
        # Only a station already published under its own name can take it.
        winners = {absorbed.get(i, i) for i in groups.get(key, ())
                   if _epg(channels[absorbed.get(i, i)].get('epgId'), key[0]) == key[0]} - set(relabelled)
        if len(winners) == 1 and identity not in absorbed.values():
            absorbed[identity] = next(iter(winners))
    result = {i: c for i, c in channels.items() if i not in absorbed}
    for identity, channel in result.items():
        label = _EDITIONS.get(_epg(channel.get('epgId'), ''))
        if label and identity not in fixed and name_key(channel['name']) == 'cctv4':
            result[identity] = {**channel, 'name': label}
    result = _absorb(channels, result, absorbed)
    repeated = _same_broadcast(result, fixed=fixed, held=set(held), categorized=set(categorized),
                               protected=set(protected), published=published)
    return _absorb(result, {i: c for i, c in result.items() if i not in repeated}, repeated)


def publication_context(conn, data_dir):
    """Identities that must survive, read from their authoritative tables."""
    def ids(source, query):
        return {row[0] for row in source.execute(query)}

    def has(name):
        return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone()

    members = ('SELECT m.channel_id FROM catalog_channel_routes m JOIN routes r USING(digest) '
               'WHERE r.blocked=0 AND r.deleted=0 AND ')
    manual = ids(conn, members + '(r.manual_name=1 OR r.merge_id IS NOT NULL OR r.transferred=1)')
    categorized = ids(conn, members + 'r.manual_category=1') - manual
    held = ids(conn, 'SELECT channel_id FROM catalog_market_review_holds') if has('catalog_market_review_holds') else set()
    preferred = ids(conn, 'SELECT channel_id FROM route_recovery_bindings') if has('route_recovery_bindings') else set()
    guide = Path(data_dir) / 'epg' / 'epg.sqlite3'
    if guide.is_file():
        # Unreadable guide approvals stop this publication; the last one stays.
        with closing(sqlite3.connect(guide.resolve().as_uri() + '?mode=ro', uri=True, timeout=20)) as epg:
            if epg.execute("SELECT 1 FROM sqlite_master WHERE name='epg_mapping_approvals'").fetchone():
                preferred |= ids(epg, 'SELECT channel_id FROM epg_mapping_approvals')
    return {'protected': manual, 'held': held, 'categorized': categorized, 'preferred': preferred}


def within_limit(channels, published, limit):
    """Keep a full catalogue publishable: defer cards no client has seen yet."""
    excess = len(channels) - limit
    if excess <= 0:
        return channels
    fresh = sorted((i for i in channels if i not in published),
                   key=lambda i: (len(channels[i]['routes']), i))[:excess]
    return {i: c for i, c in channels.items() if i not in set(fresh)}
