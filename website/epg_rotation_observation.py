"""Persistent observation of naturally executed research batches, in a separate DB."""
import collections
import hashlib
import json
from pathlib import Path
import sqlite3
import time
import uuid

GROUPS = ('mainland_official', 'mainland_other', 'non_mainland', 'country_unknown')


def group(payload):
    from epg_official_directory import CNTV, GUANGDONG, station_label
    country = payload.get('countryCode')
    if country == 'CN':
        return ('mainland_official' if station_label(payload.get('name', '')) in
                (CNTV.keys() | GUANGDONG.keys()) else 'mainland_other')
    return 'non_mainland' if country else 'country_unknown'


def connect(directory):
    db = sqlite3.connect(Path(directory) / 'rotation-observation.sqlite3', timeout=1)
    db.row_factory = sqlite3.Row
    db.executescript('''
      CREATE TABLE IF NOT EXISTS rotations(
        id TEXT PRIMARY KEY,catalog_version TEXT NOT NULL,started INTEGER NOT NULL,
        finished INTEGER,baseline TEXT,latest TEXT,scope TEXT NOT NULL);
      CREATE TABLE IF NOT EXISTS members(
        rotation_id TEXT NOT NULL,channel_id TEXT NOT NULL,identity_hash TEXT NOT NULL,
        region_group TEXT NOT NULL,outcome TEXT,reason TEXT,retry INTEGER,
        attempts INTEGER NOT NULL DEFAULT 0,last_at INTEGER,
        PRIMARY KEY(rotation_id,channel_id));
      CREATE TABLE IF NOT EXISTS batches(
        rotation_id TEXT NOT NULL,started INTEGER NOT NULL,finished INTEGER NOT NULL,
        receipt TEXT NOT NULL, PRIMARY KEY(rotation_id,started));
    ''')
    return db



def cached_capture(source, directory, now):
    # Validate the already published file. Do not rebuild the private candidate
    # programme payload, which can consume the bounded worker CPU window.
    from epg_ingest import decode
    import epg_store as store
    from epg_coverage import _published
    result = {'checkedAtUtc': now, 'publishedIds': None,
              'coverage': {'publishedSnapshotVerifiedLocally': False,
                           'publishedCurrentAndFutureChannels': 0}}
    source.execute('SAVEPOINT rotation_snapshot_read')
    try:
        manifest = store.active_manifest(source)
        if manifest is None:
            return result
        path = Path(directory) / 'public/snapshots' / (manifest['sha256'] + '.json.gz')
        if path.stat().st_size > 8 * 1024 * 1024:
            raise ValueError('Snapshot exceeds public limit')
        raw = path.read_bytes()
        if hashlib.sha256(raw).hexdigest() != manifest['sha256']:
            raise ValueError('Snapshot checksum mismatch')
        payload = json.loads(decode(raw))
        mappings = {}
        approved = {}
        for item in payload['channels']:
            parent = (item.get('routeBinding') or {}).get('catalogChannelId', item['id'])
            try:
                mapping = store._approved(source, parent)
                if store.reviewed_data_use(source, mapping['source_id']):
                    mappings[parent] = mapping
                    if store.published_channel(mapping) == item:
                        approved[item['id']] = parent
            except (ValueError, KeyError, TypeError):
                continue
        coverage = result['coverage']
        _published(source, Path(directory) / 'public', mappings, now, coverage)
        current = {p['channelId'] for p in payload['programmes']
                   if p['startUtc'] <= now < p['stopUtc']}
        future = {p['channelId'] for p in payload['programmes'] if p['startUtc'] > now}
        ids = sorted({approved[cid] for cid in current & future & approved.keys()})
        if coverage['publishedSnapshotVerifiedLocally'] and len(ids) == coverage['publishedCurrentAndFutureChannels']:
            result.update(publishedIds=ids, snapshotVersion=manifest['version'],
                          snapshotSha256=manifest['sha256'])
        return result
    finally:
        source.execute('ROLLBACK TO rotation_snapshot_read')
        source.execute('RELEASE rotation_snapshot_read')


