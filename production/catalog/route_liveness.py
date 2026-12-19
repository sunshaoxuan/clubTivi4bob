"""Withhold routes that carry no signal any more, without deleting their records.

Every route checked here was playable once. Four repeated outcomes count:
  gone, no_host   the document (404/410) or the host name no longer exists
  no_signal       the address answers but delivers no media, checked to the clip
  unreachable     no connection, a timeout or a server error
The last two may be temporary or regional when seen from one country, so they
need a day and three days of unbroken failure, and a station's last route needs
a week of "unreachable". A refusal (401/403/451) is usually regional and never
counts. Any successful check, or a viewer who played the route, restores it at
the next publication.
"""
import argparse
import collections
import concurrent.futures
import fcntl
import functools
import http.client
import json
import re
import socket
import time
import urllib.error
import urllib.request
from urllib.parse import urljoin, urlsplit

from catalog_inventory import DATA, database

MIN_FAILURES = 3
ROUTE_SPAN = 3600
# Removing a station's last route hides the station, so it needs a full day.
CHANNEL_SPAN = 24 * 3600
# outcome: (failures, seconds) of unbroken failure before a route is withheld.
CRITERIA = {'gone': (MIN_FAILURES, ROUTE_SPAN), 'no_host': (MIN_FAILURES, ROUTE_SPAN),
            'no_signal': (4, 24 * 3600), 'unreachable': (6, 3 * 86400)}
LAST_UNREACHABLE = 7 * 86400
# More silent routes than this share points at this server's network instead.
MAX_SILENT_SHARE = .2
# Each batch is saved on its own, so an interrupted pass keeps its results.
BATCH = 400
# Publication can hold the write lock for a while; its results are worth waiting for.
LOCK_WAIT = 300
RECENT_PLAYBACK = 3 * 86400
CONTROL_HOSTS = ('www.iana.org', 'www.cloudflare.com')


def renewed_by_client(url):
    """The player opens a fresh session for these, so the stored one may be 404.

    A stored master address is what the player itself opens, so it is checked.

    Keep in step with isReviewedRakutenUkMovieSource in hls_buffer_proxy.dart.
    """
    parts = urlsplit(url)
    return (parts.hostname or '').endswith('-rakuten-tv-uk.fast.rakuten.tv') and re.search(
        r'/v1/manifest/[^/]+/production-(?:LiveChannel-\d+|hls-aes128-rtv-\d+-playout)/', parts.path) is not None


def schema(conn):
    conn.execute('''CREATE TABLE IF NOT EXISTS route_liveness (
        digest TEXT PRIMARY KEY, checked_at INTEGER NOT NULL, outcome TEXT NOT NULL,
        failures INTEGER NOT NULL DEFAULT 0, first_failure INTEGER)''')


@functools.cache
def _opener():
    # One per process: each holds a full certificate store, several hundred KB.
    from process_channel_inventory import _HTTPHandler, _HTTPSHandler, _Redirect
    return urllib.request.build_opener(urllib.request.ProxyHandler({}), _Redirect(),
                                       _HTTPHandler(), _HTTPSHandler())


def has_signal(url):
    """Media arrives: the catalogue's own clip check, or the approval check."""
    from add_route_leads import plays
    from process_channel_inventory import probe
    return probe(url) or plays(url)


def _walk(url, opener):
    """Request what a player would, down to the key and clip; raise the first refusal or failure."""
    from process_channel_inventory import _public_target
    for _ in range(4):
        _public_target(url)
        request = urllib.request.Request(url, headers={'User-Agent': 'BobTV-Catalog/1.0', 'Range': 'bytes=0-65535'})
        with opener.open(request, timeout=6) as response:
            body, base = response.read(65536), getattr(response, 'url', None) or url
        if not body.lstrip().startswith(b'#EXTM3U'):
            return
        text = body.decode('utf-8-sig', 'replace')
        targets = [line.strip() for line in text.splitlines() if line.strip() and not line.startswith('#')]
        keys = [urljoin(base, uri) for uri in re.findall(r'#EXT-X-KEY:[^\n]*URI="([^"]+)"', text)]
        if keys and keys[-1].startswith(('http://', 'https://')):
            _public_target(keys[-1])
            with opener.open(urllib.request.Request(keys[-1], headers={'User-Agent': 'BobTV-Catalog/1.0'}), timeout=6) as response:
                response.read(64)
        if not targets:
            return
        url = urljoin(base, targets[-1] if '#EXTINF' in text else targets[0])


