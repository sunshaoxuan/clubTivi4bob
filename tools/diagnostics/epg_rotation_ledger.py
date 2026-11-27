"""Offline rotation accounting from frozen IDs and explicit batch observations."""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import sqlite3

GROUPS = ('mainland_official', 'mainland_other', 'non_mainland', 'country_unknown')


def encoded(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False)


def digest(value):
    return hashlib.sha256(encoded(value).encode()).hexdigest()


def validate_inventory(inventory):
    if not inventory.get('rotationId') or not inventory.get('catalogVersion'):
        raise ValueError('Rotation ID and catalogue version are required')
    channels = inventory['eligibleChannels']
    if not channels or len({c['channelId'] for c in channels}) != len(channels):
        raise ValueError('Frozen eligible channel IDs must be unique and nonempty')
    for channel in channels:
        if (not channel['channelId'] or not channel['identityHash']
                or channel['group'] not in GROUPS):
            raise ValueError('Invalid frozen identity or group')


def validate_batch(batch, inventory, previous_end):
    if (batch['rotationId'] != inventory['rotationId']
            or batch['catalogVersion'] != inventory['catalogVersion']):
        raise ValueError('Rotation or catalogue drift requires a separate inventory')
    if not inventory['startedAtUtc'] <= batch['checkedAtUtc'] <= batch['finishedAtUtc']:
        raise ValueError('Invalid batch times')
    if previous_end is not None and batch['checkedAtUtc'] < previous_end:
        raise ValueError('New batches must follow the persisted batch sequence')
    eligible = {c['channelId']: c for c in inventory['eligibleChannels']}
    observations = batch['rotationObservations']
    if len({o['channelId'] for o in observations}) != len(observations):
        raise ValueError('Duplicate observation ID within batch')
    processed = {c['channelId'] for c in batch.get('processedChannels', [])}
    if not processed <= eligible.keys():
        raise ValueError('Processed ID outside the frozen inventory')
    published = set(batch.get('verifiedPublishedChannelIds', []))
    if published and (batch.get('publishedSnapshotVerified') is not True
                      or not batch.get('snapshotSha256')):
        raise ValueError('Published IDs need a verified snapshot receipt')
    for observation in observations:
        target = eligible.get(observation['channelId'])
        if target is None or observation['identityHash'] != target['identityHash']:
            raise ValueError('Observation does not match a frozen identity')
        outcome = observation['outcome']
        if outcome not in ('attempted', 'reviewed', 'deferred', 'verified_public'):
            raise ValueError('Explicit accounting outcome required')
        if outcome == 'deferred':
            if (not observation.get('reason')
                    or observation.get('nextRetryAtUtc', 0) <= batch['finishedAtUtc']):
                raise ValueError('Deferral needs a reason and a future retry time')
        if outcome in ('reviewed', 'verified_public') and observation['channelId'] not in processed:
            raise ValueError('Review needs a processed channel record')
        if outcome == 'verified_public' and observation['channelId'] not in published:
            raise ValueError('Public success missing verified snapshot ID')
    if not published <= eligible.keys():
        raise ValueError('Published ID outside the frozen inventory')


def summarize(inventory, batches):
    attempted = set()
    attempt_events = Counter()
    dispositions = {}
    public = set()
    finished = None
    ids = {c['channelId'] for c in inventory['eligibleChannels']}
    for batch in batches:
        attempted.update(c['channelId'] for c in batch.get('processedChannels', []))
        attempt_events.update({c['channelId'] for c in batch.get('processedChannels', [])})
        if batch.get('publishedSnapshotVerified'):
            public = set(batch.get('verifiedPublishedChannelIds', []))
        for observation in batch['rotationObservations']:
            dispositions[observation['channelId']] = observation
        accounted = {cid for cid, o in dispositions.items() if o['outcome'] != 'attempted'}
        if finished is None and accounted == ids:
            finished = batch['finishedAtUtc']
    groups = {}
    for name in GROUPS:
        members = {c['channelId'] for c in inventory['eligibleChannels'] if c['group'] == name}
        deferred = [{**dispositions[cid]} for cid in sorted(members)
                    if dispositions.get(cid, {}).get('outcome') == 'deferred']
        accounted = {cid for cid in members
                     if dispositions.get(cid, {}).get('outcome') in
                     ('reviewed', 'deferred', 'verified_public')}
        groups[name] = {
            'eligible': len(members), 'uniqueAttempted': len(members & attempted),
            'attemptEvents': sum(attempt_events[cid] for cid in members),
            'deferred': deferred, 'unaccountedIds': sorted(members - accounted),
            'verifiedPublicCount': len(members & public),
        }
    result = {'scope': inventory.get('scope', 'offline receipt accounting'),
              'rotationId': inventory['rotationId'], 'catalogVersion': inventory['catalogVersion'],
              'inventorySha256': digest(inventory), 'startedAtUtc': inventory['startedAtUtc'],
              'batchCount': len(batches), 'groups': groups,
              'state': 'accounted_with_deferrals' if finished is not None else 'open',
              'fullLiveRotationMeasured': False}
    if finished is not None:
        result.update(finishedAtUtc=finished,
                      elapsedSeconds=finished - inventory['startedAtUtc'])
    return result


