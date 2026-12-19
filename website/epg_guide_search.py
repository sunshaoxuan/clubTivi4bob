"""Find further public guides on GitHub and add those that prove themselves.

Many people publish the guide they build for themselves as an XMLTV file. Each run asks
GitHub for a few repositories not seen lately and tries the guide files in them. A file
is added only when

  - it has a schedule for channels of ours that no other guide covers,
  - it agrees with guides we already have on at least three channels, and hardly ever
    shows the same programmes at other hours, and
  - it is not the playlist of a reseller or of a streaming service.

A copy of a guide we have does not count as a second opinion. Added guides are read like
all others by epg_public_guides, which compares them again on every run and needs others
to confirm their clock. Each is tried anew after two weeks and dropped if it fails.
"""
import argparse
from collections import Counter
from datetime import datetime, timezone
import fcntl
import json
import os
from pathlib import Path
import re
import sqlite3
import tempfile
import time
from urllib.parse import quote_plus
import zlib

from catalog_inventory import DATA
import epg_discovery as discovery
import epg_guide_index as index
from epg_guide_index import GREATER_CHINA, HOUR, source
from epg_ingest import EpgError, database

FILE = 'guide-search.json'
API = 'https://api.github.com/'
QUERIES = ('epg xmltv', 'epg iptv', 'xmltv guide', 'epg xml', 'tv guide xmltv', 'iptv epg xml.gz', '节目单 epg', 'epg grabber', 'webgrabplus',
           'topic:epg', 'topic:xmltv', 'topic:electronic-program-guide',
           # Where most channels are still without a schedule.
           *('epg ' + place for place in ('usa', 'russia', 'china', 'india', 'italy', 'brasil', 'argentina', 'chile', 'peru', 'mexico', 'colombia',
             'venezuela', 'bolivia', 'dominicana', 'españa', 'france', 'germany', 'netherlands', 'canada', 'romania', 'turkey', 'arabic', 'iraq',
             'pakistan', 'vietnam', 'indonesia', 'thailand', 'philippines', 'korea', 'greece', 'africa')))
PAGES = 3
REPOSITORIES, FILES_EACH, MAX_GUIDES, RUN_SECONDS = 6, 4, 60, 600
AGAIN, RESTING = 14 * 86400, 3 * 86400  # between two looks at one repository; its last change
MIN_GAIN, MIN_AGREED = 3, 3
MIN_AGE = 60 * 86400
MIN_BYTES, MAX_BYTES = 10_000, 48 << 20
# Read already, or built from guides of paid resellers.
KNOWN = {'iptv-org/epg', 'matthuisman/i.mjh.nz', 'jkbeans/epg', 'fazzani/grab'}
SERVICES = re.compile(r'pluto|xumo|tubi|plex|roku|samsung|stirr|distro|runn|rakuten|lg.?channels|freetv|fast.?channels', re.I)
# "UK | SKY NEWS", "FR: TF1 FHD": how resellers' playlists name their streams.
RESOLD = re.compile(r'^\W*[A-Z]{2,3}\s?[|:▎-]\s|\b(?:FHD|HEVC|H\.?265)\b')


def found(directory):
    """Guides added so far."""
    try:
        value = json.loads((Path(directory) / FILE).read_text(encoding='utf8'))
        return [g for g in value['guides'].values() if isinstance(g, dict) and g.get('url', '').startswith('https://raw.githubusercontent.com/')]
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return []


def files(tree):
    """The files of a repository that may be guides, the likeliest first."""
    paths = []
    for item in tree.get('tree') or ():
        path, size = item.get('path', ''), item.get('size') or 0
        if (item.get('type') == 'blob' and re.fullmatch(r'[\w./+@-]{1,180}\.xml(?:\.gz)?', path) and '..' not in path
                and MIN_BYTES <= size <= MAX_BYTES and not SERVICES.search(path)):
            # The same guide is often there twice; the packed one is enough.
            paths.append((not re.search('epg|guide|xmltv', path, re.I), -size if path.endswith('.gz') else 0, path))
    result, stems = [], set()
    for *_, path in sorted(paths, key=lambda p: (p[0], not p[2].endswith('.gz'), p[1], p[2])):
        stem = path.removesuffix('.gz')
        if stem not in stems:
            stems.add(stem)
            result.append(path)
    return result[:FILES_EACH]