def _outcome(error):
    if isinstance(error, urllib.error.HTTPError):
        error.close()
        return ('gone' if error.code in (404, 410) else 'denied' if error.code in (401, 403, 451)
                else 'unreachable' if error.code >= 500 else 'inconclusive')
    if isinstance(error, (socket.gaierror, urllib.error.URLError)):
        cause = getattr(error, 'reason', error)
        missing = {socket.EAI_NONAME, getattr(socket, 'EAI_NODATA', socket.EAI_NONAME)}
        if isinstance(cause, socket.gaierror):
            return 'no_host' if cause.errno in missing else 'inconclusive'
        return 'unreachable' if isinstance(cause, OSError) else 'inconclusive'
    return 'unreachable' if isinstance(error, (OSError, http.client.HTTPException)) else 'inconclusive'


def inspect(url, opener=None, signal=has_signal):
    """Return ok, gone, no_host, no_signal, unreachable, denied or inconclusive."""
    from process_channel_inventory import _public_target
    if renewed_by_client(url):
        return 'inconclusive'
    try:
        _public_target(url)
        request = urllib.request.Request(url, headers={
            'User-Agent': 'BobTV-Catalog/1.0', 'Range': 'bytes=0-65535'})
        opener = opener or _opener()
        with opener.open(request, timeout=6) as response:
            response.read(512)
    except Exception as error:
        return _outcome(error)
    try:
        if signal(url):
            return 'ok'
    except http.client.HTTPException:
        pass  # a reply cut short, judged below like any other failure
    # The address answers without media. A refusal or lost connection further down keeps its own
    # rule; a missing clip is only a silent route, because playlists outlive their clips.
    try:
        _walk(url, opener)
    except Exception as error:
        outcome = _outcome(error)
        return outcome if outcome in ('denied', 'unreachable', 'inconclusive') else 'no_signal'
    return 'no_signal'


def resolver_works():
    try:
        return all(socket.getaddrinfo(host, 443) for host in CONTROL_HOSTS)
    except OSError:
        return False


def record(conn, results, now):
    for digest, outcome in results:
        conn.execute('''INSERT INTO route_liveness VALUES(?,?,?,?,?)
            ON CONFLICT(digest) DO UPDATE SET checked_at=excluded.checked_at,outcome=excluded.outcome,
              failures=CASE WHEN excluded.outcome IN ('gone','no_host','no_signal','unreachable') THEN failures+1
                            WHEN excluded.outcome='ok' THEN 0 ELSE failures END,
              first_failure=CASE WHEN excluded.outcome='ok' THEN NULL
                                 ELSE coalesce(first_failure,excluded.first_failure) END''',
            (digest, now, outcome, int(outcome in CRITERIA), now if outcome in CRITERIA else None))
        if outcome == 'ok':
            # A full check: the catalogue need not repeat it and can spend its turns on new routes.
            conn.execute('UPDATE routes SET checked_at=?,success_at=?,failures=0 WHERE digest=?', (now, now, digest))


def interleave(rows):
    """Spread suspected routes among the others, so every batch can show that
    the network works. A batch of known failures alone proves nothing."""
    suspected = [row for row in rows if row['failures']]
    others = [row for row in rows if not row['failures']]
    if not suspected or not others:
        return rows
    ranked = [((i + .5) / len(group), n, row) for n, group in enumerate((suspected, others))
              for i, row in enumerate(group)]
    return [row for _, _, row in sorted(ranked, key=lambda item: item[:2])]


