"""Schedules from general public guides, for channels no publisher feed covers.

Each run reads the one guide that is most overdue. A station gets a schedule only
when its full name is the same in both places, the name is unique in the guide and
in the catalogue of that country, and the catalogue's own identifier agrees. There
is no fuzzy matching. Only titles and times are kept.

Some guides label their times with the wrong zone. Known cases are corrected, and
every guide is compared with the others before use: one that has the same programmes
at other hours is refused as a whole.

A schedule is replaced by a newer one, never by nothing: when a guide is down, drops
a station or runs out, the last rows stay until another guide has the station.
Publisher feeds and reviewed mappings always win; this worker does not touch them.
"""
import argparse
from collections import Counter, defaultdict
import fcntl
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import tempfile
import time
import unicodedata
import urllib.error
import urllib.request
import zlib
from xml.parsers import expat

from catalog_inventory import DATA
import epg_discovery as discovery
from epg_ingest import EpgError, NoRedirect, database, timestamp
from epg_publish_worker import guide_writers_paused
import epg_store as store
from process_channel_inventory import _HTTPSHandler
from source_registry import validate_public_url

POLICY = store.PUBLIC_GUIDE_POLICY
FORMAT = 'public-guide-xmltv'
LICENSE = 'Operator-authorized public schedule facts; titles and times only'
CONFIDENCE = 0.97
GREATER_CHINA = ('CN', 'HK', 'MO', 'TW')
# Countries with one national schedule. The United States and Australia are left
# out: the same name carries different schedules by coast or state there. So is
# Vietnam, whose only guide is 13 hours off and over by the time it is corrected.
EPGPW = ('BR', 'CA', 'DE', 'FR', 'GB', 'ID', 'IN', 'NZ', 'PH', 'RU', 'SG', 'ZA')
EPGSHARE = {
    'AE1': 'AE', 'AT1': 'AT', 'BE2': 'BE', 'BG1': 'BG', 'BR1': 'BR', 'BR2': 'BR', 'CA2': 'CA', 'CH1': 'CH',
    'CL1': 'CL', 'CO1': 'CO', 'CZ1': 'CZ', 'DE1': 'DE', 'ES1': 'ES', 'FI1': 'FI', 'FR1': 'FR', 'GR1': 'GR',
    'HR1': 'HR', 'HU1': 'HU', 'ID1': 'ID', 'IL1': 'IL', 'IN1': 'IN', 'IN4': 'IN', 'IT1': 'IT', 'KR1': 'KR',
    'NL1': 'NL', 'PL1': 'PL', 'PT1': 'PT', 'RO1': 'RO', 'RO2': 'RO', 'RS1': 'RS', 'SE1': 'SE', 'SG1': 'SG',
    'SK1': 'SK', 'TR1': 'TR', 'TR3': 'TR', 'UK1': 'GB', 'ZA1': 'ZA'}
HOUR = 3600
# epg.pw writes Beijing time and calls it UTC, for every country. Its correction counts
# only while another guide confirms it; most of its countries have no second guide.
EPGPW_CLOCK = {'labels': {'+0000': '+0800'}, 'family': 'epgpw'}
CLOCK_VALID_SECONDS = 2 * 86400
# Name, guide, where it is described, countries, seconds between reads, clock.
# Order matters only for the first round: guides that can check others come first.
SOURCES = tuple({'id': 'public-guide-' + name, 'url': url, 'format': FORMAT, 'evidenceUrl': page,
                 'countries': list(countries), 'refreshSeconds': refresh, **({'clock': clock} if clock else {})}
    for name, url, page, countries, refresh, clock in (
        ('zsdc', 'https://epg.zsdc.eu.org/t.xml.gz', 'https://epg.zsdc.eu.org/', GREATER_CHINA, 3 * HOUR, None),
        ('112114', 'https://epg.112114.xyz/pp.xml', 'https://epg.112114.xyz/', GREATER_CHINA, 3 * HOUR, None),
        *((f'epgshare-{f.lower()}', f'https://epgshare01.online/epgshare01/epg_ripper_{f}.xml.gz',
           'https://epgshare01.online/epgshare01/', (c,), 6 * HOUR, None) for f, c in EPGSHARE.items()),
        *((f'epgpw-{c.lower()}', f'https://epg.pw/xmltv/epg_{c}.xml.gz', 'https://epg.pw/xmltv.html',
           GREATER_CHINA, 4 * HOUR, EPGPW_CLOCK) for c in ('CN', 'HK', 'TW')),
        *((f'epgpw-{c.lower()}', f'https://epg.pw/xmltv/epg_{c}.xml.gz', 'https://epg.pw/xmltv.html',
           (c,), 6 * HOUR, EPGPW_CLOCK) for c in EPGPW)))

