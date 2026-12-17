"""Replace reviewed route addresses that the provider has moved.

Usage: python replace_route_addresses.py replacements.json [--apply]
The file lists {"channelId", "old", "new", "source"}. The new address must
answer with a playlist and name the same provider service as the old one. The
old record is blocked, never deleted, and the channel and its guide mapping stay. A
market review hold extends to the new record by its own database trigger. Publication runs separately.
"""
import argparse
import hashlib
import json
from pathlib import Path
import re
import time
from urllib.parse import urlsplit
import urllib.request

from catalog_inventory import DATA, database
from market_review_admin import catalog_lock
from process_channel_inventory import _public_target
from route_liveness import _opener

_SERVICE = re.compile(r'/v1/(?:master|manifest)/([a-f0-9]{40})/production-(?:LiveChannel-(\d+)|hls-aes128-rtv-(\d+)-playout)/')


def service(url):
    """Provider host, account and numbered service of a Rakuten delivery address."""
    parts = urlsplit(url)
    match = _SERVICE.search(parts.path)
    if parts.scheme != 'https' or not (parts.hostname or '').endswith('.fast.rakuten.tv') or not match:
        raise ValueError('unreviewed_route_address')
    return parts.hostname, match[1], match[2] or match[3]


def answers(url):
    """The address serves a playlist. Clips are reviewed by hand beforehand:
    their signed addresses are outside what the catalogue probe may follow."""
    try:
        _public_target(url)
        with _opener().open(urllib.request.Request(url, headers={'User-Agent': 'BobTV-Catalog/1.0'}), timeout=10) as response:
            return response.read(65536).lstrip().startswith(b'#EXTM3U')
    except (OSError, ValueError):
        return False


def replace(conn, item, now):
    old, new = item['old'], item['new']
    if old == new or service(old) != service(new):
        raise ValueError('different_provider_service')
    row = conn.execute('SELECT * FROM routes WHERE url=?', (old,)).fetchone()
    if row is None:
        raise ValueError('old_route_missing')
    owner = conn.execute('SELECT * FROM catalog_channel_routes WHERE digest=?', (row['digest'],)).fetchone()
    if owner is None or owner['channel_id'] != item['channelId'] or owner['state'] != 'assigned':
        raise ValueError('old_route_owner_changed')
    digest = hashlib.sha256(new.encode()).hexdigest()
    existing = conn.execute('SELECT blocked,deleted FROM routes WHERE digest=?', (digest,)).fetchone()
    if existing:
        mine = conn.execute('SELECT channel_id FROM catalog_channel_routes WHERE digest=?', (digest,)).fetchone()
        if row['blocked'] and not existing['blocked'] and not existing['deleted'] and mine and mine[0] == item['channelId']:
            return 'already_replaced'
        raise ValueError('new_route_already_known')
    if row['blocked'] or row['deleted']:
        raise ValueError('old_route_not_active')
    # Votes described the old address; the new one starts from this check.
    values = {**dict(row), 'digest': digest, 'url': new, 'source': item['source'], 'received': now, 'checked_at': now,
              'success_at': now, 'playable_at': None, 'failures': 0, 'revision': 0, 'success_votes': 0, 'failure_votes': 0}
    conn.execute(f"INSERT INTO routes({','.join(values)}) VALUES({','.join('?' * len(values))})", list(values.values()))
    conn.execute('INSERT INTO catalog_channel_routes VALUES(?,?,?,?,?)',
                 (digest, owner['channel_id'], owner['state'], 'reviewed-address-replacement', owner['signature']))
    conn.execute('UPDATE routes SET blocked=1,revision=revision+1 WHERE digest=?', (row['digest'],))
    return 'replaced'


def run(items, data_dir=DATA, *, apply=False, verifier=answers, now=None):
    now = int(time.time()) if now is None else now
    dead = [item['new'] for item in items if not verifier(item['new'])]
    if dead:
        raise ValueError('new_address_not_answering: ' + ', '.join(dead))
    with catalog_lock(data_dir):
        with database(data_dir, timeout=300) as conn:
            conn.execute('BEGIN IMMEDIATE')
            results = {item['channelId']: replace(conn, item, now) for item in items}
            if not apply:
                conn.rollback()
    return {'applied': apply, 'results': results}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('replacements', type=Path)
    parser.add_argument('--apply', action='store_true')
    options = parser.parse_args()
    print(json.dumps(run(json.loads(options.replacements.read_text()), apply=options.apply)))
