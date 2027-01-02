"""Schedules from general public guides, for channels no publisher feed covers.

Each run reads the guides that are most overdue and keeps what each of them says about
our channels. Then it compares the guides channel by channel and stores one schedule:

  which station   the guide's own ID where iptv-org maps it, a streaming service's ID
                  found in one of our routes, or the name. A name counts only when it is
                  unique in the guide and belongs to one station of that country.
                  Spellings come from the iptv-org database; there is no fuzzy matching.
  which schedule  the one most independent guides agree on. If two disagree and nothing
                  speaks for either, the channel gets none.
  which hour      a guide that is mostly hours away from the others is not used at all.
                  Guides known for such errors never stand alone unless confirmed.

Only titles and times are kept. A schedule is replaced by a newer one, never by nothing:
when a guide is down or drops a station, the last rows stay until they run out.
Publisher feeds and reviewed mappings always win; this worker does not touch them.
"""
import argparse
from collections import Counter, defaultdict
from datetime import datetime
import fcntl
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import tempfile
import time
import urllib.error
import urllib.request
import zlib
from xml.parsers import expat
from zoneinfo import ZoneInfo

from catalog_inventory import DATA
import epg_discovery as discovery
import epg_guide_index as index
from epg_guide_index import GREATER_CHINA, HOUR, loose_key, name_key, scope, source
from epg_ingest import EpgError, NoRedirect, database, timestamp
from epg_publish_worker import guide_writers_paused
import epg_guide_search as search
import epg_site_guides as sites
import epg_store as store
from process_channel_inventory import _HTTPSHandler
from source_registry import validate_public_url

POLICY = store.PUBLIC_GUIDE_POLICY
LICENSE = 'Operator-authorized public schedule facts; titles and times only'
CONFIDENCE = 0.97
# epg.pw writes Beijing time and calls it UTC, for every country.
EPGPW = ('CN', 'HK', 'TW', 'BR', 'CA', 'DE', 'FR', 'GB', 'ID', 'IN', 'NZ', 'PH', 'RU', 'SG', 'ZA')
EPGPW_CLOCK = {'labels': {'+0000': '+0800'}, 'family': 'epgpw', 'second': True}
# Guides that people keep on GitHub. Nobody vouches for them, so others must confirm the clock.
def github(name, path, countries, **options):
    return source(name, f'https://raw.githubusercontent.com/{path}', 'https://github.com/' + '/'.join(path.split('/')[:2]),
                  countries, 12 * HOUR, second=True, **options)


# One tool writes all of these, so they count as one voice.
INDIA = (('jiotv', '.xml.gz', None), ('airtel', '.xml.gz', 'airtelxstream.in'), ('dishtv', '.xml.gz', 'dishtv.in'),
         ('sundirectgo', '.xml.gz', 'sundirectgo.in'), ('yupptv', '.xml', None), ('zee5', '.xml', 'zee5.com'))
CIS = ('RU', 'UA', 'BY', 'KZ', 'MD', 'AM', 'GE', 'UZ', 'KG', 'AZ', 'LV', 'LT', 'EE')
# The guides of epg_guide_index come on top. "second" marks guides with a record of wrong
# hours: they lose against any other guide and stand alone only while others confirm them.
SOURCES = (
    source('zsdc', 'https://epg.zsdc.eu.org/t.xml.gz', 'https://epg.zsdc.eu.org/', GREATER_CHINA, 3 * HOUR),
    source('112114', 'https://epg.112114.xyz/pp.xml', 'https://epg.112114.xyz/', GREATER_CHINA, 3 * HOUR),
    source('fanmingming', 'https://raw.githubusercontent.com/fanmingming/live/main/e.xml',
           'https://github.com/fanmingming/live', GREATER_CHINA, 6 * HOUR),
    source('kuke31', 'https://raw.githubusercontent.com/kuke31/xmlgz/main/all.xml.gz',
           'https://github.com/kuke31/xmlgz', GREATER_CHINA, 6 * HOUR),
    source('iptvx', 'https://doas.top/epg.xml.gz', 'https://iptvx.one/EPG', CIS, 8 * HOUR, direct='iptvx'),
    *(source(f'epgpw-{c.lower()}', f'https://epg.pw/xmltv/epg_{c}.xml.gz', 'https://epg.pw/xmltv.html',
             GREATER_CHINA if c in GREATER_CHINA else (c,), 8 * HOUR, **EPGPW_CLOCK) for c in EPGPW),
    github('51zmt', 'taksssss/tv/main/epg/51zmt.xml.gz', GREATER_CHINA),
    github('ccsh', 'CCSH/IPTV/main/e.xml.gz', GREATER_CHINA),
    *(github('india-' + name, f'jasonramg/iptv-epg/main/epg/{name}{end}', ('IN',), family='jasonramg',
             **({'direct': listed} if listed else {})) for name, end, listed in INDIA),
    github('tvepg', 'mitthu786/tvepg/main/epg.xml.gz', ('IN',)),  # its numbers are not those of the operator
    github('bdix', 'saeidrahmanbd/BDIX-IPTV/main/epg/epg.xml', ('BD',), ids=True),
    github('doblem', 'davidmuma/EPG_dobleM/master/EPG_dobleM.xml.gz', ('ES',)),
    github('autoadjusted', 'CesarOvies/EPG-AutoAdjusted/main/output/epg.xml.gz', ('BR',)),
    github('latino', 'acidjesuz/EPGTalk/master/Latino_guide.xml.gz', ('MX',)),
    github('hot', 'YoavR1/hot-family-epg/main/guide.xml.gz', ('IL',), ids=True))
