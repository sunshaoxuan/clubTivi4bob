"""Persistent channel-first search: bounded serial batches, durable rotation and backoff.

Unconfirmed identities stay behind the identity gate. Search and technical HTTP
evidence do not create mappings, data grants, programmes or public snapshots.
"""
import argparse
import fcntl
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import time
import uuid

import epg_auto_search as search
import epg_channel_research as queue
import epg_evidence_review as review
import epg_locked_recovery as recovery
import epg_playback_demand as playback_demand
from epg_channel_research_worker import load_targets
from epg_locked_recovery import research_protected_ids as protected_ids
from epg_ingest import database, EpgError

CHECKPOINT = 'channel_auto_search'
CONTROL = 'channel_auto_search_control'
EXECUTION = 'channel_auto_search_last_execution'
SQLITE_BUSY_WAIT_MS = 5000


def migrate(conn):
    queue.migrate(conn)
    review.migrate(conn)
    conn.executescript('''
      CREATE TABLE IF NOT EXISTS epg_checkpoints(name TEXT PRIMARY KEY,value TEXT NOT NULL);
      CREATE TABLE IF NOT EXISTS epg_research_http_cache(
        url TEXT PRIMARY KEY,checked_at INTEGER NOT NULL,result TEXT NOT NULL);
      CREATE TABLE IF NOT EXISTS epg_research_search_progress(
        channel_id TEXT PRIMARY KEY,identity_hash TEXT NOT NULL,phase_index INTEGER NOT NULL);
    ''')


def read_checkpoint(conn, name):
    row = conn.execute('SELECT value FROM epg_checkpoints WHERE name=?', (name,)).fetchone()
    return json.loads(row[0]) if row else {}


def check_cross_index(conn, checkpoint, index, query, now):
    if index is None:
        return 'not_configured', []
    backoff = read_checkpoint(conn, checkpoint)
    if backoff.get('retryAtUtc', 0) > now:
        state = backoff.get('state')
        return ('provider_quota_exhausted' if state == 'provider_quota_exhausted' else 'backoff'), []
    state, hits = index(query)
    if state in {'rate_limited', 'unavailable', 'invalid_response', 'authorization_required',
                 'provider_quota_exhausted'}:
        delay = 86400 if state == 'authorization_required' else 3600
        with conn:
            conn.execute('INSERT OR REPLACE INTO epg_checkpoints VALUES(?,?)',
                (checkpoint, queue.encoded({'retryAtUtc': now + delay, 'state': state})))
    return state, hits


def execution_receipt(conn, now, result=None, error=None):
    """Publish execution health separately from the last completed search batch.

    A partial batch may already have committed channel audits. Never replace
    that progress or reset claims/retry floors after an infrastructure failure.
    Error messages can contain private data and must never enter this receipt.
    """
    receipt = {'checkedAtUtc': now, 'state': 'deferred' if error is not None else result['state'],
               'safeError': 'auto_search_worker_check_failed' if error is not None else result.get('safeError'),
               'auditHistoryRetained': True, 'retryFloorsRetained': True}
    if error is not None:
        phases = {'run', 'sync_known', 'choose', 'claim_target', 'checked_candidates',
                  'finish', 'finish_review', 'stage_identity', 'validate_one_source', 'save_checkpoint',
                  'load_targets', 'migrate', '_audit', 'enqueue'}
        trace = error.__traceback__
        while trace is not None:
            name = trace.tb_frame.f_code.co_name
            if name in phases:
                receipt['errorPhase'] = name
            trace = trace.tb_next
        if isinstance(error, sqlite3.Error):
            receipt['errorFamily'] = 'sqlite'
            code = getattr(error, 'sqlite_errorname', '')
            allowed = {'SQLITE_BUSY', 'SQLITE_LOCKED', 'SQLITE_READONLY', 'SQLITE_FULL', 'SQLITE_IOERR',
                       'SQLITE_CONSTRAINT', 'SQLITE_ERROR', 'SQLITE_INTERRUPT', 'SQLITE_CANTOPEN'}
            receipt['sqliteCode'] = code if code in allowed else 'SQLITE_OTHER'
        elif isinstance(error, EpgError):
            receipt['errorFamily'] = 'epg_validation'
        elif isinstance(error, OSError):
            receipt['errorFamily'] = 'io'
        else:
            receipt['errorFamily'] = 'invalid_data'
    else:
        receipt['claimedChannels'] = result.get('claimedChannels', 0)
        receipt['finishedAtUtc'] = result.get('finishedAtUtc', now)
        for key in ('observationRotationId', 'observationErrorType'):
            if result.get(key):
                receipt[key] = result[key]
    # A failed SQL statement may leave a transaction open. Roll it back before
    # the independent receipt; earlier per-channel commits remain untouched.
    if error is not None:
        conn.rollback()
    try:
        with conn:
            conn.execute('INSERT OR REPLACE INTO epg_checkpoints(name,value) VALUES(?,?)',
                         (EXECUTION, queue.encoded(receipt)))
        receipt['durable'] = True
    except sqlite3.Error:
        conn.rollback()
        receipt['durable'] = False
    return receipt


def save_checkpoint(conn, result):
    directory = result.pop('_roundDirectory', None)
    if directory is not None:
        try:
            from epg_research_rounds import record
            result['coverageRound'] = record(conn, directory, result['checkedAtUtc'],
                execution=result, now=result.get('finishedAtUtc', result['checkedAtUtc']))
        except (OSError, ValueError, KeyError, TypeError, sqlite3.Error):
            result['coverageRound'] = {'state':'measurement_unavailable','coverageNotAssumed':True}
    previous = read_checkpoint(conn, CHECKPOINT)
    accepted = [v['channelId'] for v in result.get('processedChannels', []) if v.get('searchEvidenceAccepted')]
    if accepted:
        result.update(lastAcceptedSearchAtUtc=result.get('finishedAtUtc', result['checkedAtUtc']),
                      lastAcceptedChannelIds=accepted)
    else:
        for key in ('lastAcceptedSearchAtUtc', 'lastAcceptedChannelIds'):
            if key in previous:
                result[key] = previous[key]
    with conn:
        conn.execute('INSERT OR REPLACE INTO epg_checkpoints(name,value) VALUES(?,?)', (CHECKPOINT, queue.encoded(result)))
        conn.execute('INSERT OR REPLACE INTO epg_checkpoints(name,value) VALUES(?,?)', ('channel_research', queue.encoded(result)))
    return result