MAX_COMPRESSED, MAX_DECODED, FETCH_SECONDS = 32 << 20, 192 << 20, 75
MAX_PROGRAMMES = 120  # per channel
# Stored window around the present. Longer than any refresh interval, short enough
# that several hundred channels stay a small download for a phone.
PAST, AHEAD = 2 * HOUR, 30 * HOUR
# Another guide may take a station over once its own has less than this left.
RUNNING_OUT = 5 * HOUR
PLACEHOLDER = re.compile(r'暂无|暂未|未提供|精彩节目|节目预告|以播出为准|no (?:programme|program|information|data|epg)'
                         r'|not available|to be announced|^tba$|нет (?:данных|программы)', re.I)


def name_key(value):
    """Spelling only: case, width, spaces, and a trailing picture-quality label."""
    value = unicodedata.normalize('NFKC', value or '').strip().casefold()
    value = re.sub(r'(?:[\s\[(]+(?:hd|sd|fhd|uhd|4k|1080p|720p)[\])]*|高清|标清|超清)$', '', value)
    return re.sub(r'[\s_-]+', '', value)


def identifier_agrees(channel):
    """The catalogue's structured ID must name the same station in the same country.

    Chinese and Cyrillic names are specific enough without one, as long as the ID,
    if there is one, does not point to another country.
    """
    key = name_key(channel['name'])
    match = re.fullmatch(r'([A-Za-z0-9]+)\.([a-z]{2})(?:@.*)?', channel.get('epgId') or '')
    if match:
        country = {'uk': 'GB'}.get(match[2], match[2].upper())
        if country != channel['countryCode'] and not {country, channel['countryCode']} <= set(GREATER_CHINA):
            return False
        token, plain = match[1].casefold(), re.sub(r'[^a-z0-9]', '', key)
        return not key.isascii() or bool(plain) and (plain in token or token in plain)
    return not key.isascii() or (channel['countryCode'] in GREATER_CHINA
        and bool(re.fullmatch(r'(?:cctv|cgtn)[a-z0-9+]*', key)))


# Two guides have these an hour apart, and nothing here tells which one is right.
UNSETTLED = {'antenainternational', 'protvinternational'}


def wanted(channels, countries):
    """Catalogue channels by name, without any name that two cards share."""
    names = defaultdict(list)
    for channel in channels:
        if channel.get('countryCode') in countries:
            names[name_key(channel['name'])].append(channel)
    result = {}
    for key, cards in names.items():
        if len(cards) > 1:
            # One card may carry the plain name as its ID; the others are variants.
            cards = [c for c in cards if name_key(c.get('epgId')) == key]
        if key and key not in UNSETTLED and len(cards) == 1 and (identifier_agrees(cards[0]) or name_key(cards[0].get('epgId')) == key):
            result[key] = cards[0]
    return result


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