UNMATCHED_SECONDS = 3 * 86400  # a guide without any of our channels is tried again after this

MAX_COMPRESSED, MAX_DECODED, FETCH_SECONDS = 64 << 20, 400 << 20, 75
# One run starts no further guide after this many seconds or guides.
RUN_SECONDS, MAX_GUIDES = 110, 12
MAX_PROGRAMMES = 120  # per channel
# What is remembered of a guide: longer than a day, the slowest refresh interval.
PAST, KNOWN = 2 * HOUR, 54 * HOUR
# What is published. Short, so that thousands of channels stay a download and a memory
# load that an old TV box can take. A stored schedule is extended when half is over.
AHEAD, EXTEND = 18 * HOUR, 10 * HOUR
PLACEHOLDER = re.compile(r'暂无|暂未|未提供|精彩节目|节目预告|以播出为准|no (?:programme|program|information|data|epg)'
                         r'|not available|to be announced|^tba$|нет (?:данных|программы)', re.I)
# Two guides have these an hour apart, and nothing here tells which one is right.
UNSETTLED = {'antenainternational', 'protvinternational'}
FEEDS = {'', 'SD', 'HD', 'FHD', 'UHD', '4K', 'Panregional'}  # the same programmes
# Short links name the streaming service; the long hexadecimal IDs are unique among all of them.
SERVICES = {'plu': 'PlutoTV', 'sam': 'SamsungTVPlus', 'rok': 'Roku', 'plex': 'Plex'}
# Names that many stations use; as the ID of a card they do not say which one is meant.
GENERIC = re.compile('(?:电视|新闻|综合|公共|都市|城市|生活|影视|影院|电影|经济|财经|少儿|卡通|文艺|科教|体育|文旅|旅游|娱乐|教育|资讯|法制|交通|农业|农村|乡村|国际|民生|购物|频道|台)+')
TIERS = {'route': 3, 'direct': 2, 'name': 2, 'alias': 1}


def identifier_agrees(channel):
    """The catalogue's structured ID must name the same station in the same country.

    Chinese and Cyrillic names are specific enough without one, as long as the ID,
    if there is one, does not point to another country.
    """
    key = name_key(channel['name'])
    match = re.fullmatch(r'([A-Za-z0-9]+)\.([a-z]{2})(?:@.*)?', channel.get('epgId') or '')
    if match:
        country = index.country_of(match[1] + '.' + match[2])
        if scope(country) != scope(channel['countryCode']):
            return False
        token, plain = match[1].casefold(), re.sub(r'[^a-z0-9]', '', key)
        return not key.isascii() or bool(plain) and (plain in token or token in plain)
    # Without an ID a short Latin name says too little.
    return not key.isascii() or len(key) >= 4