def home_of(names, cards):
    """The countries this guide is for: where most names that only one station has belong."""
    spaces = {}
    for (place, key), _ in cards.owner.items():
        spaces.setdefault(key, set()).add(place)
    places = Counter(next(iter(at)) for keys in names.values() for at in [set().union(*(spaces.get(k, set()) for k in keys))] if len(at) == 1)
    if not places:
        return ()
    place, count = places.most_common(1)[0]
    if count < 10 or count < 0.6 * sum(places.values()):
        return ()
    return GREATER_CHINA if place == 'CN' else (place,)


def compare(conn, guide, matched, now):
    """(channels nobody else covers, agreements, shifts, the guide this one copies)."""
    from epg_public_guides import relation
    uncovered = {row[0] for row in conn.execute('''SELECT channel_id FROM discovery_jobs WHERE active=1
        EXCEPT SELECT a.channel_id FROM epg_mapping_approvals a JOIN epg_schedule_state s ON s.channel_id=a.channel_id
        WHERE a.revoked=0 AND a.source_id<>? AND s.coverage_end>?''', (guide['id'], now))}
    agreed = shifted = 0
    copies, shared = Counter(), 0
    for channel_id, (_, _, _, _, line) in matched.items():
        verdicts = []
        for sid, stored in conn.execute('SELECT source_id,line FROM epg_guide_candidates WHERE channel_id=? AND source_id<>? AND until>?',
                                        (channel_id, guide['id'], now)):
            other = [tuple(r) for r in json.loads(zlib.decompress(stored))]
            verdicts.append(relation(line, other))
            low, high = max(line[0][0], other[0][0]), min(line[-1][0], other[-1][0])
            mine, theirs = ({r for r in rows if low <= r[0] < high} for rows in (line, other))
            copies[sid] += len(mine) >= 4 and mine == theirs
        shared += bool(verdicts)
        agreed += 'same' in verdicts
        shifted += 'same' not in verdicts and 'shift' in verdicts
    original = next((sid for sid, n in copies.most_common(1) if n >= MIN_AGREED and n >= 0.6 * shared), None)
    return len(uncovered & set(matched)), agreed, shifted, original


def examine(conn, guide, body, cards, known, now):
    """The guide with its options, or the reason why it is not added."""
    from epg_public_guides import matches, read_guide
    names, spelled, _ = read_guide(body, set(), now)
    every = [n for found_names in spelled.values() for n in found_names[:1]]
    if len(every) < 5:
        return 'no_channels'
    if sum(bool(RESOLD.search(n)) for n in every) > 0.2 * len(every):
        return 'reseller'
    if sum(bool(SERVICES.search(n)) for n in (*every, *spelled)) > 0.1 * 2 * len(every):
        return 'streaming_service'
    guide = {**guide, 'countries': list(home_of(names, cards)), 'ids': True}
    body.seek(0)
    own = {i + ('@' + f if f else ''): [i, f] for i, held in cards.stations.items() for f in {'', *(f for f, _ in held)}}
    matched, _, _ = matches(cards, guide, body, now, own)
    gain, agreed, shifted, original = compare(conn, guide, matched, now)
    if gain < MIN_GAIN:
        return 'nothing_new'
    if agreed < MIN_AGREED or shifted * 5 > agreed:
        return 'clock_unconfirmed'
    if original:
        guide['family'] = known.get(original, {}).get('family', original)
    return {**guide, 'gain': gain}


