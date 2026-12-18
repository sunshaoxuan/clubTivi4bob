"""Find further addresses for thinly served channels, and new channels, on a timer.

Input: public GitHub playlists (a rotating repository search, plus every repository
that already supplied an approved address), candidates the AI discovery lane left
behind, and new bare-IP or token addresses from the registered public sources.

Each candidate must name exactly one known channel, or a new one whose country is
known, and its media must arrive. Then the existing rules decide: an address on a broadcaster or public distribution platform goes online;
a token, a bare IP or an unlisted origin waits at /admin#route-leads. Addresses
with account credentials are dropped. Text from repositories is data only.
"""
import collections
import concurrent.futures
import hashlib
import itertools
import json
import re
import sqlite3
import time
import unicodedata
from contextlib import closing, contextmanager
from pathlib import Path
from urllib.parse import quote, urlsplit

from add_route_leads import add, origin_allowed
from catalog_inventory import DATA, database as inventory
from channel_matching import COUNTRIES, _compatible, profile
from market_review_admin import catalog_lock
from process_channel_inventory import _television_media, probe
from public_source_catalog import _candidate_url, _group
import route_lead_review as review

ENOUGH = 3              # routes after which a channel needs no further search
REPOSITORIES = 8        # repositories read per run
FILES = 6               # playlists per repository
FILE_BYTES = 3 * 1024 * 1024
TESTS = 160             # addresses tested per run
PER_CHANNEL = 2
PER_HOST = 12
NEW_CHANNELS = 40       # of these kept for new channels, which would otherwise never get a turn
REVIEWS = 40            # addresses added to the review page per run
REVIEW_QUEUE = 200      # playable addresses waiting there before supply pauses
RETEST = 7 * 86400
RESCAN = 3 * 86400
SEARCHES = ('iptv m3u', 'iptv playlist', 'iptv 直播源', 'm3u8 live tv', 'iptv 中国', 'free iptv channels', 'iptv россия',
            'tv canales m3u', 'iptv world', '电视直播 m3u', 'iptv europe', 'iptv arabic')
_ADULT = re.compile(r'(?<![a-z])(?:xxx|porn|adult|18\+|erotic|playboy|brazzers|hustler)(?![a-z])|成人|情色', re.I)


@contextmanager
def memory(directory):
    folder = Path(directory) / 'maintenance'
    folder.mkdir(mode=0o750, parents=True, exist_ok=True)
    with closing(sqlite3.connect(folder / 'supply.sqlite3', timeout=10)) as conn, conn:
        conn.execute('CREATE TABLE IF NOT EXISTS tested (digest TEXT PRIMARY KEY, at INTEGER NOT NULL)')
        conn.execute('CREATE TABLE IF NOT EXISTS repositories (name TEXT PRIMARY KEY, at INTEGER NOT NULL)')
        conn.execute('CREATE TABLE IF NOT EXISTS position (next INTEGER NOT NULL)')
        yield conn


def entries(text):
    """(name, group, url, guide id) from an M3U, or a 'name,url' list with '#genre#' headings."""
    current, group = None, ''
    for raw in text.splitlines()[:60000]:
        line = raw.strip()
        if len(line) > 4096:
            current = None
        elif line.startswith('#EXTINF:'):
            attributes = dict(re.findall(r'([\w-]+)="([^"]{0,256})"', line))
            current = (line.rsplit(',', 1)[-1].strip(), attributes.get('group-title', '').strip(), attributes.get('tvg-id') or None)
        elif line.startswith('#'):
            # Player headers or DRM options: this address does not play on its own.
            if line.startswith(('#EXTVLCOPT', '#KODIPROP', '#EXTHTTP')):
                current = None
        elif re.match(r'https?://', line):
            if current:
                yield current[0], current[1], line, current[2]
            current = None
        elif ',' in line:
            name, value = (part.strip() for part in line.split(',', 1))
            if value == '#genre#':
                group = name
            for url in value.split('#'):
                if re.match(r'https?://', url):
                    yield name, group, url, None