class Cards:
    """The catalogue, by every key a guide may be matched with."""

    def __init__(self, channels, names, renamed={}):
        self.stations, self.routes = defaultdict(list), defaultdict(list)
        owners, named = defaultdict(set), defaultdict(list)
        for identity, keys in names.items():
            for key in keys:
                owners[scope(index.country_of(identity)), key].add(identity)
        self.owner = {at: next(iter(ids)) for at, ids in owners.items() if len(ids) == 1}
        self.station = {}
        for channel in channels:
            for own in {(SERVICES.get(found[2]), found[1] or found[3]) for route in channel.get('routes') or () for found in
                        re.finditer(r'/channel/([a-f0-9]{24})(?=[/.?]|$)|jmp2\.uk/(plu|sam|rok|plex)-([\w-]+)',
                                    route.get('url') or '')}:
                self.routes[own].append(channel)
            country, key = channel.get('countryCode'), loose_key(channel['name'])
            if not country or not key or name_key(channel['name']) in UNSETTLED:
                continue
            named[scope(country), key].append(channel)
            identity, _, feed = (channel.get('epgId') or '').partition('@')
            identity = renamed.get(identity, identity)
            if identity in names:
                # A card whose name is not one of the station's names may carry a wrong ID.
                if key not in names[identity] and not identifier_agrees(channel):
                    continue
            elif '.' not in identity:
                identity, feed = self.owner.get((scope(country), key)), ''
            else:
                continue
            if identity and scope(index.country_of(identity)) == scope(country):
                self.station[channel['id']] = identity
                self.stations[identity].append((feed, channel))
        self.named = {}
        for at, cards in named.items():
            if len(cards) > 1 and not (len({name_key(c['name']) for c in cards}) == len(cards)
                    and not at[1].isascii() and not any(c.get('epgId') for c in cards)):
                # One card may carry the plain name as its ID, or the name without a
                # picture size; the others are variants. Two scripts are one station.
                # "三立新闻" and "三立新闻台" are one station as well; two cards of one name may not be.
                alike = defaultdict(list)
                for card in cards:
                    alike[loose_key(card['name'], label=True)].append(card)
                cards = [c for c in cards if name_key(c.get('epgId')) == name_key(c['name'])] or alike[at[1]]
                if len(cards) > 1:
                    continue
                cards = cards + [c for end in ('', '台', '频道') if len(same := alike.get(at[1] + end, ())) == 1
                                 for c in same if not at[1].isascii() and c not in cards]
            self.named[at] = [c for c in cards if identifier_agrees(c) or name_key(c.get('epgId')) == name_key(c['name'])]
        self.named = {at: cards for at, cards in self.named.items() if cards}
        # Some cards carry the usual name of their station as a plain ID. It counts when
        # no other card or station has it.
        plain = defaultdict(list)
        for channel in channels:
            key, country = loose_key(channel.get('epgId')), channel.get('countryCode')
            if country and len(key) >= 4 and not key.isascii() and not GENERIC.fullmatch(key) and name_key(channel['name']) not in UNSETTLED:
                plain[scope(country), key].append(channel)
        self.plain = {at: cards for at, cards in plain.items() if len(cards) == 1 and at not in named
                      and self.station.get(cards[0]['id']) in owners.get(at, set()) | {None}}

    def by_id(self, guide, own, direct, keys=()):
        """Cards for the guide's own ID, with how they were found.

        Operators give the number of a closed station to a new one, and lists of such
        numbers lag behind. So an ID does not count when the name beside it belongs to
        another station of that country.
        """
        if platform := guide.get('platform'):
            if cards := self.routes.get((platform, own)) or self.routes.get((None, own)):
                return 'route', cards
        if own in direct:
            identity, feed = direct[own]
            place = scope(index.country_of(identity))
            named = {self.owner[place, k] for k in keys if (place, k) in self.owner}
            if named and identity not in named:
                return None, []
            # The unqualified MovieSphere.us listing follows the US feed. Its
            # AU edition has a separate clock and must keep its own listing.
            equivalent = FEEDS | {'US'} if (identity, feed) == ('MovieSphere.us', '') else FEEDS
            return 'direct', [c for f, c in self.stations.get(identity, ())
                              if f == feed or f in equivalent and feed in equivalent]
        return None, []

    def by_name(self, keys, countries):
        """Cards for names that only one station of the guide has."""
        places = {scope(c) for c in countries}
        owners = {self.owner[p, k] for p in places for k in keys if (p, k) in self.owner}
        hits = [cards for p in places for k in keys if (cards := self.named.get((p, k)))]
        if hits and all(cards is hits[0] for cards in hits):
            card = hits[0][0]
            if not owners or self.station.get(card['id']) in owners | {None}:
                # Further cards of the same station get the same schedule.
                same = [c for f, c in self.stations.get(self.station.get(card['id']), ()) if f in FEEDS]
                return 'name', same if card in same else hits[0]
        if not hits and not owners:
            hits = [cards for p in places for k in keys if (cards := self.plain.get((p, k)))]
            return ('alias', hits[0]) if hits and all(cards is hits[0] for cards in hits) else (None, [])
        if len(owners) == 1:
            return 'alias', [c for f, c in self.stations.get(next(iter(owners)), ()) if f in FEEDS]
        return None, []

    def knows(self, countries):
        """Names worth reading programmes for."""
        places = {scope(c) for c in countries}
        return ({k for found in (self.named, self.plain) for p, k in found if p in places}
                | {k for (p, k), identity in self.owner.items() if p in places and identity in self.stations})


def fetch(source, target, clock=time.monotonic):
    """One bounded download over verified TLS, to a file; no redirects."""
    validate_public_url(source['url'])
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect(), _HTTPSHandler())
    started, size, digest = clock(), 0, hashlib.sha256()
    try:
        response = opener.open(urllib.request.Request(source['url'], headers={
            'User-Agent': 'BobTV-EPG-Validator/1.0', 'Accept-Encoding': 'identity'}), timeout=20)
    except urllib.error.HTTPError as error:
        raise EpgError('http_' + str(error.code)) from None
    with response:
        if response.status != 200:
            raise EpgError('http_' + str(response.status))
        while chunk := response.read(1 << 16):
            size += len(chunk)
            if size > MAX_COMPRESSED:
                raise EpgError('compressed_size_limit')
            if clock() - started > FETCH_SECONDS:
                raise EpgError('fetch_deadline')
            digest.update(chunk)
            target.write(chunk)
    return digest.hexdigest()


def local_copy(path, target):
    """The same for a file that epg_site_guides has written."""
    data = path.read_bytes()
    target.write(data)
    return hashlib.sha256(data).hexdigest()


def decoded(stream):
    """Decompressed pieces of a guide, whether or not it is gzipped."""
    head, total = stream.read(1 << 16), 0
    unpack = zlib.decompressobj(16 + zlib.MAX_WBITS) if head.startswith(b'\x1f\x8b') else None
    try:
        while head:
            pieces = [head]
            if unpack:
                pieces = [unpack.decompress(head, 1 << 20)]
                while unpack.unconsumed_tail:
                    pieces.append(unpack.decompress(unpack.unconsumed_tail, 1 << 20))
            for piece in pieces:
                total += len(piece)
                if total > MAX_DECODED:
                    raise EpgError('decoded_size_limit')
                yield piece
            head = stream.read(1 << 16)
    except zlib.error:
        raise EpgError('invalid_gzip') from None
    if unpack and not unpack.eof:
        raise EpgError('invalid_gzip')


