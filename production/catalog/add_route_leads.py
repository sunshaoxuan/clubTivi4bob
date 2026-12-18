"""Add reviewed replacement addresses to channels whose routes stopped playing.

Usage: python add_route_leads.py leads.json [--apply]
The file lists {"channelId", "url", "source"}. An address is added only when its
host belongs to the broadcaster or to a free ad-supported distribution platform,
it carries no personal account token, and a playlist, its media playlist and one
clip all answer. Existing routes are left alone; the liveness check withdraws the
dead ones. Nothing is deleted. Publication runs separately.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import re
import time
from urllib.parse import urljoin, urlsplit
import urllib.request

from catalog_inventory import DATA, database
from market_review_admin import catalog_lock
from process_channel_inventory import _public_target
from route_liveness import _opener

# Broadcasters' own delivery and free ad-supported platforms. Anything else,
# including bare addresses, resellers and relays of subscription channels, is refused.
PUBLIC_ORIGINS = (
    'amagi.tv', 'wurl.tv', 'wurl.com', 'transmit.live', 'frequency.stream', 'pluto.tv',
    'mediatailor.us-east-1.amazonaws.com', 'cloudfront.net', 'its-newid.net', 'sofast.tv',
    'amdvids.com', 'akamaized.net', 'jmp2.uk', 'i.mjh.nz', 'bozztv.com', 'jmvstream.com',
    'bloomberg.com', 'nhkworld.jp', 'ntv.ru', 'cztv.com', 'cztvcloud.com', 'kankanlive.com',
    'rbc.cn', 'ct-n.com', '30a-tv.com', 'coninfo.net', 'tbnbaltia.eu', 'kanshitv.co.uk',
    'vgtrk.cdnvideo.ru', 's18209.cdn.ngenix.net',
)
_TOKEN = re.compile(r'/[A-Za-z0-9_-]{24,}[,/]|[?&](?:token|username|password|user|pass)=', re.I)


def origin_allowed(url):
    parts = urlsplit(url)
    host = (parts.hostname or '').lower()
    if parts.scheme not in ('http', 'https') or re.fullmatch(r'[\d.]+', host):
        return False
    if not any(host == item or host.endswith('.' + item) for item in PUBLIC_ORIGINS):
        return False
    # Platform session ids are long too; only personal credentials on generic hosts are refused here.
    return not (_TOKEN.search(parts.path + ('?' + parts.query if parts.query else ''))
                and not host.endswith(('amagi.tv', 'wurl.com', 'amazonaws.com', 'cloudfront.net', 'sofast.tv', 'amdvids.com', 'pluto.tv')))


def needs_approval(url):
    """A bare IP address, or an opaque account-like token outside the known platforms."""
    parts = urlsplit(url)
    host = (parts.hostname or '').lower()
    if re.fullmatch(r'[\d.]+', host) or ':' in host:
        return True
    if origin_allowed(url):
        return False
    return any(re.search(r'\d', m[0]) for m in _TOKEN.finditer(parts.path + ('?' + parts.query if parts.query else '')))


def _get(opener, url):
    _public_target(url)
    request = urllib.request.Request(url, headers={'User-Agent': 'BobTV-Catalog/1.0'})
    with opener.open(request, timeout=12) as response:
        return response.geturl(), response.read(262144)


def plays(url, opener=None):
    """A playlist, its first media playlist and the last clip all answer."""
    opener = opener or _opener()
    try:
        final, body = _get(opener, url)
        if not body.lstrip().startswith(b'#EXTM3U'):
            # Plain audio (ID3 or an MPEG frame) or a transport stream (sync byte 0x47).
            return body[:3] == b'ID3' or body[:2] in (b'\xff\xfb', b'\xff\xf3', b'\xff\xf1') or body[:1] == b'G'
        for _ in range(3):
            lines = [line.strip() for line in body.decode('utf-8', 'replace').splitlines()]
            uris = [line for line in lines if line and not line.startswith('#')]
            if not uris:
                return False
            if not any(line.startswith('#EXT-X-STREAM-INF') for line in lines):
                _, clip = _get(opener, urljoin(final, uris[-1]))
                return len(clip) > 0
            final, body = _get(opener, urljoin(final, uris[0]))
        return False
    except (OSError, ValueError):
        return False


def add(conn, item, now, *, reason='reviewed-lead-addition', check_origin=True):
    """check_origin=False only for an address an administrator approved by hand."""
    url = item['url']
    if check_origin and not origin_allowed(url):
        return 'refused_origin'
    digest = hashlib.sha256(url.encode()).hexdigest()
    if conn.execute('SELECT 1 FROM routes WHERE digest=?', (digest,)).fetchone():
        return 'already_known'
    if not item['channelId']:
        # A new channel: the next publication identifies, classifies and names it like any new route.
        conn.execute('INSERT INTO routes(digest,name,url,group_name,source,epg_id,received,checked_at,success_at) VALUES(?,?,?,?,?,?,?,?,?)',
                     (digest, item['name'], url, item['group'], item['source'], item.get('epgId'), now, now, now))
        conn.execute('INSERT OR IGNORE INTO route_origins VALUES(?,?)', (digest, item['source']))
        return 'added'
    template = conn.execute(
        "SELECT r.*,m.signature FROM catalog_channel_routes m JOIN routes r USING(digest) "
        "WHERE m.channel_id=? AND m.state='assigned' AND r.deleted=0 ORDER BY r.blocked, r.received LIMIT 1",
        (item['channelId'],)).fetchone()
    if template is None:
        return 'channel_missing'
    values = {key: template[key] for key in template.keys() if key != 'signature'}
    values.update(digest=digest, url=url, source=item['source'], received=now, checked_at=now, success_at=now,
                  playable_at=None, blocked=0, deleted=0, failures=0, revision=0, success_votes=0,
                  failure_votes=0, merge_id=None, transferred=0)
    conn.execute(f"INSERT INTO routes({','.join(values)}) VALUES({','.join('?' * len(values))})", list(values.values()))
    conn.execute('INSERT INTO catalog_channel_routes VALUES(?,?,?,?,?)',
                 (digest, item['channelId'], 'assigned', reason, template['signature']))
    return 'added'


def run(items, data_dir=DATA, *, apply=False, verifier=plays, now=None):
    now = int(time.time()) if now is None else now
    results = []
    candidates = sorted({item['url'] for item in items if origin_allowed(item['url'])})
    with ThreadPoolExecutor(8) as pool:
        playing = {url for url, ok in zip(candidates, pool.map(verifier, candidates)) if ok}
    with catalog_lock(data_dir):
        with database(data_dir, timeout=300) as conn:
            conn.execute('BEGIN IMMEDIATE')
            for item in items:
                if not origin_allowed(item['url']):
                    outcome = 'refused_origin'
                elif item['url'] not in playing:
                    outcome = 'not_playing'
                else:
                    outcome = add(conn, item, now)
                results.append({**item, 'outcome': outcome})
            if apply:
                conn.commit()
            else:
                conn.rollback()
    return {'applied': apply, 'results': results}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('leads', type=Path)
    parser.add_argument('--apply', action='store_true')
    options = parser.parse_args()
    print(json.dumps(run(json.loads(options.leads.read_text()), apply=options.apply), ensure_ascii=False))