def clean(url):
    """Drop the advertising tail lists append; refuse addresses that were glued together or damaged."""
    url = re.sub(r'\?(?:z[a-z]{2,9}|%E[0-9A-F%]+)?$', '', url)
    if re.search(r'[\\\s<>"`{}]|&quot;|&amp;|.https?://', url):
        raise ValueError('damaged address')
    return url


def candidate(name, group, url, epg, source):
    """A usable candidate, or None. The shared filters refuse credentials and private hosts."""
    try:
        url = clean(url)
        name, group = (re.sub(r'\s*\(Backup \d+\)|\s+Backups$', '', text) for text in (name, group))
        name = re.sub(r'\s*\[(?:Geo-blocked|Not 24/7)\]', '', unicodedata.normalize('NFKC', name), flags=re.I).strip()
        if not 1 <= len(name) <= 128 or any(ord(c) < 32 for c in name + group) or _ADULT.search(name + ' ' + group):
            return None
        url, network = _candidate_url(url)
        if network != 'public' or not _television_media(name, url):
            return None
    except (ValueError, TypeError):
        return None
    epg = epg if epg and len(epg) <= 128 and not any(ord(c) < 32 for c in epg) else None
    group = _group(name, {'group-title': ' '.join(group.split())[:60]}, ())
    return {'name': name, 'group': group, 'url': url, 'epgId': epg, 'source': source[:128],
            'digest': hashlib.sha256(url.encode()).hexdigest()}


def _github(path):
    from server_worker import github_json
    return github_json(path)


def _document(url):
    from server_worker import fetch
    return fetch(url, limit=FILE_BYTES).decode('utf-8-sig', 'replace')