def start(source, directory, manifest, now, *, channels=None, paths=None):
    with connect(directory) as db:
        active = db.execute('SELECT id,scope FROM rotations ORDER BY started DESC LIMIT 1').fetchone()
        if active and (channels is None or json.loads(active['scope']).get('frozenCatalogIds')):
            return active['id']
        rows = source.execute('SELECT channel_id,identity_hash,payload,next_retry,lease_until,last_error,state '
                              'FROM epg_channel_research_jobs WHERE active=1').fetchall()
        if not rows and not channels:
            return None
        baseline = cached_capture(source, directory, now)
        rotation = uuid.uuid4().hex
        queued = len(rows)
        if channels is not None:
            from epg_auto_search_worker import target_hash
            frozen = [(c['id'], target_hash(c, paths[c['id']]), group(c)) for c in channels]
        else:
            frozen = [(r['channel_id'], r['identity_hash'], group(json.loads(r['payload']))) for r in rows]
        db.execute('INSERT INTO rotations VALUES(?,?,?,NULL,?,?,?)',
                   (rotation, manifest['version'], now, json.dumps(baseline),
                    json.dumps(baseline), json.dumps({'eligibleActiveResearchIds': queued,
                    'catalogChannels': manifest.get('channelCount'),
                    'frozenCatalogIds': len(frozen) if channels is not None else None,
                    'scope': 'frozen catalogue inventory' if channels is not None else 'frozen active research inventory'})))
        for cid, identity, region in frozen:
            db.execute('INSERT INTO members(rotation_id,channel_id,identity_hash,region_group) VALUES(?,?,?,?)',
                       (rotation, cid, identity, region))
        return rotation


def finish(source, directory, rotation, result, now):
    if rotation is None:
        return
    try:
        latest = cached_capture(source, directory, now)
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error) as error:
        latest = {'checkedAtUtc': now, 'publishedIds': None,
                  'verificationErrorType': type(error).__name__,
                  'coverage': {'publishedSnapshotVerifiedLocally': False}}
    with connect(directory) as db:
        prior = db.execute('SELECT * FROM rotations WHERE id=?', (rotation,)).fetchone()
        if prior is None or prior['finished'] is not None:
            return
        if db.execute('SELECT 1 FROM batches WHERE rotation_id=? AND started=?',
                      (rotation, result['checkedAtUtc'])).fetchone():
            return
        processed = {x['channelId']: x for x in result.get('processedChannels', [])}
        rows = {r['channel_id']: r for r in source.execute(
            'SELECT channel_id,identity_hash,next_retry,lease_until,last_error,state,active '
            'FROM epg_channel_research_jobs')}
        # Deferrals come only from persisted future retries/leases or an observed
        # global admission checkpoint. Due, unvisited IDs remain unaccounted.
        retry = result.get('admissionRetryAtUtc') or result.get('nextRetryAtUtc') or 0
        global_pause = result.get('state') in (
            'waiting_shared_admission', 'waiting_manual_action', 'waiting_upstream')
        changes = []
        for member in db.execute('SELECT * FROM members WHERE rotation_id=?', (rotation,)).fetchall():
            cid = member['channel_id']
            row = rows.get(cid)
            item = processed.get(cid)
            outcome = reason = None
            until = None
            if row is not None and row['identity_hash'] != member['identity_hash']:
                outcome, reason = 'changed', 'catalog_identity_changed'
            elif cid in (latest.get('publishedIds') or []):
                outcome, reason = 'verified_public', 'verified_snapshot'
            elif global_pause and retry > now:
                outcome, reason, until = 'deferred', result.get('safeError') or result['state'], retry
            elif row is None:
                continue
            elif not row['active']:
                outcome, reason = 'retired', 'research_job_inactive'
            elif row['next_retry'] > now:
                outcome, reason, until = 'deferred', row['last_error'] or row['state'], row['next_retry']
            elif row['lease_until'] > now:
                outcome, reason, until = 'deferred', 'active_lease', row['lease_until']
            elif item and item.get('auditRecorded'):
                outcome, reason = 'attempted_pending', item['state']
            if outcome and (item is not None or
                            (outcome, reason, until) !=
                            (member['outcome'], member['reason'], member['retry'])):
                db.execute('UPDATE members SET outcome=?,reason=?,retry=?,last_at=? '
                           'WHERE rotation_id=? AND channel_id=?',
                           (outcome, reason, until, now, rotation, cid))
                changes.append({'channelId': cid, 'identityHash': member['identity_hash'],
                                'outcome': outcome, 'reason': reason, 'nextRetryAtUtc': until,
                                'attempted': item is not None})
            if item:
                db.execute('UPDATE members SET attempts=attempts+1 WHERE rotation_id=? AND channel_id=?',
                           (rotation, cid))
        safe = {'catalogVersion': result.get('catalogVersion'), 'state': result.get('state'),
                'workerFinishedAtUtc': result.get('finishedAtUtc'),
                'admissionRetryAtUtc': result.get('admissionRetryAtUtc'),
                'safeError': result.get('safeError'), 'observations': changes,
                'attemptedIds': sorted(processed), 'publishedIds': latest.get('publishedIds'),
                'publishedSnapshotVerified': latest['coverage']['publishedSnapshotVerifiedLocally']}
        db.execute('INSERT INTO batches VALUES(?,?,?,?)',
                   (rotation, result['checkedAtUtc'], now, json.dumps(safe)))
        db.execute('UPDATE rotations SET latest=? WHERE id=?', (json.dumps(latest), rotation))
        pending = db.execute("SELECT count(*) FROM members WHERE rotation_id=? "
                             "AND (outcome IS NULL OR outcome='attempted_pending')", (rotation,)).fetchone()[0]
        if not pending and latest.get('publishedIds') is not None:
            db.execute('UPDATE rotations SET finished=? WHERE id=?', (now, rotation))


