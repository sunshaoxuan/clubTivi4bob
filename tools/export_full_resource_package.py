"""Export an existing published catalog for the v1 user-source importer.

No discovery, route probing, EPG publication or client configuration changes.
The input must be the operator's already published catalog snapshot.
"""
import argparse
import gzip
import hashlib
import json
from pathlib import Path


def encoded(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':')).encode()


def export(catalog, update_url):
    categories = {c['id']: c for c in catalog['categories']}

    def ancestors(key):
        result, seen = [], set()
        while key:
            if key in seen:
                raise ValueError('category cycle')
            seen.add(key)
            node = categories[key]
            result.append(node)
            key = node.get('parentId')
        return list(reversed(result))

    # Retain the complete hierarchy when it fits. Otherwise reduce only the
    # exported category depth; never discard channels to meet the v1 limit.
    paths = {c['categoryId']: ancestors(c['categoryId']) for c in catalog['channels']}
    depth = max((len(p) for p in paths.values()), default=1)
    while len({p[min(depth, len(p)) - 1]['id'] for p in paths.values()}) > 1000:
        depth -= 1
        if depth < 1:
            raise ValueError('category count exceeds v1')
    groups = {}
    channels = []
    omitted = []
    for row in catalog['channels']:
        path = paths[row['categoryId']][:depth]
        group = path[-1]['id']
        groups[group] = ' / '.join(n['name'] for n in path)
        routes = row['routes']
        if len(routes) > 32:
            omitted.append({'channelId': row['id'], 'omittedRoutes': len(routes) - 32})
        channel = dict(id=row['id'], name=row['name'], categoryId=group,
                       routes=[dict(id=r['id'], url=r['url']) for r in routes[:32]])
        if row.get('logoUrl'):
            channel['logo'] = row['logoUrl']
        channels.append(channel)
    if not groups or len(channels) > 10000 or sum(len(c['routes']) for c in channels) > 30000:
        raise ValueError('catalog exceeds v1')
    package = dict(format='bobtv-resource', schemaVersion=1,
                   id='bobtv-full-catalog-v1', name='BobTV 全频道',
                   categories=[dict(id=k, name=groups[k]) for k in sorted(groups)],
                   channels=channels, updateUrl=update_url)
    package['revision'] = hashlib.sha256(encoded(package)).hexdigest()
    if len(encoded(package)) > 8 * 1024 * 1024:
        raise ValueError('package exceeds v1 size')
    return package, dict(sourceVersion=catalog.get('version'),
                         channels=len(channels), categories=len(groups),
                         categoryDepth=depth, routes=sum(len(c['routes']) for c in channels),
                         omittedBackupRoutes=omitted)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('input', type=Path)
    parser.add_argument('output', type=Path)
    parser.add_argument('--update-url', required=True)
    args = parser.parse_args()
    raw = args.input.read_bytes()
    catalog = json.loads(gzip.decompress(raw) if raw.startswith(b'\x1f\x8b') else raw)
    package, report = export(catalog, args.update_url)
    output = encoded(package) + b'\n'
    args.output.write_bytes(output)
    report.update(inputSha256=hashlib.sha256(raw).hexdigest(),
                  sha256=hashlib.sha256(output).hexdigest(), bytes=len(output))
    print(json.dumps(report, ensure_ascii=False))


if __name__ == '__main__':
    main()