def read_guide(stream, keys, now, labels={}):
    """Names of all guide channels, and the near schedule of those we have a card for."""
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
                         if any(key in keys for key in names.get(identity, ())) else None)
        elif tag == 'display-name' and channel or tag == 'title' and programme and programme[3] is None:
            field = tag
            text.clear()

    def end(tag):
        nonlocal channel, programme, field
        if tag == field:
            field, value = None, ' '.join(''.join(text).split())
            if tag == 'title':
                programme[3] = value
            elif name_key(value):
                names[channel].add(name_key(value))
                spelled[channel].add(value)
        elif tag == 'channel':
            channel = None
        elif tag == 'programme' and programme:
            (identity, begins, ends, title), programme = programme, None
            try:
                a, b = (timestamp(v[:-5] + labels.get(v[-5:], v[-5:])) for v in (begins, ends))
            except EpgError:
                return  # no explicit offset, no reliable time
            if title and len(title) <= 512 and title.isprintable() and a < b and b > now - PAST and a < now + AHEAD:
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
    if (len({title for _, _, title in result}) < 3
            or sum(bool(PLACEHOLDER.search(title)) for _, _, title in result) * 2 > len(result)):
        return None
    if not any(a <= now < b for a, b, _ in result) or not any(a > now for a, _, _ in result):
        return None
    return result[:MAX_PROGRAMMES]


def matches(channels, source, stream, now):
    cards = wanted(channels, source['countries'])
    names, spelled, rows = read_guide(stream, cards, now, source.get('clock', {}).get('labels', {}))
    owners = defaultdict(set)
    for identity, keys in names.items():
        for key in keys:
            if key in cards:
                owners[key].add(identity)
    found, reasons = {}, Counter()
    for key, identities in owners.items():
        lines = {i: line for i in identities if (line := schedule(rows.get(i, ()), now))}
        if not lines:
            reasons['no_schedule'] += 1
        elif len({json.dumps(line) for line in lines.values()}) > 1:
            # The guide lists the name twice with different programmes.
            reasons['ambiguous_in_guide'] += 1
        else:
            identity = min(lines)
            if len(identity) <= 256:
                found[cards[key]['id']] = (cards[key], identity, spelled[identity][:16], lines[identity])
    return found, reasons, len(names)


def compare_clocks(conn, source, found):
    """How many stations other guides confirm, and how many they have at other hours."""
    same = shifted = 0
    family = source.get('clock', {}).get('family', source['id'])
    for channel_id, (_, _, _, line) in found.items():
        other = defaultdict(list)
        for row in conn.execute("""SELECT p.starts,p.title FROM epg_programmes p JOIN epg_mapping_approvals a
                ON a.channel_id=p.channel_id AND a.source_id=p.source_id AND a.revoked=0
                WHERE p.channel_id=? AND p.source_id!=? AND p.source_id NOT LIKE ?""",
                (channel_id, source['id'], 'public-guide-' + family + '-%')):
            other[name_key(row['title'])[:6]].append(row['starts'])
        # Titles that run all day say nothing about the hour.
        mine = [(a, name_key(title)[:6]) for a, _, title in line]
        mine = [(a, key) for a, key in mine if 0 < len(other[key]) <= 4]
        if len(mine) < 4:
            continue
        def share(shift):
            return sum(any(abs(a + shift - b) <= 600 for b in other[key]) for a, key in mine) / len(mine)
        if share(0) >= 0.4:
            same += 1
        elif max(share(shift) for half in range(1, 28) for shift in (half * 1800, -half * 1800)) >= 0.5:
            shifted += 1
    return same, shifted


def check_clock(conn, source, found, now):
    """Refuse a guide whose times are, or might be, hours off. Caller owns the transaction."""
    same, shifted = compare_clocks(conn, source, found)
    if shifted >= 2 and shifted > same:
        raise EpgError('clock_differs_from_other_guides')
    clock = source.get('clock', {})
    if 'family' in clock:
        name = 'public_guide_clock:' + clock['family']
        if same >= 3:
            conn.execute('INSERT OR REPLACE INTO epg_checkpoints VALUES(?,?)', (name, json.dumps(now)))
        row = conn.execute('SELECT value FROM epg_checkpoints WHERE name=?', (name,)).fetchone()
        if not row or now - json.loads(row[0]) > CLOCK_VALID_SECONDS:
            raise EpgError('clock_not_confirmed')


