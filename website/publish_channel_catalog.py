"""Validate and atomically publish a reviewed BobTV channel catalog.

Usage: python publish_channel_catalog.py catalog.json
The input contains schemaVersion, version, categories, and channels as
described in docs/channel-catalog-sync.md. Empty catalogs are rejected so a
mistaken publication cannot erase a working client catalog.
"""

import gzip
import hashlib
import json
import os
import re
import sys
import tempfile
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path

from channel_catalog import DATA, DIRECTORY
from source_registry import validate_public_url
from catalog_inventory import validate_media_url

IDENTIFIER = re.compile(r"^[a-z0-9][a-z0-9-]{0,79}$")
MAX_CHANNELS = 10000
MAX_ROUTES = 100000
MAX_COMPRESSED = 32 * 1024 * 1024


from snapshot_retention import mark_activated, publication_lock


def validate(payload):
    if not isinstance(payload, dict) or set(payload) != {
        "schemaVersion", "version", "categories", "channels"
    } or payload["schemaVersion"] != 1:
        raise ValueError("Unsupported channel catalog schema")
    version = payload["version"]
    if not isinstance(version, str) or not 1 <= len(version) <= 80 or not re.fullmatch(r"[A-Za-z0-9._:-]+", version):
        raise ValueError("Invalid catalog version")
    categories = payload["categories"]
    channels = payload["channels"]
    if not isinstance(categories, list) or not isinstance(channels, list) or not 0 <= len(channels) <= MAX_CHANNELS:
        raise ValueError("Catalog needs reviewed channels")
    category_ids = set()
    for item in categories:
        if not isinstance(item, dict) or set(item) != {"id", "parentId", "name", "sortOrder"}:
            raise ValueError("Invalid category")
        category_id = item["id"]
        if not isinstance(category_id, str) or not IDENTIFIER.fullmatch(category_id) or category_id in category_ids:
            raise ValueError("Duplicate or invalid category ID")
        if not isinstance(item["name"], str) or not 1 <= len(item["name"]) <= 64 or type(item["sortOrder"]) is not int:
            raise ValueError("Invalid category metadata")
        category_ids.add(category_id)
    for item in categories:
        parent = item["parentId"]
        if parent is not None and (parent not in category_ids or parent == item["id"]):
            raise ValueError("Unknown category parent")
    parent_by_id = {item["id"]: item["parentId"] for item in categories}
    for category_id in category_ids:
        seen = set()
        current = category_id
        while current is not None:
            if current in seen:
                raise ValueError("Category cycle")
            seen.add(current)
            current = parent_by_id[current]
    channel_ids = set()
    route_ids = set()
    route_urls = set()
    for channel in channels:
        required = {"id", "name", "categoryId", "countryCode", "regionCode", "sortOrder", "epgId", "logoUrl", "routes"}
        if not isinstance(channel, dict) or set(channel) - {'mergeId', 'categoryIds'} != required:
            raise ValueError("Invalid channel")
        if 'mergeId' in channel and (not isinstance(channel['mergeId'],str) or not re.fullmatch(r'[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}',channel['mergeId'])):
            raise ValueError('Invalid merged channel ID')
        channel_id = channel["id"]
        if not isinstance(channel_id, str) or not IDENTIFIER.fullmatch(channel_id) or channel_id in channel_ids:
            raise ValueError("Duplicate or invalid channel ID")
        if channel["categoryId"] not in category_ids or not isinstance(channel["name"], str) or not 1 <= len(channel["name"]) <= 128:
            raise ValueError("Invalid channel classification")
        if 'categoryIds' in channel:
            from catalog_channel_identity import _scope
            aliases = channel['categoryIds']
            lookup = {item['id']: item for item in categories}
            scope = _scope(channel, lookup)
            if (not isinstance(aliases, list) or not 1 <= len(aliases) <= 16
                    or any(not isinstance(value, str) for value in aliases)
                    or len(set(aliases)) != len(aliases)
                    or channel['categoryId'] not in aliases or scope is None
                    or any(value not in category_ids or
                           _scope({**channel, 'categoryId': value}, lookup) != scope
                           for value in aliases)):
                raise ValueError('Invalid alternate channel classifications')
        if type(channel["sortOrder"]) is not int or not isinstance(channel["routes"], list) or not channel["routes"]:
            raise ValueError("Invalid channel routes")
        for field in ("countryCode", "regionCode", "epgId", "logoUrl"):
            if channel[field] is not None and not isinstance(channel[field], str):
                raise ValueError("Invalid optional channel metadata")
        if channel["logoUrl"] is not None:
            validate_public_url(channel["logoUrl"])
        channel_ids.add(channel_id)
        for route in channel["routes"]:
            if not isinstance(route, dict) or set(route) - {'revision', 'origins', 'transferred'} != {"id", "url", "source", "lastPlayableAt", "healthScore"}:
                raise ValueError("Invalid route")
            if 'transferred' in route and type(route['transferred']) is not bool:
                raise ValueError('Invalid route ownership')
            if 'origins' in route:
                validate_route_origins(route['origins'])
            if 'revision' in route and (type(route['revision']) is not int or route['revision'] < 0):
                raise ValueError('Invalid route revision')
            route_id = route["id"]
            if not isinstance(route_id, str) or not IDENTIFIER.fullmatch(route_id) or route_id in route_ids:
                raise ValueError("Duplicate or invalid route ID")
            canonical = validate_media_url(route["url"])
            if canonical in route_urls:
                raise ValueError('Duplicate route endpoint')
            route_urls.add(canonical)
            if not isinstance(route["source"], str) or not 1 <= len(route["source"]) <= 128:
                raise ValueError("Invalid route provenance")
            if route["lastPlayableAt"] is not None and not isinstance(route["lastPlayableAt"], str):
                raise ValueError("Invalid route verification time")
            if type(route["healthScore"]) not in (int, float) or not 0 <= route["healthScore"] <= 1:
                raise ValueError("Invalid route health score")
            route_ids.add(route_id)
            if len(route_ids) > MAX_ROUTES:
                raise ValueError("Too many routes")
    return len(channel_ids), len(route_ids)