def read_guide(stream, keys, now, labels={}, own=(), suffix=False):
    """Names of all guide channels, and the near schedule of those we may have a card for."""
    names, spelled, rows = defaultdict(set), defaultdict(set), defaultdict(list)
    channel = programme = field = None
    text = []

    def start(tag, attributes):
        nonlocal channel, programme, field
        if tag == 'channel':
            channel = attributes.get('id', '').strip()
        elif tag == 'programme':
            identity = attributes.get('channel', '').strip()
            # A guide declares a channel before its programmes; anything else is skipped.
            programme = ([identity, attributes.get('start', ''), attributes.get('stop', ''), None]
                         if identity in own or any(key in keys for key in names.get(identity, ())) else None)
        elif tag == 'display-name' and channel or tag == 'title' and programme and programme[3] is None:
            field = tag
            text.clear()

    def end(tag):
        nonlocal channel, programme, field
        if tag == field:
            field, value = None, ' '.join(''.join(text).split())
            if tag == 'title':
                programme[3] = value
            else:
                if suffix:  # this publisher ends every name with the country
                    value = re.sub(r'\.[a-z]{2}$', '', value)
                if loose_key(value):
                    names[channel].add(loose_key(value))
                    spelled[channel].add(value)
        elif tag == 'channel':
            channel = None
        elif tag == 'programme' and programme:
            (identity, begins, ends, title), programme = programme, None
            try:
                a, b = (timestamp(v[:-5] + labels.get(v[-5:], v[-5:])) for v in (begins, ends))
            except EpgError:
                return  # no explicit offset, no reliable time
            if title and len(title) <= 512 and title.isprintable() and a < b and b > now - PAST and a < now + KNOWN:
                rows[identity].append((a, b, title))

    def characters(data):
        if field:
            text.append(data)

    def refuse(*_):
        raise EpgError('unsafe_xml_declaration')

    parser = expat.ParserCreate()
    parser.buffer_text = True
    parser.StartElementHandler, parser.EndElementHandler, parser.CharacterDataHandler = start, end, characters
    parser.EntityDeclHandler = refuse
    try:
        for piece in decoded(stream):
            parser.Parse(piece)
        parser.Parse(b'', True)
    except expat.ExpatError:
        raise EpgError('invalid_xml') from None
    return names, {identity: sorted(values) for identity, values in spelled.items()}, rows


def schedule(rows, now):
    """One clean line of programmes, or None when the guide says nothing useful."""
    rows = sorted(set(rows))
    result, clashes = [], 0
    for a, b, title in rows:
        if result and a < result[-1][1]:
            clashes += 1
            if a == result[-1][0]:
                continue
            # Guides often round a programme past the start of the next one.
            result[-1] = (result[-1][0], a, result[-1][2])
        if b - a <= 86400:
            result.append((a, b, title))
    # Frequent overlaps mean two stations mixed under one name.
    if not result or clashes * 10 > len(rows):
        return None
    if (store.daypart_template(title for _, _, title in result)
            or len({title for _, _, title in result}) < 3
            or sum(bool(PLACEHOLDER.search(title)) for _, _, title in result) * 2 > len(result)):
        return None
    if not any(a <= now < b for a, b, _ in result) or not any(a > now for a, _, _ in result):
        return None
    return result


def matches(cards, guide, stream, now, direct={}):
    """Channel ID: (card, how it was found, the guide's ID, its names, schedule)."""
    own = set(direct) | ({i for service, i in cards.routes if service in (None, guide['platform'])} if guide.get('platform') else set()) | set(guide.get('anchor', ())[:1])
    names, spelled, rows = read_guide(stream, cards.knows(guide['countries']), now, guide.get('labels', {}), own,
                                      guide.get('suffix', False))
    lines = {i: line for i, values in rows.items() if len(i) <= 256 and (line := schedule(values, now))}
    owners = defaultdict(list)
    for identity in sorted(lines):
        for key in names.get(identity, ()):
            owners[key].append(identity)
    # A name listed twice, for example in two picture sizes, is fine if both say the same.
    clear = {key for key, ids in owners.items() if all(relation(lines[ids[0]], lines[i]) == 'same' for i in ids[1:])}
    found, reasons = {}, Counter(ambiguous_in_guide=len(owners) - len(clear), no_schedule=len(rows) - len(lines))
    for identity, line in sorted(lines.items()):
        tier, hits = cards.by_id(guide, identity, direct, names.get(identity, ()))
        if not hits and guide['countries']:
            tier, hits = cards.by_name({k for k in names.get(identity, ()) if k in clear}, guide['countries'])
        for card in hits:
            if card.get('countryCode') and (card['id'] not in found or TIERS[tier] > TIERS[found[card['id']][1]]):
                found[card['id']] = card, tier, identity, spelled.get(identity, [])[:16], line
    reasons['clockProved'] = int(on_the_hour(guide.get('anchor'), rows))
    return found, +reasons, len(names)


def reach(line):
    """When the last programme of a schedule begins. Some guides let that one run for a whole day."""
    return line[-1][0]


def on_the_hour(anchor, rows):
    """Whether the guide has its station's fixed newscast at the known local time."""
    if not anchor:
        return False
    station, title, zone, hour = anchor
    starts = [datetime.fromtimestamp(a, ZoneInfo(zone)) for a, _, name in rows.get(station, ()) if re.search(title, name)]
    return any(abs(t.hour * 60 + t.minute - int(hour[:2]) * 60 - int(hour[3:])) <= 10 for t in starts)


def title_key(title):
    """The start of a title, without the name of the slot some Chinese guides put before it."""
    return name_key(re.sub(r'^[\u4e00-\u9fff]{2,10}[:：](?=.)', '', title))[:6]