def run(root=DATA, *, now=None, ask=None, fetcher=None, clock=time.monotonic):
    import epg_public_guides as public
    from epg_site_guides import Reader
    now = int(time.time()) if now is None else now
    ask = ask or (lambda url, reader=Reader(): json.loads(reader._open(url)))
    directory = Path(root) / 'epg'
    result = {'stage': 'guide_search', 'checkedAtUtc': now, 'state': 'searched', 'error': None, 'repositories': 0, 'filesRead': 0,
              'added': 0, 'dropped': 0, 'reasons': {}}
    with (directory / 'guide-search.lock').open('a') as owner:
        try:
            fcntl.flock(owner, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return {**result, 'state': 'already_running'}
        try:
            state = json.loads((directory / FILE).read_text(encoding='utf8'))
            state = {'turn': int(state['turn']), 'seen': dict(state['seen']), 'guides': dict(state['guides'])}
        except (OSError, ValueError, KeyError, TypeError):
            state = {'turn': 0, 'seen': {}, 'guides': {}}
        seen, guides, reasons = state['seen'], state['guides'], Counter()
        fixed = public.all_guides(index.load(directory))
        read = KNOWN | {'/'.join(s['url'].split('/')[3:5]).casefold() for s in fixed.values() if s['url'].startswith('https://raw.githubusercontent.com/')}
        started, before = clock(), set(guides)
        day = lambda t: datetime.fromtimestamp(t, timezone.utc).strftime('%Y-%m-%d')
        try:
            query = quote_plus(QUERIES[state['turn'] % len(QUERIES)])
            page = state['turn'] // len(QUERIES) % PAGES + 1
            state['turn'] += 1  # also when it fails, so one bad query cannot stop the rest
            listed = ask(f'{API}search/repositories?q={query}+pushed:%3E{day(now - RESTING)}+created:%3C{day(now - MIN_AGE)}'
                         f'&sort=stars&per_page=50&page={page}')['items']
            waiting = [(r['full_name'], r['default_branch']) for r in listed
                       if r['full_name'].casefold() not in read and not SERVICES.search(r['full_name']) and r.get('stargazers_count', 0) >= 1]
            # Those in use come first when their time is up, also when no search finds them again.
            used = [(name, seen[name]['branch']) for name in sorted({'/'.join(g['url'].split('/')[3:5]) for g in guides.values()}) if name in seen]
            waiting = [(n, b) for n, b in dict([*used, *waiting]).items() if seen.get(n, {}).get('next', 0) <= now
                       and re.fullmatch(r'[\w.-]+/[\w.-]+', n) and re.fullmatch(r'[\w./-]+', b)]
            known = index.load(directory)
            cards = public.Cards(discovery.catalog_index(root).values(), known.get('names', {}), known.get('renamed', {})) if waiting else None
            del known
            conn = database(directory)
            try:
                public.migrate(conn)
                for name, branch in waiting[:REPOSITORIES]:
                    if clock() - started > RUN_SECONDS:
                        break
                    seen[name] = {'next': now + AGAIN, 'branch': branch}
                    result['repositories'] += 1
                    tree = ask(f'{API}repos/{name}/git/trees/{branch}?recursive=1')
                    for path in files(tree):
                        own = re.sub('[^a-z0-9]+', '-', f'{name}-{path}'.casefold()).strip('-')[:60].strip('-')
                        guide = source('found-' + own, f'https://raw.githubusercontent.com/{name}/{branch}/{path}',
                                       f'https://github.com/{name}', (), 12 * HOUR, second=True)
                        try:
                            with tempfile.TemporaryFile() as body:
                                (fetcher or public.fetch)(guide, body)
                                body.seek(0)
                                outcome = examine(conn, guide, body, cards, {**fixed, **guides}, now)
                        except (EpgError, OSError, ValueError) as error:
                            outcome = str(error) if isinstance(error, EpgError) else 'guide_unavailable'
                        result['filesRead'] += 1
                        if isinstance(outcome, dict) and (guide['id'] in guides or len(guides) < MAX_GUIDES):
                            guides[guide['id']] = outcome
                        else:
                            reasons[outcome if isinstance(outcome, str) else 'enough_guides'] += 1
                            if outcome not in ('guide_unavailable', 'fetch_deadline') and not str(outcome).startswith('http_5'):
                                guides.pop(guide['id'], None)
            finally:
                conn.close()
        except (EpgError, OSError, ValueError, KeyError, TypeError, sqlite3.Error) as error:
            result.update(state='failed', error=str(error) if isinstance(error, EpgError) else 'search_unavailable')
        state['seen'] = {name: v for name, v in seen.items() if v['next'] > now - AGAIN}
        result.update(added=len(set(guides) - before), dropped=len(before - set(guides)), guides=len(guides), reasons=dict(reasons),
                      newGuideIds=sorted(set(guides) - before)[:20], knownRepositories=len(state['seen']))
        pending = directory / ('.' + FILE + '.new')
        pending.write_text(json.dumps(state, ensure_ascii=False), encoding='utf8')
        os.replace(pending, directory / FILE)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--data-dir', type=Path, default=DATA)
    print(json.dumps(run(parser.parse_args().data_dir), ensure_ascii=False))


if __name__ == '__main__':
    main()