def control(conn, now, error, retry_at=None, manual=False, upstream_status=None):
    value = read_checkpoint(conn, CONTROL)
    previous_since = value.get('pausedSinceUtc') if value.get('safeError') == error else None
    value = {'safeError': error, 'checkedAtUtc': now,
             'requiresManualAction': manual or value.get('requiresManualAction', False),
             'retryAtUtc': max(value.get('retryAtUtc') or 0, retry_at or now + 3600),
             # Keep the first time this same pause was seen, so a stuck
             # upstream is visible as one long pause rather than fresh retries.
             'pausedSinceUtc': previous_since if type(previous_since) is int else now}
    if type(upstream_status) is int:
        value['upstreamHttpStatus'] = upstream_status
    with conn:
        conn.execute('INSERT OR REPLACE INTO epg_checkpoints(name,value) VALUES(?,?)', (CONTROL, queue.encoded(value)))


def target_hash(channel, path):
    return queue.target_hash(channel, path)


def sync_known(conn, manifest, channels, paths, now):
    by_id, protected = {c['id']: c for c in channels}, protected_ids(conn, now)
    for row in conn.execute('SELECT channel_id FROM epg_channel_research_jobs').fetchall():
        cid = row[0]
        if cid not in by_id:
            queue.deactivate(conn, cid, now, 'catalog_channel_removed')
        else:
            queue.enqueue(conn, by_id[cid], manifest['version'], paths[cid], now, protected=cid in protected)
    return by_id, protected


def research_priority(channel, path=None):
    """Public category hints affect scheduling only, never identity facts.

    Missing country metadata must not push a Taiwan/HK/Macao catalogue target
    behind every explicitly regional target. An explicit nonregional country
    still takes precedence over a contradictory category. Do not persist the
    hint into the catalogue, identity evidence, or the legacy discovery queue.
    """
    country = channel.get('countryCode')
    regional = country in {'CN', 'HK', 'MO', 'TW'}
    if country in (None, ''):
        regional = any(part in {'中国', '中國', '香港', '澳门', '澳門', '台湾', '台灣', '臺灣'}
                       for part in (path or []))
    playable = any(route.get('lastPlayableAt') for route in channel.get('routes', []))
    return (0 if regional else 10) + int(not playable)


FOLLOWUP = 'channel_search_followup_v1'
REGIONAL_BLOCKS = ('CN', 'CN', 'JP', 'TW', 'HK', None)
ROTATION_REGIONS = frozenset(REGIONAL_BLOCKS) - {None}


def due_followup(conn, protected, now, handled):
    """Consume no budget or lease unless the original queue also says due."""
    task = read_checkpoint(conn, FOLLOWUP)
    cid = task.get('channelId')
    if (not cid or cid in protected or cid in handled or task.get('completedAtUtc')
            or not task.get('notBeforeUtc', now + 1) <= now < task.get('expiresAtUtc', 0)):
        return None
    return conn.execute('''SELECT * FROM epg_channel_research_jobs WHERE channel_id=?
        AND identity_hash=? AND active=1 AND next_retry<=? AND lease_until<=?''',
        (cid, task.get('identityHash'), now, now)).fetchone()