def read(path, rotation=None):
    # API access is strictly read-only and never runs schema migration.
    if not path.is_file():
        return {'state': 'not_started'}
    db = sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True, timeout=1)
    db.row_factory = sqlite3.Row
    try:
        db.execute('BEGIN')
        row = (db.execute('SELECT * FROM rotations WHERE id=?', (rotation,)).fetchone() if rotation
               else db.execute('SELECT * FROM rotations ORDER BY started DESC LIMIT 1').fetchone())
        if row is None:
            return {'state': 'not_found'}
        members = db.execute('SELECT * FROM members WHERE rotation_id=? ORDER BY channel_id',
                             (row['id'],)).fetchall()
        baseline, latest = json.loads(row['baseline']), json.loads(row['latest'])
        initial, public = baseline.get('publishedIds'), latest.get('publishedIds')
        groups = {}
        for name in GROUPS:
            selected = [dict(m) for m in members if m['region_group'] == name]
            ids = {m['channel_id'] for m in selected}
            groups[name] = {
                'eligible': len(ids), 'uniqueAttempted': sum(m['attempts'] > 0 for m in selected),
                'attemptEvents': sum(m['attempts'] for m in selected),
                'unaccounted': sum(m['outcome'] in (None, 'attempted_pending') for m in selected),
                'deferred': sum(m['outcome'] == 'deferred' for m in selected),
                'reasons': dict(collections.Counter(m['reason'] for m in selected if m['reason'])),
                'verifiedPublicCount': len(ids & set(public)) if public is not None else None}
        result = {'rotationId': row['id'], 'catalogVersion': row['catalog_version'],
                  'startedAtUtc': row['started'], 'state': 'open' if row['finished'] is None else 'accounted',
                  'scope': json.loads(row['scope']), 'groups': groups,
                  'batchCount': db.execute('SELECT count(*) FROM batches WHERE rotation_id=?',
                                           (row['id'],)).fetchone()[0],
                  'inventorySha256': hashlib.sha256(json.dumps(
                    sorted((m['channel_id'], m['identity_hash'], m['region_group']) for m in members),
                    separators=(',', ':')).encode()).hexdigest(),
                  'baselineVerifiedAtUtc': baseline.get('checkedAtUtc'),
                  'latestVerifiedAtUtc': latest.get('checkedAtUtc') if public is not None else None,
                  'latestVerificationAttemptAtUtc': latest.get('checkedAtUtc'),
                  'verificationErrorType': latest.get('verificationErrorType'),
                  'snapshotSha256': latest.get('snapshotSha256'),
                  'snapshotVersion': latest.get('snapshotVersion'),
                  'verifiedPublishedIds': public,
                  'baselinePublicCount': len(initial) if initial is not None else None,
                  'latestPublicCount': len(public) if public is not None else None,
                  'addedPublishedChannelIds': sorted(set(public) - set(initial))
                    if initial is not None and public is not None else None,
                  'removedPublishedChannelIds': sorted(set(initial) - set(public))
                    if initial is not None and public is not None else None,
                  'members': [{k: m[k] for k in ('channel_id','identity_hash','region_group','outcome',
                                               'reason','retry','attempts','last_at')} for m in members]}
        result['latestBatches'] = []
        for batch in db.execute('SELECT started,finished,receipt FROM batches WHERE rotation_id=? '
                                'ORDER BY started DESC LIMIT 20', (row['id'],)):
            receipt = json.loads(batch['receipt'])
            result['latestBatches'].append({
                'startedAtUtc': batch['started'], 'finishedAtUtc': batch['finished'],
                'workerFinishedAtUtc': receipt.get('workerFinishedAtUtc'),
                'catalogVersion': receipt.get('catalogVersion'), 'state': receipt.get('state'),
                'admissionRetryAtUtc': receipt.get('admissionRetryAtUtc'),
                'safeError': receipt.get('safeError'),
                'attemptedIds': receipt.get('attemptedIds', []),
                'recordedObservationCount': len(receipt.get('observations', [])),
                'publishedSnapshotVerified': receipt.get('publishedSnapshotVerified')})
        if row['finished'] is not None:
            result.update(finishedAtUtc=row['finished'], elapsedSeconds=row['finished'] - row['started'])
        return result
    finally:
        db.close()