def from_repositories(directory, now, github=_github, document=_document):
    with review.database(directory) as conn:
        productive = {m[1] for (source,) in conn.execute("SELECT DISTINCT source FROM leads WHERE status='approved'")
                      if (m := re.fullmatch(r'lead:https://github\.com/([\w.-]+/[\w.-]+)', source))}
    with memory(directory) as conn:
        row = conn.execute('SELECT next FROM position').fetchone()
        position = row[0] if row else 0
        conn.execute('DELETE FROM position')
        conn.execute('INSERT INTO position VALUES(?)', (position + 1,))
        recent = {r[0] for r in conn.execute('SELECT name FROM repositories WHERE at>?', (now - RESCAN,))}
        last = dict(conn.execute('SELECT name,at FROM repositories'))
    since = time.strftime('%Y-%m-%d', time.gmtime(now - 14 * 86400))
    failures = 0
    try:
        found = github('search/repositories?q=' + quote(f'{SEARCHES[position % len(SEARCHES)]} pushed:>{since}')
                       + f'&sort=updated&per_page=30&page={1 + position // len(SEARCHES) % 3}').get('items', [])
    except (OSError, ValueError):
        found, failures = [], 1
    names = [item['full_name'] for item in found if isinstance(item, dict) and not item.get('private')
             and re.fullmatch(r'[\w.-]+/[\w.-]+', str(item.get('full_name')))]
    # Half the turns go to repositories that already proved useful, longest unread first.
    known = sorted(productive - recent, key=lambda n: last.get(n, 0))[:REPOSITORIES // 2]
    chosen = list(dict.fromkeys(known + [n for n in names if n not in recent]))[:REPOSITORIES]
    result, read = [], 0
    for name in chosen:
        try:
            tree = github(f'repos/{name}/git/trees/HEAD?recursive=1').get('tree', [])
        except (OSError, ValueError) as error:
            failures += 1
            if getattr(error, 'code', None) in (403, 429):
                break  # GitHub's hourly allowance is used up: the rest keeps its turn for the next run.
            tree = []
        read += 1
        files = [node for node in tree if node.get('type') == 'blob' and 500 <= node.get('size', 0) <= FILE_BYTES
                 and str(node.get('path')).lower().endswith(('.m3u', '.m3u8', '.txt'))]
        files.sort(key=lambda node: (node['path'].lower().endswith('.txt'), -node['size']))
        for node in files[:FILES]:
            try:
                text = document(f"https://raw.githubusercontent.com/{name}/HEAD/{quote(node['path'])}")
            except (OSError, ValueError):
                continue
            result += filter(None, (candidate(n, g, u, e, f'lead:https://github.com/{name}') for n, g, u, e in entries(text)))
        with memory(directory) as conn:
            conn.execute('INSERT OR REPLACE INTO repositories VALUES(?,?)', (name, now))
    return result, read, failures


def from_discovery(directory):
    path = Path(directory) / 'discovery_candidates.sqlite3'
    if not path.is_file():
        return []
    with closing(sqlite3.connect(f'file:{path.as_posix()}?mode=ro', uri=True, timeout=10)) as conn:
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='candidates'").fetchone():
            return []
        rows = conn.execute("SELECT name,group_name,url,source FROM candidates WHERE state='pending'").fetchall()
    return [c for c in (candidate(n, g or '', u, None, 'lead:' + s) for n, g, u, s in rows) if c]


def from_public_sources(conn):
    """New addresses the importer held back because they need approval."""
    from public_source_catalog import SOURCES
    rows = conn.execute('''SELECT p.name,p.group_name,p.url,p.source_id,p.access FROM public_source_routes p
        LEFT JOIN routes r USING(digest) WHERE p.active=1 AND r.digest IS NULL''').fetchall()
    found = (candidate(r['name'], r['group_name'], r['url'], None, SOURCES[r['source_id']]['name'])
             for r in rows if r['source_id'] in SOURCES and json.loads(r['access'])['network'] == 'public')
    return [c for c in found if c]


def _foreign(epg, country):
    """The guide id names another country than the one read from the channel name."""
    suffix = re.search(r'\.([a-z]{2})(?:@|$)', epg or '', re.I)
    return bool(suffix and suffix[1].upper() in COUNTRIES and suffix[1].upper() != country)


def choose(candidates, conn, directory, now):
    """Match candidates to channels; the channels with the fewest working routes come first."""
    live = review.published_routes(directory)['routes']
    failing = {row[0] for row in conn.execute('SELECT r.url FROM route_liveness l JOIN routes r USING(digest) WHERE l.failures>0')} \
        if conn.execute("SELECT 1 FROM sqlite_master WHERE name='route_liveness'").fetchone() else set()
    working = collections.Counter(channel for url, (channel, _) in live.items() if url not in failing)
    published = {channel for channel, _ in live.values()}
    names = collections.defaultdict(list)
    for row in conn.execute('SELECT id,metadata,profile FROM catalog_channels'):
        if row['id'] in published:
            p = json.loads(row['profile'])
            names[p['name']].append((row['id'], json.loads(row['metadata'])['name'], p))
    known = {row[0] for row in conn.execute('SELECT digest FROM routes')}
    with review.database(directory) as leads:
        known |= {hashlib.sha256(row[0].encode()).hexdigest() for row in leads.execute('SELECT url FROM leads')}
    with memory(directory) as tested:
        known |= {row[0] for row in tested.execute('SELECT digest FROM tested WHERE at>?', (now - RETEST,))}
    fitting = []
    for item in candidates:
        if item['digest'] in known:
            continue
        known.add(item['digest'])
        p = profile(item['name'], item['epgId'], item['group'], url=item['url'])
        if not p['name'] or p['conflict'] or p['scope'] or p['kind'] != 'television':
            continue
        same = [entry for entry in names.get(p['name'], ()) if _compatible(p, entry[2])]
        if len(same) == 1:
            identity, name, target = same[0]
            if working[identity] >= ENOUGH:
                continue
            # Without an agreeing country the name alone is weak: a person looks at the picture.
            certain = bool(p['country'] and p['country'] == target['country'])
            fitting.append({**item, 'channelId': identity, 'name': name, 'rank': working[identity], 'certain': certain})
        elif not names.get(p['name']) and p['country'] in COUNTRIES and not _foreign(item['epgId'], p['country']):
            # A country read from the name alone needs a person; a qualified guide id does not.
            fitting.append({**item, 'channelId': '', 'rank': ENOUGH, 'certain': p['qualified'], 'key': p['name']})
    fitting.sort(key=lambda item: (item['rank'], item['digest']))
    channels, hosts = collections.Counter(), collections.Counter()

    def take(items, limit):
        taken = []
        for item in items:
            target, host = item['channelId'] or item['key'], urlsplit(item['url']).hostname
            if len(taken) == limit:
                break
            if channels[target] < PER_CHANNEL and hosts[host] < PER_HOST:
                channels[target] += 1
                hosts[host] += 1
                taken.append(item)
        return taken

    # Half of the new channels can go online at once, half need approval, so neither waits for the other.
    fresh = [item for item in fitting if not item['channelId']]
    direct = take([i for i in fresh if i['certain'] and origin_allowed(i['url'])], NEW_CHANNELS // 2)
    asked = take([i for i in fresh if not (i['certain'] and origin_allowed(i['url']))], NEW_CHANNELS - len(direct))
    existing = take(sorted((i for i in fitting if i['channelId']), key=lambda i: (i['rank'], not origin_allowed(i['url']))),
                    TESTS - len(direct) - len(asked))
    # Alternating, so the review limit is shared by new channels and further routes.
    return direct + [i for pair in itertools.zip_longest(asked, existing) for i in pair if i]


def publish(items, directory, now):
    """Put playing addresses of known platforms online, at the next catalogue publication."""
    added = collections.Counter()
    with catalog_lock(directory), inventory(directory, timeout=300) as conn:
        conn.execute('BEGIN IMMEDIATE')
        for item in items:
            added[bool(item['channelId'])] += add(conn, item, now, reason='discovered-public-route') == 'added'
        conn.commit()
    return added[True], added[False]


def run(directory=DATA, now=None, *, github=_github, document=_document, verifier=probe, framer=review.capture_frame):
    directory = Path(directory)
    now = int(time.time()) if now is None else now
    found, repositories, failures = from_repositories(directory, now, github, document)
    with inventory(directory) as conn:
        pool = from_public_sources(conn) + from_discovery(directory) + found
        chosen = choose(pool, conn, directory, now)
    with concurrent.futures.ThreadPoolExecutor(12) as workers:
        outcomes = list(workers.map(verifier, [item['url'] for item in chosen]))
    result = {'state': 'checked', 'repositories': repositories, 'repositoryFailures': failures, 'candidates': len(pool),
              'tested': len(chosen), 'playing': sum(outcomes), 'routesOnline': 0, 'channelsOnline': 0, 'toReview': 0}
    if len(chosen) >= 30 and not any(outcomes):
        return {**result, 'state': 'no_successful_check'}
    playing = [item for item, ok in zip(chosen, outcomes) if ok]
    online = [item for item in playing if item['certain'] and origin_allowed(item['url'])]
    if online:
        result['routesOnline'], result['channelsOnline'] = publish(online, directory, now)
    with review.database(directory) as conn:
        waiting = conn.execute("SELECT count(*) FROM leads WHERE status='pending' AND playable=1").fetchone()[0]
    direct = {item['digest'] for item in online}
    held = [item for item in playing if item['digest'] not in direct]
    asked = held[:max(0, min(REVIEWS, REVIEW_QUEUE - waiting))]
    if asked:
        # Decoding a 4K picture takes a few hundred megabytes, so only two at a time.
        review.seed(asked, directory, verifier=lambda _: True, framer=framer, now=now, workers=2)
        result['toReview'] = len(asked)
    # Playing addresses beyond the review limit stay untested, so a later run offers them again.
    later = {item['digest'] for item in held[len(asked):]}
    with memory(directory) as conn:
        conn.executemany('INSERT OR REPLACE INTO tested VALUES(?,?)', [(i['digest'], now) for i in chosen if i['digest'] not in later])
        conn.execute('DELETE FROM tested WHERE at<?', (now - RETEST,))
    return result


if __name__ == '__main__':
    print(json.dumps(run(), ensure_ascii=False))