def store_channel(conn, source, match, digest, now):
    """Write one match. Returns what happened, as the name of a counter."""
    channel, original, names, line = match
    channel_id, sid = channel['id'], source['id']
    job = conn.execute('SELECT * FROM discovery_jobs WHERE channel_id=? AND active=1', (channel_id,)).fetchone()
    identity = {key: channel.get(key) for key in ('id', 'name', 'epgId', 'countryCode', 'regionCode')}
    if not job or job['identity_hash'] != discovery.fingerprint(identity):
        return 'catalogueBehind'  # the guide jobs have not seen the new card yet
    old = conn.execute('SELECT * FROM epg_mapping_approvals WHERE channel_id=?', (channel_id,)).fetchone()
    current = conn.execute('SELECT * FROM epg_schedule_state WHERE channel_id=?', (channel_id,)).fetchone()
    if old:
        if old['revoked'] or old['locked'] or json.loads(old['evidence']).get('automaticAdmission') != POLICY:
            return 'coveredElsewhere'
        until = (current['coverage_end'] or 0) if current else 0
        if old['catalog_identity_hash'] == job['identity_hash'] and until > now:
            if old['source_id'] != sid and until > now + RUNNING_OUT:
                return 'coveredElsewhere'
            if line[-1][1] < until and (old['source_id'] != sid or line[-1][1] < now + RUNNING_OUT):
                return 'kept'  # what we have reaches further
    conn.execute('INSERT OR REPLACE INTO source_identities VALUES(?,?,?,?,?,?,?,?,?)',
        (sid, original, json.dumps(names, ensure_ascii=False), now, now, digest, 'public_guide', line[0][0], line[-1][1]))
    store.approve_mapping(conn, channel_id, sid, original, confidence=CONFIDENCE, locked=False, now=now,
        in_transaction=True, evidence={'automaticAdmission': POLICY, 'evidenceUrl': source['evidenceUrl'],
            'countryCode': channel['countryCode'], 'regionCode': channel.get('regionCode'),
            'sourceCountryCode': channel['countryCode'], 'sourceRegionCode': channel.get('regionCode'),
            'sameChannelAndDelayVersion': True, 'matchedName': channel['name']})
    provenance = json.dumps(store.expected_provenance(store._approved(conn, channel_id)), sort_keys=True)
    # Keep what has just ended if the new guide starts later.
    line = [tuple(row) for row in conn.execute('''SELECT starts,stops,title FROM epg_programmes WHERE channel_id=?
        AND source_id=? AND original_id=? AND stops>? AND stops<=? ORDER BY starts''',
        (channel_id, sid, original, now - PAST, line[0][0]))] + line
    content = discovery.fingerprint([sid, original, provenance, line])
    changed = not current or current['content_hash'] != content
    if changed:
        conn.execute('DELETE FROM epg_programmes WHERE channel_id=?', (channel_id,))
        conn.executemany('INSERT INTO epg_programmes VALUES(?,?,?,?,?,?,?)',
            [(channel_id, sid, original, a, b, title, provenance) for a, b, title in line])
    conn.execute('''INSERT INTO epg_schedule_state VALUES(?,?,?,?,NULL,NULL,?,?) ON CONFLICT(channel_id)
        DO UPDATE SET content_hash=excluded.content_hash,last_success=excluded.last_success,
        last_checked=excluded.last_checked,last_error=NULL,coverage_start=excluded.coverage_start,
        coverage_end=excluded.coverage_end''', (channel_id, content, now, now, line[0][0], line[-1][1]))
    return 'newChannels' if old is None else 'updatedChannels' if changed else 'unchanged'