def likeness(one, other):
    """Share of programmes that both have at the same time, where both have any."""
    low, high = max(one[0][0], other[0][0]), min(one[-1][1], other[-1][1])
    one = [row for row in one if low <= row[0] < high]
    there = defaultdict(list)
    for begins, _, title in other:
        there[title_key(title)].append(begins)
    return sum(any(abs(a - b) <= 600 for b in there.get(title_key(title), ())) for a, _, title in one) / max(1, len(one))


def relation(one, other):
    """'same', 'shift' (the same programmes at other hours), 'other', or None if unclear."""
    one, other = sorted((one, other), key=lambda line: line[-1][1] - line[0][0])
    times = defaultdict(list)
    for begins, _, title in other:
        times[title_key(title)].append(begins)
    mine = [(begins, times.get(title_key(title), ())) for begins, _, title in one]

    def share(shift, rows=mine):
        """Of the programmes that the other covers too, if its clock were off by so much."""
        both = [(a + shift, there) for a, there in rows if other[0][0] <= a + shift < other[-1][1]]
        return sum(any(abs(a - b) <= 600 for b in there) for a, there in both) / len(both) if len(both) >= 4 else None
    if (now := share(0)) is None:
        return None
    if now >= 0.4:
        return 'same'
    # Episodes shown back to back look like a shift by their own length.
    rare = [row for row in mine if len(row[1]) <= 2]
    if any(there for _, there in rare) and max(share(sign * half * 1800, rare) or 0 for half in range(1, 28) for sign in (1, -1)) >= 0.5:
        return 'shift'
    # Titles in another language, at the very same times.
    starts = [begins for begins, _, _ in other]
    both = [a for a, _ in mine if starts[0] <= a < other[-1][1]]
    return 'same' if sum(any(abs(a - b) <= 120 for b in starts) for a in both) >= 0.8 * len(both) else 'other'


def card_hash(card):
    return discovery.fingerprint({key: card.get(key) for key in ('id', 'name', 'epgId', 'countryCode', 'regionCode')})


def remember(conn, guide, found, digest, now):
    """Keep what this guide says; what it said before about stations it has dropped stays too."""
    with conn:
        conn.execute('BEGIN IMMEDIATE')
        grant = conn.execute('SELECT revoked FROM epg_data_grants WHERE source_id=?', (guide['id'],)).fetchone()
        if grant and grant['revoked']:
            raise EpgError('source_disabled_by_operator')
        wait = guide['refreshSeconds'] if found else max(UNMATCHED_SECONDS, guide['refreshSeconds'])
        conn.execute("""UPDATE source_health SET state='healthy',failures=0,last_success=?,last_error=NULL,
            content_sha256=?,next_retry=? WHERE id=?""", (now, digest, now + wait, guide['id']))
        if found and not grant:
            store.approve_data_use(conn, guide['id'], source_url=guide['url'], evidence_url=guide['evidenceUrl'],
                programme_data_permission=True, data_license=LICENSE, now=now, in_transaction=True)
        conn.executemany('INSERT OR REPLACE INTO epg_guide_candidates VALUES(?,?,?,?,?,?,?,?,?)', [
            (channel_id, guide['id'], original, card_hash(card), tier, json.dumps(names, ensure_ascii=False),
             zlib.compress(json.dumps(line, ensure_ascii=False).encode()), line[-1][1], now)
            for channel_id, (card, tier, original, names, line) in found.items()])


def candidates(conn, guides, now):
    """A function that goes through all channels, holding one channel's schedules at a time."""
    def channels():
        rows = conn.execute('''SELECT c.*,json_extract(j.payload,'$.countryCode') AS country FROM epg_guide_candidates c
            JOIN discovery_jobs j ON j.channel_id=c.channel_id AND j.active=1 AND j.identity_hash=c.identity_hash
            JOIN epg_data_grants g ON g.source_id=c.source_id AND g.revoked=0
            WHERE c.until>? ORDER BY c.channel_id''', (now,))
        current, lines, home = None, {}, None
        for row in rows:
            if row['source_id'] not in guides:
                continue
            cached = json.loads(zlib.decompress(row['line']))
            if store.daypart_template(r[2] for r in cached):
                continue
            line = [tuple(r) for r in cached if r[1] > now - PAST]
            if not any(a <= now < b for a, b, _ in line) or not any(a > now for a, _, _ in line):
                continue
            if row['channel_id'] != current:
                if lines:
                    yield current, home, lines
                current, lines, home = row['channel_id'], {}, row['country']
            lines[row['source_id']] = {**dict(row), 'line': line}
        if lines:
            yield current, home, lines
    return channels


def grouped(lines, guides, home):
    """Which guides say the same about one channel: (weight, guides), strongest first, and all groups."""
    groups = []
    for sid in sorted(lines, key=lambda s: (guides[s].get('second', False), s)):
        place = next((g for g in groups if any(relation(lines[sid]['line'], lines[m]['line']) == 'same' for m in g)), None)
        if place is None:
            groups.append(place := [])
        place.append(sid)

    def weight(members):
        platforms = {guides[s].get('platform') for s in members}
        own = any(lines[s]['tier'] == 'route' for s in members)
        # The same name on another streaming service is often another schedule.
        if None not in platforms and not own and len(platforms) < 2:
            return None
        families = {guides[s].get('platform') or guides[s].get('family') or s for s in members}
        trust = max((not guides[s].get('second')) + (home in guides[s]['countries']) for s in members)
        return own, len(families), trust, max(TIERS[lines[s]['tier']] for s in members)
    ranked = [(w, g) for g in groups if (w := weight(g))]
    return sorted(ranked, key=lambda item: item[0], reverse=True), groups