@lru_cache(maxsize=1)
def origin_policy():
    try:
        from public_source_catalog import SOURCES, validate_access
    except ModuleNotFoundError as error:
        if error.name != 'public_source_catalog':
            raise
        registry = Path(__file__).parents[1] / 'production/catalog/public_sources.json'
        SOURCES = {source['id']: source for source in json.loads(registry.read_text())['sources']}

        def validate_access(access):
            if (not isinstance(access, dict)
                    or set(access) != {'geoStatus', 'allowedCountries', 'network', 'availability', 'evidenceUrl'}
                    or access['geoStatus'] not in ('unknown', 'restricted') or access['allowedCountries'] is not None
                    or access['network'] not in ('public', 'ipv6', 'operator-multicast')
                    or access['availability'] not in ('unknown', 'not-24-7')
                    or access['evidenceUrl'] not in {item['repositoryUrl'] for item in SOURCES.values()}):
                raise ValueError('Invalid route access metadata')

    return SOURCES, validate_access


def validate_route_origins(origins):
    sources, validate_access = origin_policy()
    if not isinstance(origins, list) or not 1 <= len(origins) <= len(sources):
        raise ValueError('Invalid route origins')
    seen = set()
    for origin in origins:
        if (not isinstance(origin, dict) or set(origin) != {'sourceId', 'access'}
                or not isinstance(origin['sourceId'], str) or origin['sourceId'] not in sources
                or origin['sourceId'] in seen):
            raise ValueError('Invalid route origin')
        validate_access(origin['access'])
        if origin['access']['network'] == 'operator-multicast':
            raise ValueError('Multicast is discovery-only')
        seen.add(origin['sourceId'])


def reconcile_category_aliases(payload):
    """Retain compatible aliases after a reviewed market changes the primary category."""
    from catalog_channel_identity import _scope

    categories = {item['id']: item for item in payload['categories']}
    for channel in payload['channels']:
        if 'categoryIds' not in channel:
            continue
        primary = channel['categoryId']
        scope = _scope(channel, categories)
        if scope is None:
            channel.pop('categoryIds')
        else:
            aliases = [value for value in channel['categoryIds']
                       if _scope({**channel, 'categoryId': value}, categories) == scope]
            channel['categoryIds'] = list(dict.fromkeys([primary, *aliases]))[:16]


def _atomic_write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=".catalog-", dir=path.parent)
    try:
        # Catalog files are public data. Operator writes must remain readable
        # by the serving process after atomic replacement under another UID.
        os.fchmod(descriptor, 0o644)
        if hasattr(os, 'geteuid') and os.geteuid() == 0:
            owner = path.parent.stat()
            os.fchown(descriptor, owner.st_uid, owner.st_gid)
        with os.fdopen(descriptor, "wb") as output:
            output.write(data)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def publish(payload, data_dir=DATA, *, market_review_conn=None):
    channel_count, route_count = validate(payload)
    from country_names import normalize_catalog_countries
    payload = normalize_catalog_countries(payload)
    from catalog_taxonomy import normalize_catalog_taxonomy
    payload = normalize_catalog_taxonomy(payload)
    validate(payload)
    # Reviewed geographic corrections apply to every publication path, including
    # the classified-catalog refresher, without rebuilding IDs or categories.
    from catalog_metadata_reviews import apply_reviews
    apply_reviews(payload['channels'])
    try:
        from market_review_hold import preserve_public_geography
    except ModuleNotFoundError as error:
        if error.name != 'market_review_hold':
            raise
        from production.catalog.market_review_hold import preserve_public_geography
    payload = preserve_public_geography(payload, data_dir, active_conn=market_review_conn)
    reconcile_category_aliases(payload)
    payload = normalize_catalog_taxonomy(payload)
    channel_count, route_count = validate(payload)
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode("utf-8")
    compressed = gzip.compress(raw, mtime=0)
    if len(compressed) > MAX_COMPRESSED:
        raise ValueError("Compressed snapshot exceeds 32 MiB")
    digest = hashlib.sha256(compressed).hexdigest()
    directory = Path(data_dir) / DIRECTORY
    snapshot = directory / "snapshots" / f"{digest}.json.gz"
    with publication_lock(directory):
        mark_activated(directory, digest)
        if not snapshot.exists():
            _atomic_write(snapshot, compressed)
        manifest = {
            "schemaVersion": 1,
            "version": payload["version"],
            "generatedAt": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            "channelCount": channel_count,
            "routeCount": route_count,
            "snapshotUrl": f"/api/v1/channel-catalog/snapshots/{digest}.json.gz",
            "compressedBytes": len(compressed),
            "sha256": digest,
        }
        _atomic_write(directory / "manifest.json", json.dumps(manifest, separators=(",", ":")).encode("utf-8"))
        try:
            from audit_broadcast_markets import write_review_queue
            write_review_queue(payload, data_dir, manifest, active_conn=market_review_conn)
        except Exception:
            import logging
            logging.getLogger(__name__).warning('broadcast_market_review_queue_failed')
        return manifest


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("Usage: python publish_channel_catalog.py catalog.json")
    result = publish(json.loads(Path(sys.argv[1]).read_text(encoding="utf-8")))
    print(json.dumps(result, ensure_ascii=False))
