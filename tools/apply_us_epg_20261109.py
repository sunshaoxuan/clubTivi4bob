"""Versioned, idempotent operator migration for reviewed US feed guides.

Uses existing permission/identity/cache/ingestion gates. Does not publish,
reset retry deadlines, replace locked mappings, or change catalog metadata.
The operator must first back up the EPG database and source registry.
"""
import argparse
from contextlib import ExitStack
import fcntl
import hashlib
import json
from pathlib import Path
import sys
import time


def apply(directory, source, review, *, fetcher=None):
    import epg_discovery as discovery
    import epg_ingest as ingest
    import epg_store as store
    directory = Path(directory)
    if (review['migrationId'] != '20261109-us-epg-v1'
            or source['id'] != review['sourceId'] or source['id'] != 'epgtalk-us-lite-v1'
            or source['url'] != 'https://epgtalk.com/US_lite.xml.gz'):
        raise ValueError('migration_input_mismatch')
    captured = {}
    def capture(item):
        payload, metadata = fetcher(item) if fetcher else ingest.fetch_source(item, int(time.time()))
        captured['payload'] = payload
        return payload, metadata
    with ExitStack() as locks:
        for name in ('worker.lock', 'discovery.lock', 'publisher-worker.lock', 'public/publish.lock'):
            lock = locks.enter_context((directory / name).open('a'))
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        conn = ingest.database(directory)
        try:
            discovery.migrate(conn)
            store.migrate(conn)
            manifest, channels = discovery.load_catalog(directory.parent)
            catalog = {c['id']: c for c in channels}
            for item in review['mappings']:
                channel = catalog[item['channelId']]
                if channel.get('countryCode') != 'US' or channel.get('regionCode') is not None or channel.get('epgId') != item['epgId']:
                    raise ValueError('reviewed_catalog_identity_changed')
                suffixes = {'East': {'East', 'EastHD'}, 'nationalHD': {'HD'}, 'Pacific': {'West'}, 'West': {'West'}}
                if item['epgId'].rsplit('@', 1)[-1] not in suffixes.get(item['feedVariant'], set()):
                    raise ValueError('reviewed_feed_variant_mismatch')
            discovery.sync_catalog(conn, manifest, channels, int(time.time()))
            result = ingest.probe_batch(directory, [source], fetcher=capture)
            health = next(x for x in result['sources'] if x['id'] == source['id'])
            if health['state'] != 'healthy':
                raise ValueError('source_not_healthy:' + str(health['last_error']))
            payload = captured.get('payload')
            if payload is None:
                cached = conn.execute('SELECT * FROM epg_source_payloads WHERE source_id=?', (source['id'],)).fetchone()
                if not cached or cached['fetched_at'] != health['last_success']:
                    raise ValueError('no_current_payload_wait_for_ordinary_refresh')
                from epg_schedule_worker import read_payload
                payload = read_payload(conn, directory, {'source_id': source['id'], 'cached': dict(cached)}, int(time.time()))
            if hashlib.sha256(payload).hexdigest() != health['content_sha256']:
                raise ValueError('payload_digest_changed')
            parsed = ingest.parse_source(source, payload, int(time.time()))
            for item in review['mappings']:
                if item['sourceName'] not in parsed['channels'].get(item['originalId'], []):
                    raise ValueError('reviewed_source_identity_changed')
                programmes = [p for p in parsed['programmes'] if p['originalChannelId'] == item['originalId']]
                if any(p.get('endBasis') != 'explicit_stop' for p in programmes):
                    raise ValueError('explicit_programme_stop_required')
                now = int(time.time())
                if not any(p['startUtc'] <= now < p['endUtc'] for p in programmes) or not any(p['startUtc'] > now for p in programmes):
                    raise ValueError('reviewed_channel_current_future_missing')
            grant = conn.execute('SELECT * FROM epg_data_grants WHERE source_id=?', (source['id'],)).fetchone()
            if grant:
                if grant['revoked'] or grant['source_url'] != source['url'] or grant['evidence_url'] != review['evidenceUrl'] or grant['data_license'] != review['dataLicense']:
                    raise ValueError('existing_grant_changed')
            else:
                store.approve_data_use(conn, source['id'], source_url=source['url'], evidence_url=review['evidenceUrl'], data_license=review['dataLicense'], programme_data_permission=True)
            for item in review['mappings']:
                evidence = {'evidenceUrl': item['evidenceUrl'], 'countryCode': 'US', 'regionCode': None,
                    'sourceCountryCode': 'US', 'sourceRegionCode': None, 'sameChannelAndDelayVersion': True,
                    'catalogEpgId': item['epgId'], 'sourceName': item['sourceName'], 'feedVariant': item['feedVariant'],
                    'reviewId': review['migrationId']}
                if 'corroboration' in item:
                    evidence['corroboration'] = item['corroboration']
                old = conn.execute('SELECT * FROM epg_mapping_approvals WHERE channel_id=?', (item['channelId'],)).fetchone()
                if old:
                    if (old['revoked'] or not old['locked'] or old['confidence'] != 1.0
                            or (old['source_id'], old['original_id']) != (source['id'], item['originalId'])
                            or json.loads(old['evidence']) != evidence):
                        raise ValueError('existing_mapping_changed')
                    store._approved(conn, item['channelId'])
                    continue
                store.approve_mapping(conn, item['channelId'], source['id'], item['originalId'], evidence=evidence)
            if not store.cache_validated_payload(conn, directory, source['id'], payload, health['last_success']):
                raise ValueError('validated_cache_not_saved')
            ids = [x['channelId'] for x in review['mappings']]
            updates = []
            for start in range(0, len(ids), 5):
                updates.extend(store.ingest_batch(conn, source['id'], payload, ids[start:start+5], fetched_at=health['last_success']))
            if any(x['retainedLastGood'] for x in updates):
                raise ValueError('incomplete_ingestion')
            return {'migrationId': review['migrationId'], 'catalogVersion': manifest['version'],
                'sourceId': source['id'], 'fetchedAtUtc': health['last_success'], 'payloadSha256': health['content_sha256'],
                'quality': parsed['quality'], 'updates': updates, 'publicationRequested': False}
        finally:
            conn.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--site-dir', type=Path, required=True)
    parser.add_argument('--data-dir', type=Path, required=True)
    parser.add_argument('--review', type=Path, required=True)
    args = parser.parse_args()
    sys.path.insert(0, str(args.site_dir))
    from epg_ingest import registry
    review = json.loads(args.review.read_text())
    source = next(s for s in registry(args.site_dir / 'epg_sources.json') if s['id'] == review['sourceId'])
    print(json.dumps(apply(args.data_dir, source, review), ensure_ascii=False))