def settle(ranked, lines, present=None):
    """The best group; of equally strong ones the closest to the rest, or None.

    Guides often hold different editions of one station's day. That is no reason to
    show nothing, unless they have little in common or differ by whole hours. Then a
    third guide may back one of them, or the guide in use keeps its place.
    """
    best = [g for w, g in ranked if w == ranked[0][0]]
    if len(best) == 1:
        return best[0]
    line = lambda group: lines[group[0]]['line']
    pairs = [(line(a), line(b)) for i, a in enumerate(best) for b in best[i + 1:]]
    if any(relation(a, b) == 'shift' for a, b in pairs):
        return None
    if any(min(likeness(a, b), likeness(b, a)) < 0.15 for a, b in pairs):
        others = [lines[s]['line'] for s in lines if not any(s in g for g in best)]
        backed = [g for g in best if any(likeness(line(g), other) >= 0.3 for other in others)]
        if len(backed) == 1:
            return backed[0]
        return next((g for g in best if present in g and all(TIERS[lines[s]['tier']] > 1 for s in g)), None)
    return max(best, key=lambda g: sum(likeness(line(g), lines[s]['line']) for s in lines if s not in g))


def decide(channels, guides, proved=(), present={}):
    """The guides to use for each channel, best first; why others got none; and how the clocks compare.

    The first pass finds guides that are hours off or unconfirmed, the second chooses.
    """
    agreed, shifted = Counter(), Counter()
    clocks = {sid: guide.get('family', sid) for sid, guide in guides.items()}
    for _, home, lines in channels():
        ranked, groups = grouped(lines, guides, home)
        # Streaming services repeat programmes at other hours on purpose.
        linear = [s for s in lines if not guides[s].get('platform')]
        winners = ranked[0][1] if ranked and (len(ranked) == 1 or ranked[0][0] > ranked[1][0]) else None
        for members in groups:
            for clock in {clocks[s] for s in members if s in linear}:
                mine = [s for s in members if clocks[s] == clock]
                others = [s for s in linear if clocks[s] != clock]
                if any(s in members for s in others):
                    agreed[clock] += 1
                elif members is not winners and any(relation(lines[m]['line'], lines[s]['line']) == 'shift'
                        for m in mine for s in others if winners is None or s in winners):
                    shifted[clock] += 1
    wrong = {sid for sid, c in clocks.items() if shifted[c] >= 2 and shifted[c] > agreed[c]}
    alone = {sid for sid, c in clocks.items() if sid not in wrong
             and (shifted[c] < 3 or shifted[c] <= 0.1 * (shifted[c] + agreed[c]))
             and (agreed[c] >= 3 or not guides[sid].get('second') or sid in proved)}
    result, reasons = {}, Counter(wrongHours=len(wrong))
    for channel_id, home, lines in channels():
        lines = {s: v for s, v in lines.items() if s not in wrong}
        ranked, _ = grouped(lines, guides, home) if lines else ([], [])
        if not ranked:
            reasons['otherPlatform' if lines else 'onlyWrongHours'] += 1
        elif (members := settle(ranked, lines, present.get(channel_id))) is None:
            reasons['disputed'] += 1
        elif ranked[0][0][1] == 1 and not any(s in alone for s in members):
            reasons['unconfirmed'] += 1
        else:
            result[channel_id] = sorted(members, key=lambda s: (s not in alone, guides[s].get('second', False),
                home not in guides[s]['countries'], -TIERS[lines[s]['tier']], -(reach(lines[s]['line']) // HOUR), s))
    return result, reasons, {'agreed': dict(agreed), 'shifted': dict(shifted), 'wrong': sorted(wrong),
                             'alone': sorted(alone & {s for s in guides if guides[s].get('second')})}


def store_channel(conn, guide, row, now):
    """Write one schedule. Returns what happened, as the name of a counter."""
    channel_id, sid, original = row['channel_id'], guide['id'], row['original_id']
    job = conn.execute('SELECT * FROM discovery_jobs WHERE channel_id=? AND active=1', (channel_id,)).fetchone()
    old = conn.execute('SELECT * FROM epg_mapping_approvals WHERE channel_id=?', (channel_id,)).fetchone()
    if old and (old['revoked'] or old['locked'] or json.loads(old['evidence']).get('automaticAdmission') != POLICY):
        return 'coveredElsewhere'
    channel = json.loads(job['payload'])
    line = [r for r in row['line'] if r[0] < now + AHEAD][:MAX_PROGRAMMES]
    same = old and (old['source_id'], old['original_id'], old['catalog_identity_hash']) == (sid, original, job['identity_hash'])
    if same:
        stored = [tuple(r) for r in conn.execute('''SELECT starts,stops,title FROM epg_programmes WHERE channel_id=?
            AND source_id=? AND original_id=? AND stops>? ORDER BY starts''', (channel_id, sid, original, now - PAST))]
        last = max((a for a, _, _ in stored), default=0)
        if (last >= min(now + EXTEND, reach(line))
                and [r for r in stored if r[1] > now] == [r for r in row['line'] if r[1] > now and r[0] <= last]):
            return 'kept'
        # Keep what has just ended if the new guide starts later.
        line = [r for r in stored if r[1] <= line[0][0]] + line
    digest = conn.execute('SELECT content_sha256 FROM source_health WHERE id=?', (sid,)).fetchone()[0]
    conn.execute('INSERT OR REPLACE INTO source_identities VALUES(?,?,?,?,?,?,?,?,?)',
        (sid, original, row['names'], now, now, digest, 'public_guide', line[0][0], line[-1][1]))
    store.approve_mapping(conn, channel_id, sid, original, confidence=CONFIDENCE, locked=False, now=now,
        in_transaction=True, evidence={'automaticAdmission': POLICY, 'evidenceUrl': guide['evidenceUrl'],
            'countryCode': channel['countryCode'], 'regionCode': channel.get('regionCode'),
            'sourceCountryCode': channel['countryCode'], 'sourceRegionCode': channel.get('regionCode'),
            'sameChannelAndDelayVersion': True, 'matchedName': channel['name'], 'matchedBy': row['tier']})
    provenance = json.dumps(store.expected_provenance(store._approved(conn, channel_id)), sort_keys=True)
    content = discovery.fingerprint([sid, original, provenance, line])
    conn.execute('DELETE FROM epg_programmes WHERE channel_id=?', (channel_id,))
    conn.executemany('INSERT INTO epg_programmes VALUES(?,?,?,?,?,?,?)',
        [(channel_id, sid, original, a, b, title, provenance) for a, b, title in line])
    conn.execute('''INSERT INTO epg_schedule_state VALUES(?,?,?,?,NULL,NULL,?,?) ON CONFLICT(channel_id)
        DO UPDATE SET content_hash=excluded.content_hash,last_success=excluded.last_success,
        last_checked=excluded.last_checked,last_error=NULL,coverage_start=excluded.coverage_start,
        coverage_end=excluded.coverage_end''', (channel_id, content, now, now, line[0][0], line[-1][1]))
    return 'newChannels' if old is None else 'updatedChannels'


def choose(conn, directory, guides, now, lock_wait):
    """Compare what all guides say and store the outcome in one transaction."""
    channels = candidates(conn, guides, now)
    proved = {name[17:] for name, value in conn.execute("SELECT name,value FROM epg_checkpoints WHERE name LIKE 'guide_hour_proof:%'")
              if now - json.loads(value) < 3 * 86400}
    present = dict(tuple(r) for r in conn.execute('SELECT channel_id,source_id FROM epg_mapping_approvals WHERE revoked=0'))
    picked, reasons, clocks = decide(channels, guides, proved, present)
    with guide_writers_paused(directory, lock_wait), conn:
        conn.execute('BEGIN IMMEDIATE')
        outcome = Counter()
        for channel_id, _, lines in channels():
            # Something may have changed while the lock was awaited.
            order = [s for s in picked.get(channel_id, ()) if s in lines]
            if order:
                # Changing between guides that agree would only cost a download, unless one ends too soon.
                near = lambda s: min(reach(lines[s]['line']), now + EXTEND)
                mine = present.get(channel_id)
                sid = max(([mine] if mine in order else []) + order, key=near)
                outcome[store_channel(conn, guides[sid], lines[sid], now)] += 1
        conn.execute('DELETE FROM epg_guide_candidates WHERE until<?', (now,))
        # A guide read once a day has ever less to compare as its day goes by. That it agreed
        # with others holds for a while; hours that start to differ still rule it out at once.
        conn.executemany('INSERT OR REPLACE INTO epg_checkpoints VALUES(?,?)', [('guide_hour_proof:' + s, json.dumps(now))
            for s in clocks['alone'] if clocks['agreed'].get(guides[s].get('family', s), 0) >= 3])
        conn.execute('INSERT OR REPLACE INTO epg_checkpoints VALUES(?,?)', ('public_guide_clocks', json.dumps(clocks)))
    return {**reasons, **outcome}


def due(conn, guides, now):
    """Overdue guides, most overdue first. A renamed card makes its guide due early."""
    with conn:
        for guide in guides.values():
            conn.execute('''INSERT INTO source_health(id,url,configuration) VALUES(?,?,?) ON CONFLICT(id) DO UPDATE
                SET configuration=excluded.configuration WHERE configuration<>excluded.configuration''',
                (guide['id'], guide['url'], json.dumps(guide, sort_keys=True)))
        # Guides come and go with the lists. One that is gone is not overdue; one that is back is due.
        for sid, state in conn.execute("SELECT id,state FROM source_health WHERE id LIKE 'public-guide-%'").fetchall():
            if (sid in guides) == (state == 'retired'):
                conn.execute('UPDATE source_health SET state=?,next_retry=?,failures=0 WHERE id=?',
                    ('pending', 0, sid) if sid in guides else ('retired', now + 3650 * 86400, sid))
    renamed = {row[0] for row in conn.execute('''SELECT DISTINCT a.source_id FROM epg_mapping_approvals a
        JOIN discovery_jobs j ON j.channel_id=a.channel_id AND j.active=1
        WHERE a.source_id LIKE 'public-guide-%' AND a.revoked=0 AND a.catalog_identity_hash!=j.identity_hash''')}
    health = {row['id']: row for row in conn.execute("SELECT * FROM source_health WHERE id LIKE 'public-guide-%'")}
    ready = []
    for order, guide in enumerate(guides.values()):
        row = health[guide['id']]
        # Publishers that ask for one read a day are never read early.
        early = guide['id'] in renamed and guide['refreshSeconds'] < 86400 and (row['last_attempt'] or 0) < now - 1800
        if row['next_retry'] <= now or early:
            ready.append((row['next_retry'], order, guide, row['failures']))
    return [item[2:] for item in sorted(ready, key=lambda item: item[:2])]


def covered(conn, now):
    return conn.execute('''SELECT count(*) FROM epg_mapping_approvals a JOIN epg_schedule_state s ON s.channel_id=a.channel_id
        JOIN discovery_jobs j ON j.channel_id=a.channel_id AND j.active=1 AND j.identity_hash=a.catalog_identity_hash
        WHERE a.source_id LIKE 'public-guide-%' AND a.revoked=0 AND s.coverage_end>?''', (now,)).fetchone()[0]


def all_guides(known, directory=None):
    """Guides by ID, the built-in ones first."""
    guides = {s['id']: s for s in SOURCES}
    local = [s for s in sites.guides() if (Path(directory) / s['file']).is_file()] if directory else []
    for listed in (*known.get('lists', {}).values(), local, search.found(directory) if directory else ()):
        for guide in listed:
            guides.setdefault(guide['id'], guide)
    return guides


def migrate(conn):
    discovery.migrate(conn)
    store.migrate(conn)
    if conn.execute("SELECT 1 FROM sqlite_master WHERE name='epg_guide_candidates'").fetchone():
        return
    # What the guides say has not been kept before: read them all again now.
    with conn:
        conn.execute("UPDATE source_health SET next_retry=0 WHERE id LIKE 'public-guide-%'")
    conn.execute('''CREATE TABLE IF NOT EXISTS epg_guide_candidates (
        channel_id TEXT NOT NULL, source_id TEXT NOT NULL, original_id TEXT NOT NULL, identity_hash TEXT NOT NULL,
        tier TEXT NOT NULL, names TEXT NOT NULL, line BLOB NOT NULL, until INTEGER NOT NULL, read_at INTEGER NOT NULL,
        PRIMARY KEY(channel_id,source_id))''')


def run(root=DATA, *, now=None, fetcher=fetch, lock_wait=60, clock=time.monotonic):
    now = int(time.time()) if now is None else now
    directory = Path(root) / 'epg'
    result = {'stage': 'public_guides', 'checkedAtUtc': now, 'state': 'idle', 'error': None}
    directory.mkdir(parents=True, exist_ok=True)
    with (directory / 'public-guides.lock').open('a') as owner:
        try:
            fcntl.flock(owner, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return {**result, 'state': 'already_running'}
        conn = database(directory)
        try:
            migrate(conn)
            known = index.load(directory)
            guides, direct = all_guides(known, directory), known.get('direct', {})
            ready = due(conn, guides, now)
            cards = Cards(discovery.catalog_index(root).values(), known.get('names', {}), known.get('renamed', {})) if ready else None
            # Some guides use the IDs of the iptv-org list themselves.
            own = {i + ('@' + f if f else ''): [i, f] for i, held in cards.stations.items() for f in {'', *(f for f, _ in held)}} if cards else {}
            del known
            started, reads = clock(), []
            for guide, failures in ready[:MAX_GUIDES]:
                if clock() - started > RUN_SECONDS:
                    break
                retry = now + min(guide['refreshSeconds'], 900 * 2 ** min(failures, 6))
                with conn:  # before any network use, so a killed run cannot repeat at once
                    conn.execute('UPDATE source_health SET last_attempt=?,failures=failures+1,next_retry=? WHERE id=?',
                        (now, retry, guide['id']))
                try:
                    with tempfile.TemporaryFile() as body:
                        digest = local_copy(directory / guide['file'], body) if guide.get('file') else fetcher(guide, body)
                        body.seek(0)
                        found, rejected, listed = matches(cards, guide, body, now,
                            own if guide.get('ids') else direct.get(guide.get('direct'), {}))
                    remember(conn, guide, found, digest, now)
                    if rejected.get('clockProved'):
                        with conn:
                            conn.execute('INSERT OR REPLACE INTO epg_checkpoints VALUES(?,?)',
                                ('guide_hour_proof:' + guide['id'], json.dumps(now)))
                    reads.append({'sourceId': guide['id'], 'guideChannels': listed, 'matched': len(found), 'rejected': dict(rejected)})
                except (EpgError, OSError, ValueError, sqlite3.Error) as error:
                    code = str(error) if isinstance(error, EpgError) else 'guide_unavailable'
                    with conn:
                        conn.execute("UPDATE source_health SET state='failed',last_failure=?,last_error=? WHERE id=?",
                            (now, code, guide['id']))
                    reads.append({'sourceId': guide['id'], 'error': code})
            failed = [r for r in reads if 'error' in r]
            result.update(state='processed' if reads else 'idle', guides=len(guides), waitingGuides=len(ready) - len(reads),
                reads=reads, guidesRead=len(reads), matched=sum(r.get('matched', 0) for r in reads), failedGuides=len(failed),
                error=failed[0]['error'] if failed else None, sourceId=failed[0]['sourceId'] if failed else None)
            try:
                # Also without a new guide: stored schedules are extended from what is known.
                result.update(choose(conn, directory, guides, now, lock_wait))
            except BlockingIOError:
                result['state'] = 'waiting_for_lock'  # what was read is kept; the next run compares it
            result['coveredChannels'] = covered(conn, now)
            with conn:
                conn.execute('INSERT OR REPLACE INTO epg_checkpoints VALUES(?,?)', ('public_guides', json.dumps(result)))
            return result
        finally:
            conn.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--data-dir', type=Path, default=DATA)
    args = parser.parse_args()
    print(json.dumps(run(args.data_dir), ensure_ascii=False))


if __name__ == '__main__':
    main()
