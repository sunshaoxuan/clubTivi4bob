"""Withhold routes that are gone everywhere, without deleting their records.

A probe from one country cannot judge a timeout, a refusal or a 403, because
those may be regional. Only a missing document (404/410) or a host name that no
longer exists counts here, and only when repeated. Any successful check, or a
viewer who played the route, restores it at the next publication.
"""
import argparse
import collections
import concurrent.futures
import fcntl
import functools
import json
import re
import socket
import time
import urllib.error
import urllib.request
from urllib.parse import urlsplit

from catalog_inventory import DATA, database

MIN_FAILURES = 3
ROUTE_SPAN = 3600
# Removing a station's last route hides the station, so it needs a full day.
CHANNEL_SPAN = 24 * 3600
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


def inspect(url, opener=None):
    """Return ok, gone, no_host or inconclusive for the published address."""
    from process_channel_inventory import _public_target
    if renewed_by_client(url):
        return 'inconclusive'
    try:
        _public_target(url)
        request = urllib.request.Request(url, headers={
            'User-Agent': 'BobTV-Catalog/1.0', 'Range': 'bytes=0-65535'})
        with (opener or _opener()).open(request, timeout=6) as response:
            return 'ok' if response.read(512) else 'inconclusive'
    except urllib.error.HTTPError as error:
        error.close()
        return 'gone' if error.code in (404, 410) else 'inconclusive'
    except (socket.gaierror, urllib.error.URLError) as error:
        cause = getattr(error, 'reason', error)
        missing = {socket.EAI_NONAME, getattr(socket, 'EAI_NODATA', socket.EAI_NONAME)}
        return 'no_host' if isinstance(cause, socket.gaierror) and cause.errno in missing else 'inconclusive'
    except Exception:
        return 'inconclusive'


def resolver_works():
    try:
        return all(socket.getaddrinfo(host, 443) for host in CONTROL_HOSTS)
    except OSError:
        return False


def record(conn, results, now):
    for digest, outcome in results:
        conn.execute('''INSERT INTO route_liveness VALUES(?,?,?,?,?)
            ON CONFLICT(digest) DO UPDATE SET checked_at=excluded.checked_at,outcome=excluded.outcome,
              failures=CASE WHEN excluded.outcome IN ('gone','no_host') THEN failures+1
                            WHEN excluded.outcome='ok' THEN 0 ELSE failures END,
              first_failure=CASE WHEN excluded.outcome='ok' THEN NULL
                                 ELSE coalesce(first_failure,excluded.first_failure) END''',
            (digest, now, outcome, int(outcome in ('gone', 'no_host')),
             now if outcome in ('gone', 'no_host') else None))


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
    failed = {row[0]: row[1] for row in conn.execute('''SELECT l.digest,l.checked_at-l.first_failure
        FROM route_liveness l JOIN routes r USING(digest)
        WHERE l.outcome IN ('gone','no_host') AND l.failures>=? AND l.first_failure IS NOT NULL AND l.checked_at-l.first_failure>=?
          AND coalesce(r.playable_at,0)<? AND coalesce(r.success_at,0)<=l.first_failure''',
        (MIN_FAILURES, ROUTE_SPAN, now - RECENT_PLAYBACK))}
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