def choose(conn, manifest, channels, paths, protected, now, handled, *, regional_rotation=False):
    # Previously due cases rotate first. An exhausted/incomplete channel has a
    # persisted future retry and cannot monopolize this batch or the next one.
    rows = conn.execute('''SELECT * FROM epg_channel_research_jobs WHERE active=1
      AND next_retry<=? AND lease_until<=?
      ORDER BY priority/10,CASE WHEN identity_evidence IS NOT NULL THEN 0 ELSE 1 END,
      priority,next_retry,channel_id''', (now, now)).fetchall()
    by_id = {c['id']: c for c in channels}
    # Apply the same scheduling hint to retained jobs and newly selected
    # targets. Earlier jobs must not keep camera/name-only cases ahead of
    # clear broadcast targets solely because their IDs were admitted first.
    # This is never an identity decision: all jobs and retry floors survive.
    eligible = [r for r in rows if r['channel_id'] in by_id
                and r['channel_id'] not in handled and r['channel_id'] not in protected]
    recovering = recovery.eligible_ids(conn, now)
    # Recompute from current public metadata for both old and new jobs. Keep
    # stored identities, attempts, evidence, leases and retry floors unchanged.
    # Retain the existing within-bucket playability score. This change only
    # repairs regional grouping, not the stored public playback observations.
    ranks = {r['channel_id']: 10 * (research_priority(by_id[r['channel_id']], paths[r['channel_id']]) // 10)
             + r['priority'] % 10
             for r in eligible}
    fairness = read_checkpoint(conn, 'channel_search_fairness')
    country_turns = fairness.get('countryLastClaim', {})
    # Blocks of three claims give mainland television dedicated capacity
    # alongside existing regional and general catalogue passes.
    region = REGIONAL_BLOCKS[(fairness.get('claims', 0) // 3) % len(REGIONAL_BLOCKS)]
    def region_rank(channel):
        country = channel.get('countryCode')
        return int(regional_rotation and (
            country != region if region else country in ROTATION_REGIONS))

    def media_rank(channel):
        if not regional_rotation or region != 'CN' or channel.get('countryCode') != 'CN':
            return 0
        path = paths[channel['id']]
        if any(part in {'广播', '電臺', '电台', '廣播'} for part in path):
            return 3
        if any(part in {'央视', '央視'} for part in path):
            return 0 if re.fullmatch(r'CCTV\s*-?\s*(?:5\+|[1-9]|1[0-7])', channel['name'], re.I) else 1
        return 2

    def rotation_rank(channel):
        return region_rank(channel), media_rank(channel)

    eligible.sort(key=lambda r: (r['channel_id'] not in recovering,
        rotation_rank(by_id[r['channel_id']]),
        country_turns.get(by_id[r['channel_id']].get('countryCode') or '__unknown__', -1), ranks[r['channel_id']] // 10,
        0 if r['identity_evidence'] is not None else 1, ranks[r['channel_id']],
        broadcast_rank(by_id[r['channel_id']], paths[r['channel_id']]),
        r['next_retry'], r['channel_id']))
    row = next(iter(eligible), None)
    if row and row['channel_id'] in recovering:
        return row
    known = {r[0] for r in conn.execute('SELECT channel_id FROM epg_channel_research_jobs')}
    excluded = known | protected | handled
    channel = min((c for c in channels if c['id'] not in excluded),
        key=lambda c: (rotation_rank(c), country_turns.get(c.get('countryCode') or '__unknown__', -1),
                       research_priority(c, paths[c['id']]), broadcast_rank(c, paths[c['id']]), c['id']),
        default=None)
    if channel is None:
        return row
    if row:
        due_rank = rotation_rank(by_id[row['channel_id']])
        new_rank = rotation_rank(channel)
        if due_rank < new_rank or (due_rank == new_rank and not due_rank[0]
                                  and fairness.get('claims', 0) % 2 == 0):
            return row
    # Admit a single real public target, never a bulk provider/source scan.
    queue.enqueue(conn, channel, manifest['version'], paths[channel['id']], now)
    return conn.execute('SELECT * FROM epg_channel_research_jobs WHERE channel_id=?', (channel['id'],)).fetchone()


def broadcast_rank(channel, path=None):
    """A scheduling hint only. Never evidence of identity or programme content."""
    name = channel['name']
    if any(re.fullmatch(r'(?:广播|廣播|電臺|电台|央視|央视)', part) for part in (path or [])):
        return 0
    if re.search(r'(?:CCTV|CGTN|电视|電視|卫视|衛視|广播|廣播|電臺|电台|新闻综合|新聞綜合|\bTV\b|\bRadio\b|\bFM\b|\bAM\b)', name, re.I):
        return 0
    return 1


def phase(conn, row):
    value = conn.execute('SELECT identity_hash,phase_index FROM epg_research_search_progress WHERE channel_id=?', (row['channel_id'],)).fetchone()
    return value[1] if value and value[0] == row['identity_hash'] else 0


def claim_target(conn, expected, now, *, admit=None):
    """CAS the planned identity and review, not whichever row replaced it."""
    token = uuid.uuid4().hex
    conn.execute('BEGIN IMMEDIATE')
    try:
        if expected['channel_id'] in protected_ids(conn, now):
            conn.rollback()
            return None
        if admit is not None:
            eligible = conn.execute('''SELECT 1 FROM epg_channel_research_jobs
              WHERE channel_id=? AND identity_hash=? AND payload=? AND identity_evidence IS ?
              AND state=? AND active=1 AND next_retry<=? AND lease_until<=?''',
              (expected['channel_id'], expected['identity_hash'], expected['payload'],
               expected['identity_evidence'], expected['state'], now, now)).fetchone()
            if eligible is None:
                conn.rollback()
                return None
            # Acquire the EPG writer before recording a shared AI reservation.
            # Admission is a local DB operation, never a network call. A full
            # shared window rolls back without changing attempts/retry floors.
            admit()
        changed = conn.execute('''UPDATE epg_channel_research_jobs SET lease_token=?,lease_until=?,
          next_retry=?,attempts=attempts+1,updated_at=? WHERE channel_id=? AND identity_hash=?
          AND payload=? AND identity_evidence IS ? AND state=? AND active=1
          AND next_retry<=? AND lease_until<=?''',
          (token, now + 120, now + 3600, now, expected['channel_id'], expected['identity_hash'],
           expected['payload'], expected['identity_evidence'], expected['state'], now, now)).rowcount
        if changed != 1:
            conn.rollback()
            return None
        row = conn.execute('SELECT * FROM epg_channel_research_jobs WHERE channel_id=?', (expected['channel_id'],)).fetchone()
        queue._audit(conn, row, now, 'channel_auto_search_claimed', {'networkRequests': 0, 'nextRetryAt': row['next_retry']})
        fairness = read_checkpoint(conn, 'channel_search_fairness')
        fairness['claims'] = int(fairness.get('claims', 0)) + 1
        country = json.loads(row['payload']).get('countryCode') or '__unknown__'
        fairness.setdefault('countryLastClaim', {})[country] = fairness['claims']
        conn.execute('INSERT OR REPLACE INTO epg_checkpoints VALUES(?,?)',
                     ('channel_search_fairness', queue.encoded(fairness)))
        conn.commit()
        return dict(row)
    except BaseException:
        conn.rollback()
        raise


def checked_candidates(conn, evidence, request, now, checker):
    checks = []
    for candidate in evidence['candidates'][:2]:
        url = candidate['url']
        # Recheck the current phase policy before consulting historical cache.
        # Keep legal old cache/audits intact, but do not reuse programme pages
        # as identity evidence after an identity or policy transition.
        if not search.candidate_allowed(url, request['domains'], request['stage'], request=request):
            evidence.setdefault('phaseExcludedReferences', []).append({
                'urlSha256': hashlib.sha256(url.encode()).hexdigest(),
                'reason': 'candidate_phase_or_access_policy_rejected'})
            continue
        cached = conn.execute('SELECT checked_at,result FROM epg_research_http_cache WHERE url=?', (url,)).fetchone()
        cached_value = json.loads(cached[1]) if cached else {}
        old_head = (request['stage'] != 'identity' and cached_value.get('httpStatus') == 200
                    and cached_value.get('bodyBytes') == 0
                    and cached_value.get('contentInspectionVersion', 0) < 2)
        if cached and now - cached[0] < 21600 and not old_head:
            check = json.loads(cached[1])
            # A shared page is not downloaded again for a different target;
            # target-specific snippets from the first check are not reused.
            check.update(cacheReused=True, selectedIdentityRechecked=False, originalCheckedAtUtc=cached[0])
            check.pop('selectedNameExcerpts', None)
            if isinstance(check.get('visibleText'), str) and request['stage'] == 'identity':
                check.update(search.inspect_text(check['visibleText'], request, source_url=check.get('url')))
                references = set(check.get('bodyReferenceSha256', []))
                check['linkedRouteSha256'] = sorted({hashlib.sha256(url.encode()).hexdigest()
                    for url in request.get('catalogRoutes', []) if hashlib.sha256(url.encode()).hexdigest() in references})
        else:
            if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='source_health'").fetchone():
                deferred = None
                for source in conn.execute('SELECT * FROM source_health WHERE next_retry>? AND (last_error IS NOT NULL OR state=\'probing\')', (now,)):
                    configuration = json.loads(source['configuration'])
                    urls = {source['url'], *configuration.get('redirectUrls', [])}
                    if configuration.get('format') == 'taipei-monthly-csv':
                        from epg_taipei import METADATA
                        urls.add(METADATA)
                    if url in urls:
                        deferred = source
                        break
                if deferred is not None:
                    checks.append({'url': url, 'result': 'source_retry_deferred', 'bodyBytes': 0,
                        'reason': 'Existing source failure backoff retained; no upstream request.',
                        'checkedAtUtc': now, 'cacheReused': True, 'sourceNextRetryAtUtc': deferred['next_retry']})
                    continue
            try:
                check = checker(url, request)
            except (OSError, TimeoutError, ValueError):
                check = {'url': url, 'result': 'bounded_check_failed', 'bodyBytes': 0,
                         'reason': 'Bounded technical check failed; not adopted.'}
            check.update(checkedAtUtc=now, cacheReused=False)
            with conn:
                conn.execute('INSERT OR REPLACE INTO epg_research_http_cache VALUES(?,?,?)', (url, now, queue.encoded(check)))
                conn.execute('DELETE FROM epg_research_http_cache WHERE url IN (SELECT url FROM epg_research_http_cache ORDER BY checked_at DESC,url LIMIT -1 OFFSET 500)')
        checks.append(check)
    return checks


def _safe_transport_diagnostic(value):
    # Store fixed metadata only; never serialize exception text or arbitrary keys.
    if (type(value) is dict and set(value) in ({'phase', 'category'},
                {'phase', 'category', 'exceptionType', 'errno', 'errnoName'})
            and type(value['phase']) is str and type(value['category']) is str
            and value['phase'] in {'request_open', 'response_read', 'response_finish'}
            and value['category'] in {'dns', 'tls', 'open_timeout', 'read_timeout',
                                      'timeout', 'tcp_or_io', 'format', 'unclassified'}):
        result = {'phase': value['phase'], 'category': value['category']}
        if 'exceptionType' in value:
            import errno
            import socket
            kinds = {'RemoteDisconnected', 'gaierror', 'SSLError', 'ConnectionRefusedError',
                     'ConnectionResetError', 'ConnectionAbortedError', 'BrokenPipeError',
                     'TimeoutError', 'OSError', 'ValueError', 'unclassified'}
            if type(value['exceptionType']) is not str or value['exceptionType'] not in kinds:
                return None
            code, name = value['errno'], value['errnoName']
            codes = (dict(errno.errorcode) if value['exceptionType'] != 'gaierror' else
                     {getattr(socket, key): key for key in dir(socket) if key.startswith('EAI_')})
            if not (code is None and name is None):
                if (type(code) is not int or type(name) is not str or code not in codes
                        or codes[code] != name or value['exceptionType'] == 'SSLError'):
                    return None
            result.update(exceptionType=value['exceptionType'], errno=code, errnoName=name)
        return result
    return None


def finish(conn, claim, request, evidence, now, *, error=None, retry_at=None, manual=False,
           transport_diagnostic=None):
    conn.execute('BEGIN IMMEDIATE')
    try:
        row = queue._current(conn, claim, now)
        if row['channel_id'] in protected_ids(conn, now):
            raise EpgError('auto_search_protected_mapping')
        newly_reviewed = bool(row['identity_evidence']) and not claim['identity_evidence']
        advanced = bool(evidence and evidence.get('sourceValidationHandoffs')) or newly_reviewed
        if request['stage'] == 'identity':
            delay = min(7 * 86400, 21600 * 2 ** min(max(0, row['attempts'] - 1), 5))
        else:
            cycle = phase(conn, row) // len(search.PHASES)
            delay = 900 if cycle == 0 else min(7 * 86400, 21600 * 2 ** min(cycle-1, 5))
        if advanced and not error:
            delay = 0
        # The one-hour in-flight reservation is not a source retry. Release it
        # after successful work; retain external retry dates and newer deferrals.
        retry = max(now, retry_at if retry_at is not None else now + delay)
        if row['next_retry'] > claim['next_retry']:
            retry = max(retry, row['next_retry'])
        state = row['state'] if row['identity_evidence'] else 'pending_identity'
        if row['identity_evidence'] and state not in queue.RECORDED_SEARCH_OUTCOMES:
            state = 'waiting_validation'
        reason = error or ('identity_review_required' if not row['identity_evidence'] else state)
        changed = conn.execute('''UPDATE epg_channel_research_jobs SET state=?,next_retry=?,
          lease_token=NULL,lease_until=0,updated_at=?,last_error=? WHERE channel_id=?
          AND identity_hash=? AND lease_token=? AND lease_until>? AND active=1''',
          (state, retry, now, reason, row['channel_id'], claim['identity_hash'], claim['lease_token'], now)).rowcount
        if changed != 1:
            raise EpgError('auto_search_stale_claim')
        # Full bounded documents belong to the review packet/cache, not every
        # search audit. Preserve hashes, excerpts and check/review outcomes.
        audited_evidence = None if evidence is None else {**evidence, 'technicalChecks': [
            {k: v for k, v in check.items() if k not in {'visibleText', 'bodyReferenceSha256'}}
            for check in evidence.get('technicalChecks', [])]}
        diagnostic = _safe_transport_diagnostic(transport_diagnostic)
        queue._audit(conn, row, now, 'channel_auto_search_finished', {
            'stage': request['stage'], 'catalogueIdentity': json.loads(row['payload']),
            'requestedQuery': request['query'], 'searchEvidence': audited_evidence,
            'safeError': error, 'requiresManualAction': manual, 'nextRetryAt': retry,
            **({'transportDiagnostic': diagnostic} if diagnostic is not None else {}),
            'identityReviewed': bool(row['identity_evidence']),
            'identityAutomaticallyApproved': newly_reviewed, 'programmeSearchPerformed': request['stage'] != 'identity',
            'newMappings': 0, 'newGrants': 0, 'newProgrammeRows': 0, 'published': False})
        task = read_checkpoint(conn, FOLLOWUP)
        if (evidence is not None and not error and task.get('channelId') == row['channel_id']
                and task.get('identityHash') == row['identity_hash']
                and not task.get('completedAtUtc')
                and task.get('notBeforeUtc', now + 1) <= now < task.get('expiresAtUtc', 0)
                and (evidence.get('crossSearch') or {}).get('state') == 'checked'):
            conn.execute('UPDATE epg_checkpoints SET value=? WHERE name=?',
                         (queue.encoded({**task, 'completedAtUtc': now}), FOLLOWUP))
        if evidence is not None and request['stage'] != 'identity':
            index = phase(conn, row) + 1
            conn.execute('INSERT OR REPLACE INTO epg_research_search_progress VALUES(?,?,?)', (row['channel_id'], row['identity_hash'], index))
        if manual:
            conn.execute('INSERT OR REPLACE INTO epg_checkpoints VALUES(?,?)', (CONTROL, queue.encoded({
                'checkedAtUtc': now, 'safeError': error, 'requiresManualAction': True, 'retryAtUtc': retry})))
        conn.commit()
        return retry
    except BaseException:
        conn.rollback()
        raise


def run(conn, manifest, channels, paths, settings_factory, shared_database, *, max_channels=3,
        max_seconds=150, clock=time.time, monotonic=time.monotonic, transport=search.transport,
        reserve=search.reserve_shared_budget, checker=search.check_candidate, reload_targets=None, source_directory=None,
        route_directory_checker=None, route_directory_due=None, cross_index=None, domestic_index=None,
        regional_rotation=False, official_directory=False):
    if type(max_channels) is not int or not 1 <= max_channels <= 5 or not 60 <= max_seconds <= 180:
        raise EpgError('auto_search_invalid_batch_limit')
    if (not isinstance(channels, list) or len(channels) > 10000
            or len({c['id'] for c in channels}) != len(channels)):
        raise EpgError('invalid_research_catalog')
    migrate(conn)
    now, started = int(clock()), monotonic()
    result = {'schemaVersion': 1, 'stage': 'channel_first_automatic_search', 'checkedAtUtc': now,
        'catalogVersion': manifest['version'], 'catalogChannels': len(channels), 'state': 'idle',
        'networkSearchExecutorImplemented': True, 'identityAutomaticallyApproved': False,
        'legacyCountryProviderDiscoveryEnabled': False, 'aiRequestsAttempted': 0,
        'sourceCheckAttempts': 0, 'sourceBodiesRead': 0, 'programmeResponsesRead': 0,
        'claimedChannels': 0, 'processedChannels': [], 'newMappings': 0,
        'identityReviewExecutorImplemented': True, 'identitiesConfirmedThisRun': 0,
        'identityEvidencePacketsStaged': 0, 'sourceValidationHandoffs': 0,
        'newGrants': 0, 'newProgrammeRows': 0, 'published': False}
    if source_directory is not None:
        result['_roundDirectory'] = str(source_directory)
    result['lockedMappingRecovery'] = recovery.sync(conn, manifest, channels, paths, now)
    by_id, protected = sync_known(conn, manifest, channels, paths, now)
    known_ids = {r[0] for r in conn.execute('SELECT channel_id FROM epg_channel_research_jobs')}
    result['catalogScope'] = {'catalogChannels': len(channels),
        'reviewedMappingsProtected': len(protected),
        'researchQueuedChannels': len((set(by_id) & known_ids) - protected),
        'notYetAdmittedChannels': len(set(by_id) - known_ids - protected),
        'pendingStates': {r[0]: r[1] for r in conn.execute(
            'SELECT state,count(*) FROM epg_channel_research_jobs WHERE active=1 GROUP BY state')},
        'policy': 'all_public_catalog_channels; country_rotation; alternate_new_and_due; no_daily_request_cap'}
    result['publisherIdentityRecovery'] = review.recover_publisher_packets(conn, now, protected)
    result['cachedIdentityEvidenceRecovery'] = review.recover_one_cached_identity(conn, now, protected)
    result['identityEvidencePacketsStaged'] += result['cachedIdentityEvidenceRecovery']['recoveredChannels']
    # Public source checks need no AI request and must not stop just because
    # the shared model admission window is full.
    if source_directory is not None:
        result['sourceValidation'] = review.validate_one_source(conn, source_directory, now,
            preferred_ids=recovery.eligible_ids(conn, now))
        for key in ('newMappings', 'newGrants'):
            result[key] += result['sourceValidation'].get(key, 0)
    # Opt-in exact-route metadata is separate from model admission. It only
    # observes the selected target and cannot grant identity or EPG rights.
    pause = read_checkpoint(conn, CONTROL)
    policy = read_checkpoint(conn, 'search_admission_policy_v2')
    if not policy and pause.get('safeError') == 'search_budget_deferred' and not pause.get('requiresManualAction'):
        pause = {**pause, 'retryAtUtc': 0, 'dailyCapRemoved': True}
        with conn:
            conn.execute('INSERT OR REPLACE INTO epg_checkpoints VALUES(?,?)', (CONTROL, queue.encoded(pause)))
    if not policy:
        with conn:
            conn.execute('INSERT OR REPLACE INTO epg_checkpoints VALUES(?,?)',
                ('search_admission_policy_v2', queue.encoded({'installedAtUtc': now, 'dailyLimit': None, 'hourlyLimit': 60})))
    metadata_requests = 0
    if route_directory_checker is not None and not pause.get('requiresManualAction'):
        checked_targets = route_directory_due(conn, now, channels, paths) if route_directory_due is not None else set()
        selected = choose(conn, manifest, channels, paths, protected_ids(conn, now), now, checked_targets,
                          regional_rotation=regional_rotation)
        if selected is not None:
            cid = selected['channel_id']
            result['routeDirectoryIdentity'] = {'channelId': cid, 'name': by_id[cid]['name'],
                **route_directory_checker(conn, selected, by_id[cid], paths[cid], now)}
            metadata_requests = int(bool(result['routeDirectoryIdentity'].get('networkRequests')))
    result['routeDirectoryEvidence'] = review.attach_one_directory_observation(conn, now, protected_ids(conn, now)) if max_channels > metadata_requests else {'state': 'batch_budget_deferred', 'attachedChannels': 0}
    if pause.get('requiresManualAction') or pause.get('retryAtUtc', 0) > now:
        return save_checkpoint(conn, {**result,
            'state': 'waiting_manual_action' if pause.get('requiresManualAction') else 'waiting_shared_admission',
            'requiresManualAction': pause.get('requiresManualAction', False),
            'safeError': pause.get('safeError'), 'admissionRetryAtUtc': pause.get('retryAtUtc'),
            'upstreamHttpStatus': pause.get('upstreamHttpStatus'),
            'pausedSinceUtc': pause.get('pausedSinceUtc'),
            'nextRetryAtUtc': pause.get('retryAtUtc')})
    handled = set()
    playback_slot_used = False
    for _ in range(max_channels - metadata_requests - result['routeDirectoryEvidence']['attachedChannels']):
        # Reserve enough wall time for a 45s API request and two bounded checks.
        if monotonic() - started > max_seconds - 60:
            break
        now = int(clock())
        # Pending checked evidence is reviewed before spending more quota on
        # web search. This local stage preserves each channel's network floor.
        recovering = recovery.eligible_ids(conn, now)
        followup = due_followup(conn, protected_ids(conn, now), now, handled)
        if followup is not None and followup['channel_id'] not in by_id:
            followup = None
        task = review.pending(conn, now, preferred_ids=recovering)
        if followup is not None:
            # The explicit one-shot target uses at most one normal claim per
            # batch. Leave the other slots to the ordinary rotation.
            task = None
        due_recovery = any(r[0] in recovering and r[0] not in handled for r in conn.execute(
            'SELECT channel_id FROM epg_channel_research_jobs WHERE active=1 AND next_retry<=? AND lease_until<=?', (now, now)))
        requested = None
        if followup is None and not due_recovery and not playback_slot_used:
            requested = playback_demand.select(source_directory, conn, manifest, by_id, paths,
                                               protected_ids(conn, now), handled, now)
            if requested is not None:
                playback_slot_used = True
                task = None
        if due_recovery and task is not None and task['channel_id'] not in recovering:
            task = None
        if task is not None and task['channel_id'] not in handled:
            cid = task['channel_id']
            result.update(selectedChannelId=cid, selectedChannelName=by_id[cid]['name'],
                          selectedCategoryPath=paths[cid], identityReviewed=False)
            try:
                settings = settings_factory()
                search.validate_settings(settings)
                claim = review.claim_review(conn, task, now, protected_ids(conn, now),
                    admit=lambda: reserve(shared_database, now))
            except search.SearchDeferred as exc:
                control(conn, now, exc.code, exc.retry_at, exc.requires_manual_action, getattr(exc, 'upstream_status', None))
                result.update(state='waiting_shared_admission', safeError=exc.code, nextRetryAtUtc=exc.retry_at)
                break
            except (OSError, ValueError, KeyError, TypeError):
                control(conn, now, 'auto_search_configuration_review_required', manual=True)
                result.update(state='waiting_manual_action', safeError='auto_search_configuration_review_required', requiresManualAction=True)
                break
            if claim is None:
                continue
            handled.add(cid)
            result['claimedChannels'] += 1
            result['aiRequestsAttempted'] += 1
            response, error, retry = None, None, None
            try:
                response = transport(settings, review.review_request(json.loads(task['packet']), settings['model']))
                if reload_targets is not None:
                    fresh_manifest, fresh_channels, fresh_paths = reload_targets()
                    recovery.sync(conn, fresh_manifest, fresh_channels, fresh_paths, int(clock()))
                    sync_known(conn, fresh_manifest, fresh_channels, fresh_paths, int(clock()))
                if cid in protected_ids(conn, int(clock())):
                    raise EpgError('auto_search_protected_mapping')
                item = review.finish_review(conn, claim, task, response, int(clock()))
            except search.SearchDeferred as exc:
                error, retry = exc.code, exc.retry_at
                control(conn, int(clock()), error, retry, exc.requires_manual_action, getattr(exc, 'upstream_status', None))
                item = review.finish_review(conn, claim, task, None, int(clock()), error=error, retry_at=retry)
            except (OSError, ValueError, KeyError, TypeError):
                try:
                    item = review.finish_review(conn, claim, task, None, int(clock()),
                        error='identity_review_evidence_rejected', retry_at=int(clock()) + 21600)
                except EpgError:
                    item = {'channelId': cid, 'stage': 'identity_review', 'state': 'stale_result_rejected',
                            'identityReviewed': False, 'safeError': 'auto_search_stale_claim'}
            # Evidence review checks saved pages without sending a search query.
            item['claimRecorded'] = True
            item['queryObservation'] = {'state': 'not_sent', 'identityHash': claim['identity_hash']}
            result['processedChannels'].append(item)
            result['identitiesConfirmedThisRun'] += int(item['identityReviewed'])
            result.update(state='progressed', nextRetryAtUtc=item.get('nextRetryAtUtc'))
            if error:
                break
            continue
        row = followup or requested or choose(
            conn, manifest, channels, paths, protected_ids(conn, now), now, handled,
            regional_rotation=regional_rotation)
        if row is None:
            break
        cid = row['channel_id']
        channel = by_id[cid]
        handled.add(cid)
        if target_hash(channel, paths[cid]) != row['identity_hash']:
            raise EpgError('auto_search_target_changed')
        try:
            facts = json.loads(row['identity_evidence']) if row['identity_evidence'] else None
            request = search.plan(channel, paths[cid], facts, row['attempts'], phase(conn, row), review.search_hint(conn, row, now))
        except (ValueError, KeyError, TypeError):
            claim = claim_target(conn, row, now)
            if claim is not None:
                retry = finish(conn, claim, {'stage': 'identity', 'query': ''}, None, now,
                               error='auto_search_identity_evidence_requires_review', retry_at=now + 86400)
                result['processedChannels'].append({'channelId': cid, 'name': channel['name'],
                    'state': 'invalid_identity_parked', 'auditRecorded': True, 'nextRetryAtUtc': retry,
                    'claimRecorded': True, 'queryObservation': {'state': 'not_sent'}})
            continue
        result.update(selectedChannelId=cid, selectedChannelName=channel['name'],
                      selectedCategoryPath=paths[cid], identityReviewed=bool(facts))
        urls = []
        if official_directory:
            from epg_official_directory import schedule_urls
            urls = [url for url in schedule_urls(request, now) if search.candidate_allowed(
                url, request['domains'], request['stage'], request=request)]
        try:
            if urls:
                claim = claim_target(conn, row, now)
            else:
                settings = settings_factory()
                search.validate_settings(settings)
                request['body']['model'] = settings['model']
                claim = claim_target(conn, row, now, admit=lambda: reserve(shared_database, now))
        except search.SearchDeferred as exc:
            control(conn, now, exc.code, exc.retry_at, exc.requires_manual_action, getattr(exc, 'upstream_status', None))
            result.update(state='waiting_shared_admission', safeError=exc.code, nextRetryAtUtc=exc.retry_at)
            break
        except (OSError, ValueError, KeyError, TypeError):
            control(conn, now, 'auto_search_configuration_review_required', manual=True)
            result.update(state='waiting_manual_action', safeError='auto_search_configuration_review_required', requiresManualAction=True)
            break
        if claim is None:
            continue
        result['claimedChannels'] += 1
        query_observation = {'state': 'not_sent' if urls else 'unknown'}

        def observe_http(dispatched, received):
            query_observation.update(state='http_response', dispatchedAtUtc=dispatched,
                                     responseAtUtc=received)

        evidence, error, retry, manual = None, None, None, False
        global_wait, upstream_status = False, None
        transport_diagnostic = None
        try:
            if urls:
                from epg_official_directory import add_candidates
                evidence = {'candidates': [], 'published': False}
                add_candidates(request, evidence, urls, int(clock()))
            else:
                result['aiRequestsAttempted'] += 1
                if transport is search.transport:
                    response = transport(settings, request['body'], observe_http=observe_http, clock=clock)
                else:
                    response = transport(settings, request['body'])
                evidence = search.decode(response, request, int(clock()))
            if cross_index is not None or domestic_index is not None:
                from epg_cross_search import BRAVE_QUOTA_STATES, DEEPSEEK_TIMEOUT_SECONDS, augment
                query = request['independentQuery']
                index_now = int(clock())
                state, hits = check_cross_index(conn, 'brave_index_backoff', cross_index, query, index_now)
                brave_state, engine = state, 'brave_web'
                if (domestic_index is not None and brave_state in BRAVE_QUOTA_STATES
                        and request['catalogueContext']['countryCode'] == 'CN'):
                    engine = 'deepseek_web'
                    index_now = int(clock())
                    if monotonic() - started > max_seconds - DEEPSEEK_TIMEOUT_SECONDS - 15:
                        state, hits = 'time_budget_deferred', []
                    else:
                        state, hits = check_cross_index(
                            conn, 'deepseek_index_backoff', domestic_index, query, index_now)
                augment(request, evidence, index_now, index=lambda _: (state, hits), search_engine=engine)
                if engine == 'deepseek_web':
                    evidence['crossSearch']['fallbackReason'] = brave_state
            evidence['technicalChecks'] = checked_candidates(conn, evidence, request, int(clock()), checker)
            result['sourceCheckAttempts'] += sum(not check.get('cacheReused', False) for check in evidence['technicalChecks'])
            bodies = sum(check.get('bodyBytes',0)>0 and not check.get('cacheReused',False)
                         for check in evidence['technicalChecks'])
            result['sourceBodiesRead'] += bodies
            result['programmeResponsesRead'] += bodies if request['stage'] != 'identity' else 0
        except search.SearchDeferred as exc:
            error, retry, manual = exc.code, exc.retry_at, exc.requires_manual_action
            upstream_status = getattr(exc, 'upstream_status', None)
            if error == 'identity_search_transport_unavailable':
                transport_diagnostic = _safe_transport_diagnostic(
                    getattr(exc, 'transport_diagnostic', None))
            retry = now + 7 * 86400 if manual else retry
            global_wait = (manual or 'rate_limit' in error or 'protocol' in error
                           or error == 'identity_search_upstream_unavailable')
        except (OSError, TimeoutError):
            error, retry = 'auto_search_transport_unavailable', now + 3600
        except (ValueError, TypeError, KeyError):
            error, retry = 'auto_search_response_requires_review', now + 21600
        # Re-read the actual immutable catalogue before accepting a result.
        # In-flight route/category drift never inherits the old review.
        if reload_targets is not None:
            fresh_manifest, fresh_channels, fresh_paths = reload_targets()
            recovery.sync(conn, fresh_manifest, fresh_channels, fresh_paths, int(clock()))
            sync_known(conn, fresh_manifest, fresh_channels, fresh_paths, int(clock()))
        try:
            if cid in protected_ids(conn, int(clock())):
                raise EpgError('auto_search_protected_mapping')
            if evidence is not None:
                if request['stage'] == 'identity':
                    staged = review.stage_identity(conn, claim, request, evidence, int(clock()))
                    result['identityEvidencePacketsStaged'] += int(staged is not None)
                    evidence['identityReviewPacketStaged'] = staged is not None
                    evidence['identityReviewReady'] = bool(staged)
                    if staged and evidence.get('identityReviewProposal') is not None:
                        task = conn.execute('SELECT * FROM epg_research_evidence_reviews WHERE channel_id=? AND identity_hash=?',
                                            (cid, claim['identity_hash'])).fetchone()
                        proposal = {'status': 'completed', 'output': [{'type': 'message', 'content': [
                            {'type': 'output_text', 'text': queue.encoded(evidence['identityReviewProposal'])}]}]}
                        try:
                            outcome = review.finish_review(conn, claim, task, proposal, int(clock()), keep_claim=True)
                            result['identitiesConfirmedThisRun'] += int(outcome['identityReviewed'])
                            evidence['sameRequestIdentityReview'] = outcome['state']
                        except (ValueError, KeyError, TypeError):
                            evidence['sameRequestIdentityReview'] = 'checked_page_evidence_incomplete'
                else:
                    handoffs = review.handoff_sources(conn, claim, request, evidence, int(clock()))
                    result['sourceValidationHandoffs'] += len(handoffs)
                    evidence['sourceValidationHandoffs'] = handoffs
            next_retry = finish(conn, claim, request, evidence, int(clock()), error=error, retry_at=retry, manual=manual,
                                transport_diagnostic=transport_diagnostic)
            identity_reviewed = bool(conn.execute('SELECT identity_evidence FROM epg_channel_research_jobs WHERE channel_id=?', (cid,)).fetchone()[0])
            item = {'channelId': cid, 'name': channel['name'], 'stage': request['stage'],
                    'identityReviewed': identity_reviewed, 'safeError': error,
                    'state': 'identity_pending_backoff' if not identity_reviewed else 'source_validation_pending_backoff',
                    'nextRetryAtUtc': next_retry, 'auditRecorded': True,
                    'searchEvidenceAccepted': evidence is not None,
                    'crossSearch': evidence.get('crossSearch') if evidence else None,
                    'officialScheduleDirectoryLeads': evidence.get('officialScheduleDirectoryLeads', 0) if evidence else 0,
                    'candidateCount': len(evidence['candidates']) if evidence else 0,
                    'technicalCheckCount': len(evidence.get('technicalChecks', [])) if evidence else 0}
        except EpgError:
            item = {'channelId': cid, 'name': channel['name'], 'state': 'stale_result_rejected',
                    'safeError': 'auto_search_stale_claim', 'auditRecorded': False}
        if query_observation['state'] == 'http_response':
            query_observation.update(
                state='valid' if error is None and item.get('searchEvidenceAccepted') else 'failed',
                finishedAtUtc=int(clock()), sourceSearch=request['stage'] != 'identity',
            )
        item['claimRecorded'] = True
        query_observation['identityHash'] = claim['identity_hash']
        item['queryObservation'] = query_observation
        if transport_diagnostic is not None:
            item['transportDiagnostic'] = transport_diagnostic
        result['processedChannels'].append(item)
        # Keep playback priority through identity and validation backoff.
        # The selector excludes protected mappings and expires stale hints.
        result.update(state='progressed', nextRetryAtUtc=item.get('nextRetryAtUtc'))
        if global_wait:
            control(conn, int(clock()), error, retry, manual, upstream_status)
            result.update(state='waiting_manual_action' if manual else 'waiting_upstream', safeError=error,
                          requiresManualAction=manual, admissionRetryAtUtc=retry,
                          upstreamHttpStatus=upstream_status)
            break
    result.update(activeJobs=conn.execute('SELECT count(*) FROM epg_channel_research_jobs WHERE active=1').fetchone()[0],
                  finishedAtUtc=int(clock()))
    result['identityAutomaticallyApproved'] = bool(result['identitiesConfirmedThisRun'])
    return save_checkpoint(conn, result)


def main():
    from catalog_inventory import DATA
    from server_worker import config
    from server_jobs import database as shared_database
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--data-dir', type=Path, default=Path(DATA))
    parser.add_argument('--max-channels', type=int, default=3)
    parser.add_argument('--exact-route-identity', action='store_true',
                        help='Check one selected radio route in the bounded public metadata directory')
    args = parser.parse_args()
    directory = args.data_dir / 'epg'
    with (directory / 'auto-search.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print(json.dumps({'state': 'already_running', 'aiRequestsAttempted': 0}))
            return
        conn = database(directory)
        # Bound contention without making brief publisher writes lose the
        # search batch and its independent health receipt after just one second.
        conn.execute('PRAGMA busy_timeout='+str(SQLITE_BUSY_WAIT_MS))
        try:
            manifest, channels, paths = load_targets(args.data_dir)
            observation = None
            try:
                from epg_rotation_observation import start as observation_start
                observation = observation_start(conn, directory, manifest, int(time.time()), channels=channels, paths=paths)
            except (ImportError, OSError, ValueError, KeyError, TypeError, sqlite3.Error):
                pass
            directory_checker = None
            directory_due = None
            if args.exact_route_identity:
                import epg_route_directory
                directory_due = epg_route_directory.recent_target_ids
                def directory_checker(conn, row, channel, path, now):
                    def current_identity():
                        _, current_channels, current_paths = load_targets(args.data_dir)
                        current = next((c for c in current_channels if c['id'] == channel['id']), None)
                        return target_hash(current, current_paths[current['id']]) if current else None
                    return epg_route_directory.check_selected(conn, row, channel, path, now,
                        reload_selected=current_identity)
            result = run(conn, manifest, channels, paths, config, shared_database,
                max_channels=args.max_channels, reload_targets=lambda: load_targets(args.data_dir), source_directory=directory,
                route_directory_checker=directory_checker, route_directory_due=directory_due,
                official_directory=True, regional_rotation=True)
            try:
                from epg_rotation_observation import finish as observation_finish
                observation_finish(conn, directory, observation, result, int(time.time()))
                result['observationRotationId'] = observation
            except (ImportError, OSError, ValueError, KeyError, TypeError, sqlite3.Error) as exc:
                result['observationErrorType'] = type(exc).__name__
            result['executionHealth'] = execution_receipt(conn, int(time.time()), result=result)
            print(json.dumps(result, ensure_ascii=False))
        except (OSError, ValueError, KeyError, TypeError, sqlite3.Error) as exc:
            print(json.dumps(execution_receipt(conn, int(time.time()), error=exc)))
        finally:
            conn.close()


if __name__ == '__main__':
    main()