def apply(conn, source, found, digest, now):
    """All matches of one guide in one transaction."""
    with conn:
        conn.execute('BEGIN IMMEDIATE')
        grant = conn.execute('SELECT revoked FROM epg_data_grants WHERE source_id=?', (source['id'],)).fetchone()
        if grant and grant['revoked']:
            raise EpgError('source_disabled_by_operator')
        check_clock(conn, source, found, now)
        conn.execute("""UPDATE source_health SET state='healthy',failures=0,last_success=?,last_error=NULL,
            content_sha256=?,next_retry=? WHERE id=?""", (now, digest, now + source['refreshSeconds'], source['id']))
        if not grant:
            store.approve_data_use(conn, source['id'], source_url=source['url'], evidence_url=source['evidenceUrl'],
                programme_data_permission=True, data_license=LICENSE, now=now, in_transaction=True)
        return Counter(store_channel(conn, source, match, digest, now) for match in found.values())


def due(conn, now):
    """The most overdue guide. A renamed card makes its guide due early."""
    with conn:
        for source in SOURCES:
            conn.execute('INSERT OR IGNORE INTO source_health(id,url,configuration) VALUES(?,?,?)',
                (source['id'], source['url'], json.dumps(source, sort_keys=True)))
    renamed = {row[0] for row in conn.execute('''SELECT DISTINCT a.source_id FROM epg_mapping_approvals a
        JOIN discovery_jobs j ON j.channel_id=a.channel_id AND j.active=1
        WHERE a.source_id LIKE 'public-guide-%' AND a.revoked=0 AND a.catalog_identity_hash!=j.identity_hash''')}
    ready = []
    for order, source in enumerate(SOURCES):
        row = conn.execute('SELECT * FROM source_health WHERE id=?', (source['id'],)).fetchone()
        if row['next_retry'] <= now or source['id'] in renamed and (row['last_attempt'] or 0) < now - 1800:
            ready.append((row['next_retry'], order, source, row['failures']))
    if not ready:
        return None, 0, 0
    _, _, source, failures = min(ready, key=lambda item: item[:2])
    return source, failures, len(ready)


def covered(conn, now):
    return conn.execute('''SELECT count(*) FROM epg_mapping_approvals a JOIN epg_schedule_state s ON s.channel_id=a.channel_id
        JOIN discovery_jobs j ON j.channel_id=a.channel_id AND j.active=1 AND j.identity_hash=a.catalog_identity_hash
        WHERE a.source_id LIKE 'public-guide-%' AND a.revoked=0 AND s.coverage_end>?''', (now,)).fetchone()[0]


def run(root=DATA, *, now=None, fetcher=fetch, lock_wait=60):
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
            discovery.migrate(conn)
            store.migrate(conn)
            source, failures, waiting = due(conn, now)
            result.update(coveredChannels=covered(conn, now), waitingGuides=waiting)
            if source is None:
                return result
            result.update(state='processed', sourceId=source['id'])
            retry = now + min(source['refreshSeconds'], 900 * 2 ** min(failures, 5))
            with conn:  # before any network use, so a killed run cannot repeat at once
                conn.execute('UPDATE source_health SET last_attempt=?,failures=failures+1,next_retry=? WHERE id=?',
                    (now, retry, source['id']))
            try:
                with tempfile.TemporaryFile() as body:
                    digest = fetcher(source, body)
                    body.seek(0)
                    found, reasons, listed = matches(discovery.catalog_index(root).values(), source, body, now)
                result.update(guideChannels=listed, matched=len(found), rejected=dict(reasons))
                with guide_writers_paused(directory, lock_wait):
                    result.update(apply(conn, source, found, digest, now))
            except BlockingIOError:
                # Not the guide's fault; read it again with the next run.
                with conn:
                    conn.execute('UPDATE source_health SET failures=?,next_retry=0 WHERE id=?', (failures, source['id']))
                return {**result, 'state': 'waiting_for_lock'}
            except (EpgError, OSError, ValueError, sqlite3.Error) as error:
                code = str(error) if isinstance(error, EpgError) else 'guide_unavailable'
                with conn:
                    conn.execute("UPDATE source_health SET state='failed',last_failure=?,last_error=? WHERE id=?",
                        (now, code, source['id']))
                result.update(error=code, failedGuides=1)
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
