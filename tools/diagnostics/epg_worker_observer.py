"""Optional post-run observer. Reads worker results without changing worker state."""
import hashlib
import json


def snapshot_ids(raw, expected_sha256, approved_ids, now):
    """Verify one supplied local snapshot, retaining current and future approvals."""
    if hashlib.sha256(raw).hexdigest() != expected_sha256:
        raise ValueError('Snapshot checksum mismatch')
    payload = json.loads(raw)
    channel_ids = {row['id'] for row in payload['channels']}
    current = {row['channelId'] for row in payload['programmes']
               if row['startUtc'] <= now < row['stopUtc']}
    future = {row['channelId'] for row in payload['programmes'] if row['startUtc'] > now}
    return channel_ids & current & future & set(approved_ids)


def observe(inventory, batch_id, result, identities, snapshot):
    """Return an additive receipt, leaving admission/selection/publication untouched.

    identities is a read-only post-run identity-hash map. snapshot contains local
    bytes, their expected checksum and IDs already approved by the publisher.
    Missing or changed identities remain unaccounted.
    """
    if result['catalogVersion'] != inventory['catalogVersion']:
        raise ValueError('Catalogue changed during the frozen rotation')
    end = result.get('finishedAtUtc', result['checkedAtUtc'])
    eligible = {row['channelId']: row for row in inventory['eligibleChannels']}
    public = snapshot_ids(snapshot['raw'], snapshot['sha256'], snapshot['approvedIds'], end)
    public &= eligible.keys()
    processed, observations = [], []
    for item in result['processedChannels']:
        cid = item['channelId']
        frozen = eligible.get(cid)
        if frozen is None:
            continue
        if identities.get(cid) != frozen['identityHash']:
            continue
        # Only fields needed for accounting leave the worker result.
        processed.append({key: item[key] for key in ('channelId', 'stage', 'state') if key in item})
        observation = {'channelId': cid, 'identityHash': frozen['identityHash'],
                       'outcome': 'attempted'}
        if cid in public:
            observation['outcome'] = 'verified_public'
        elif item.get('auditRecorded') and item.get('nextRetryAtUtc', 0) > end:
            observation.update(outcome='deferred', reason=item.get('safeError') or item['state'],
                               nextRetryAtUtc=item['nextRetryAtUtc'])
        observations.append(observation)
    return {
        'batchId': batch_id, 'rotationId': inventory['rotationId'],
        'catalogVersion': result['catalogVersion'], 'checkedAtUtc': result['checkedAtUtc'],
        'finishedAtUtc': end, 'processedChannels': processed,
        'rotationObservations': observations,
        'publishedSnapshotVerified': True, 'snapshotSha256': snapshot['sha256'],
        'verifiedPublishedChannelIds': sorted(public),
        'publicationAttribution': 'observed_existing_snapshot',
    }