def ingest(state, inventory, receipts):
    validate_inventory(inventory)
    with sqlite3.connect(state) as db:
        db.execute('CREATE TABLE IF NOT EXISTS inventory(value TEXT NOT NULL)')
        db.execute('CREATE TABLE IF NOT EXISTS batches(id TEXT PRIMARY KEY, value TEXT NOT NULL)')
        saved = db.execute('SELECT value FROM inventory').fetchone()
        if saved and saved[0] != encoded(inventory):
            raise ValueError('Frozen inventory cannot change across restarts')
        if not saved:
            db.execute('INSERT INTO inventory VALUES(?)', (encoded(inventory),))
        for batch in receipts:
            existing = db.execute('SELECT value FROM batches WHERE id=?', (batch['batchId'],)).fetchone()
            if existing:
                if existing[0] != encoded(batch):
                    raise ValueError('Repeated batch ID has different content')
                continue
            batches = [json.loads(r[0]) for r in db.execute('SELECT value FROM batches ORDER BY rowid')]
            if 'finishedAtUtc' in summarize(inventory, batches):
                raise ValueError('Closed rotation accepts only identical receipt retries')
            validate_batch(batch, inventory, batches[-1]['finishedAtUtc'] if batches else None)
            db.execute('INSERT INTO batches VALUES(?,?)', (batch['batchId'], encoded(batch)))
        batches = [json.loads(r[0]) for r in db.execute('SELECT value FROM batches ORDER BY rowid')]
        return summarize(inventory, batches)


def demo(root):
    root.mkdir(parents=True, exist_ok=True)
    inventory = {'scope': 'authored offline samples', 'rotationId': 'offline-rotation-1',
                 'catalogVersion': 'fixture-v1', 'startedAtUtc': 1000,
                 'eligibleChannels': [{'channelId': 'sample-' + str(i), 'identityHash': 'hash-' + str(i),
                                       'group': group}
                                      for i, group in enumerate(GROUPS)]}
    def receipt(number, indices):
        end = 1020 if number == 1 else 1700
        observations = []
        for i in indices:
            observation = {'channelId': 'sample-' + str(i), 'identityHash': 'hash-' + str(i),
                           'outcome': 'verified_public' if i == 2 else 'deferred'}
            if i != 2:
                observation.update(reason='identity_review' if i != 0 else 'shared_admission',
                                   nextRetryAtUtc=end + 600)
            observations.append(observation)
        return {'batchId': 'batch-' + str(number), 'rotationId': inventory['rotationId'],
                'catalogVersion': inventory['catalogVersion'], 'checkedAtUtc': end - 10,
                'finishedAtUtc': end, 'processedChannels': [
                    {'channelId': 'sample-' + str(i), 'stage': 'identity' if i else 'structured_api'}
                    for i in indices], 'rotationObservations': observations,
                'publishedSnapshotVerified': True, 'snapshotSha256': 'fixture-hash',
                'verifiedPublishedChannelIds': ['sample-2'] if number == 2 else []}
    batches = [receipt(1, [0, 1]), receipt(2, [0, 2, 3])]
    inv = root / 'inventory.json'
    inv.write_text(json.dumps(inventory, indent=2))
    for i, batch in enumerate(batches, 1):
        (root / ('batch' + str(i) + '.jsonl')).write_text(encoded(batch) + '\n')
    state = root / 'state.sqlite3'
    first = ingest(state, inventory, batches[:1])
    assert 'finishedAtUtc' not in first
    # Each call reopens the local database, exercising restart continuation.
    second = ingest(state, inventory, batches)
    assert second['elapsedSeconds'] == 700 and second['batchCount'] == 2
    assert ingest(state, inventory, batches) == second
    (root / 'after-batch1.json').write_text(json.dumps(first, indent=2))
    (root / 'result.json').write_text(json.dumps(second, indent=2))
    return second


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--demo', type=Path)
    parser.add_argument('--inventory', type=Path)
    parser.add_argument('--receipts', type=Path)
    parser.add_argument('--state', type=Path)
    args = parser.parse_args()
    if args.demo:
        result = demo(args.demo)
    else:
        if not all((args.inventory, args.receipts, args.state)):
            parser.error('--inventory, --receipts and --state are required')
        result = ingest(args.state, json.loads(args.inventory.read_text()),
                        [json.loads(line) for line in args.receipts.read_text().splitlines() if line.strip()])
    print(json.dumps(result, indent=2))


if __name__ == '__main__':
    main()