def run(data_dir=DATA, limit=1200, workers=16, checker=inspect, now=None, recheck=False):
    fixed_now = now
    with (data_dir / 'route-liveness.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return {'state': 'busy'}
        if checker is inspect and not resolver_works():
            return {'state': 'resolver_unavailable'}
        now = int(time.time()) if fixed_now is None else fixed_now
        with database(data_dir, timeout=LOCK_WAIT) as conn:
            schema(conn)
            # Suspected routes first, so a verdict or a recovery is prompt.
            rows = conn.execute('''SELECT r.digest,r.url,coalesce(l.failures,0) failures FROM routes r LEFT JOIN route_liveness l USING(digest)
                WHERE r.blocked=0 AND r.deleted=0 AND r.success_at IS NOT NULL
                  AND (?=0 OR l.failures>0)
                  AND (l.checked_at IS NULL OR l.checked_at<=?-CASE WHEN l.failures>0
                       AND l.checked_at-coalesce(l.first_failure,l.checked_at)<? THEN 1500 ELSE 21600 END)
                ORDER BY coalesce(l.failures,0)>0 DESC,l.checked_at IS NOT NULL,l.checked_at,r.digest LIMIT ?''',
                (int(recheck), now, CHANNEL_SPAN, limit)).fetchall()
            rows = interleave(rows)
        counts = collections.Counter()
        with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
            for start in range(0, len(rows), BATCH):
                batch = rows[start:start + BATCH]
                outcomes = list(pool.map(checker, [row['url'] for row in batch]))
                # Losing the network or the resolver midway must not look like dead routes.
                if checker is inspect and not resolver_works():
                    return {'state': 'resolver_unavailable', 'checked': counts.total(), **counts}
                healthy = [o for row, o in zip(batch, outcomes) if not row['failures']]
                if len(healthy) >= 50 and 'ok' not in healthy:
                    return {'state': 'no_successful_check', 'checked': counts.total(), **counts}
                now = int(time.time()) if fixed_now is None else fixed_now
                with database(data_dir, timeout=LOCK_WAIT) as conn:
                    record(conn, [(row['digest'], outcome) for row, outcome in zip(batch, outcomes)], now)
                counts.update(outcomes)
        return {'state': 'checked', 'checked': counts.total(), **dict(sorted(counts.items()))}


def unavailable(conn, now=None):
    """Map each repeatedly missing route to the seconds its failure has lasted."""
    now = int(time.time()) if now is None else now
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='route_liveness'").fetchone():
        return {}
    failed, silent = {}, set()
    for digest, outcome, failures, span in conn.execute('''SELECT l.digest,l.outcome,l.failures,l.checked_at-l.first_failure
        FROM route_liveness l JOIN routes r USING(digest)
        WHERE l.first_failure IS NOT NULL AND r.blocked=0 AND r.deleted=0
          AND coalesce(r.playable_at,0)<? AND coalesce(r.success_at,0)<=l.first_failure''', (now - RECENT_PLAYBACK,)):
        if outcome not in CRITERIA or failures < CRITERIA[outcome][0] or span < CRITERIA[outcome][1]:
            continue
        # withhold() keeps a station's last route until CHANNEL_SPAN; shift the longer wait onto it.
        failed[digest] = span - (LAST_UNREACHABLE - CHANNEL_SPAN) if outcome == 'unreachable' else span
        if outcome in ('no_signal', 'unreachable'):
            silent.add(digest)
    total = conn.execute('SELECT count(*) FROM route_liveness').fetchone()[0]
    if len(silent) > max(50, total * MAX_SILENT_SHARE):
        for digest in silent:
            del failed[digest]
    if failed:
        for digest in [d for d in failed if renewed_by_client(
                conn.execute('SELECT url FROM routes WHERE digest=?', (d,)).fetchone()[0])]:
            del failed[digest]
    for table in ('route_network_health', 'relay_route_network_health'):
        if failed and conn.execute('SELECT 1 FROM sqlite_master WHERE name=?', (table,)).fetchone():
            for row in conn.execute(f'SELECT digest FROM {table} WHERE day>=? AND (successes>0 OR playback_successes>0)',
                                    ((now - RECENT_PLAYBACK) // 86400,)):
                failed.pop(row[0], None)
    return failed


def withhold(channels, failed, *, keep=frozenset()):
    """Remove missing routes; a station keeps its routes until a full day passed."""
    prefixes = {'route-' + digest[:24]: span for digest, span in failed.items()}
    result, removed = {}, 0
    for identity, channel in channels.items():
        routes = [r for r in channel['routes'] if r['id'] not in prefixes]
        if not routes and (identity in keep or any(
                prefixes[r['id']] < CHANNEL_SPAN for r in channel['routes'])):
            routes = channel['routes']
        removed += len(channel['routes']) - len(routes)
        if routes:
            result[identity] = {**channel, 'routes': routes}
    return result, removed


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--limit', type=int, default=1200)
    parser.add_argument('--recheck', action='store_true', help='only routes already suspected')
    options = parser.parse_args()
    print(json.dumps(run(limit=max(1, min(options.limit, 15000)), recheck=options.recheck)))