def source_execution(path):
    if not path.is_file():
        return None
    db = sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True, timeout=1)
    try:
        row = db.execute("SELECT value FROM epg_checkpoints "
                         "WHERE name='channel_auto_search_last_execution'").fetchone()
        if row is None:
            return None
        value = json.loads(row[0])
        if not isinstance(value, dict):
            raise ValueError('Invalid execution checkpoint shape')
        allowed = ('checkedAtUtc', 'finishedAtUtc', 'state', 'safeError', 'errorPhase',
                   'errorFamily', 'sqliteCode', 'claimedChannels',
                   'observationRotationId', 'observationErrorType')
        return {key: value[key] for key in allowed if key in value}
    finally:
        db.close()


def source_execution_diagnostic(path):
    """Observe the optional checkpoint without exposing exception contents.

    Numeric primary codes are stable SQLite identifiers. Older Python SQLite
    bindings may omit error codes; preserve that uncertainty as SQLITE_UNKNOWN.
    This classification never retries, sleeps or changes worker control state.
    """
    diagnostic = {'diagnosticVersion': 'source-execution-v1',
                  'checkedAtUtc': int(time.time())}
    health = None
    try:
        health = source_execution(path)
        diagnostic['state'] = 'missing' if health is None else 'ok'
    except sqlite3.Error as error:
        code = getattr(error, 'sqlite_errorcode', None)
        primary = code & 0xff if type(code) is int and code >= 0 else None
        allowed = {1: 'SQLITE_ERROR', 3: 'SQLITE_PERM', 4: 'SQLITE_ABORT',
                   5: 'SQLITE_BUSY', 6: 'SQLITE_LOCKED', 7: 'SQLITE_NOMEM',
                   8: 'SQLITE_READONLY', 9: 'SQLITE_INTERRUPT', 10: 'SQLITE_IOERR',
                   11: 'SQLITE_CORRUPT', 13: 'SQLITE_FULL', 14: 'SQLITE_CANTOPEN',
                   17: 'SQLITE_SCHEMA', 18: 'SQLITE_TOOBIG', 19: 'SQLITE_CONSTRAINT',
                   20: 'SQLITE_MISMATCH', 21: 'SQLITE_MISUSE', 23: 'SQLITE_AUTH',
                   26: 'SQLITE_NOTADB'}
        diagnostic.update(state='temporarily_unavailable' if primary in (5, 6) else 'read_failed',
                          errorCategory='sqlite', sqliteCode=allowed.get(primary, 'SQLITE_UNKNOWN'))
    except OSError:
        diagnostic.update(state='read_failed', errorCategory='io')
    except (ValueError, TypeError):
        diagnostic.update(state='read_failed', errorCategory='invalid_checkpoint')
    return health, diagnostic
