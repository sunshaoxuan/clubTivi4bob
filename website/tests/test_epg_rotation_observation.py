import hashlib
import json
import sqlite3
import sys
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).parents[1]))
import epg_rotation_observation as observation
import epg_research_rounds as rounds
import epg_catalog
import internal_epg_auth


def source():
    db = sqlite3.connect(':memory:')
    db.row_factory = sqlite3.Row
    db.execute('CREATE TABLE epg_channel_research_jobs(channel_id TEXT,identity_hash TEXT,'
               'payload TEXT,next_retry INTEGER,lease_until INTEGER,last_error TEXT,state TEXT,active INTEGER)')
    for cid, retry in [('due', 0), ('later', 200)]:
        db.execute('INSERT INTO epg_channel_research_jobs VALUES(?,?,?,?,?,?,?,?)',
                   (cid, 'hash-' + cid, json.dumps({'name': 'Fixture', 'countryCode': 'CN'}),
                    retry, 0, None, 'pending_identity', 1))
    return db


def snapshot(ids):
    return {'publishedIds': ids, 'coverage': {'publishedSnapshotVerifiedLocally': True,
                                            'publishedCurrentAndFutureChannels': len(ids)}}


def test_natural_batches_stay_open_until_due_ids_accounted(tmp_path, monkeypatch):
    db = source()
    monkeypatch.setattr(observation, 'cached_capture', lambda *_: snapshot(['existing']))
    before = list(db.iterdump())
    rotation = observation.start(db, tmp_path, {'version': 'v', 'channelCount': 9}, 100)
    observation.finish(db, tmp_path, rotation, {'checkedAtUtc': 100, 'catalogVersion': 'v',
                                               'processedChannels': []}, 110)
    result = observation.read(tmp_path / 'rotation-observation.sqlite3')
    assert result['state'] == 'open'
    assert result['groups']['mainland_other']['deferred'] == 1
    assert result['groups']['mainland_other']['unaccounted'] == 1
    assert 'elapsedSeconds' not in result
    assert observation.start(db, tmp_path, {'version': 'changed'}, 120) == rotation
    with db:
        db.execute("UPDATE epg_channel_research_jobs SET next_retry=300,last_error='identity_missing' WHERE channel_id='due'")
    monkeypatch.setattr(observation, 'cached_capture', lambda *_: snapshot(['existing', 'added']))
    batch = {'checkedAtUtc': 120, 'catalogVersion': 'v',
             'processedChannels': [{'channelId': 'due','state': 'identity_pending_backoff',
                                    'auditRecorded': True, 'nextRetryAtUtc': 300}]}
    observation.finish(db, tmp_path, rotation, batch, 130)
    observation.finish(db, tmp_path, rotation, batch, 130)
    result = observation.read(tmp_path / 'rotation-observation.sqlite3')
    assert result['state'] == 'accounted' and result['elapsedSeconds'] == 30
    assert result['groups']['mainland_other']['uniqueAttempted'] == 1
    assert result['addedPublishedChannelIds'] == ['added']
    assert result['searchCompletion']['unknownAttempts'] == 1
    assert result['searchCompletion']['attempted'] == 0
    assert result['searchCompletion']['coverageComplete'] is False
    assert result['searchCompletion']['timingComplete'] is False
    assert not any(key.startswith(('wallClock', 'querySpan')) for key in result['searchCompletion'])
    assert result['batchCount'] == 2
    assert len(result['latestBatches']) == 2
    assert result['latestBatches'][0]['attemptedIds'] == ['due']
    # Only the explicit simulated worker mutation changed its DB.
    assert list(db.iterdump()) != before


def test_global_admission_deferral_is_explicit_and_does_not_count_as_attempt(tmp_path, monkeypatch):
    db = source()
    before = list(db.iterdump())
    monkeypatch.setattr(observation, 'cached_capture', lambda *_: snapshot([]))
    rotation = observation.start(db, tmp_path, {'version': 'v'}, 100)
    observation.finish(db, tmp_path, rotation, {'checkedAtUtc': 100,
        'state': 'waiting_shared_admission', 'safeError': 'shared_rate_limit',
        'admissionRetryAtUtc': 300, 'processedChannels': []}, 110)
    result = observation.read(tmp_path / 'rotation-observation.sqlite3')
    assert result['state'] == 'accounted'
    assert result['groups']['mainland_other']['uniqueAttempted'] == 0
    assert result['groups']['mainland_other']['reasons'] == {'shared_rate_limit': 1, 'pending_identity': 1}
    assert result['latestBatches'][0]['globalPause'] == {
        'reason': 'shared_rate_limit', 'nextRetryAtUtc': 300}
    assert {r['channel_id']: r['retry'] for r in result['members']} == {'due': 300, 'later': 200}
    assert result['elapsedSecondsScope'] == 'accounting'
    evidence = result['searchCompletion']
    assert evidence['state'] == 'incomplete' and evidence['uncovered'] == evidence['deferred'] == 2
    assert evidence['attempted'] == 0 and 'wallClockElapsedSeconds' not in evidence and 'querySpanElapsedSeconds' not in evidence
    assert list(db.iterdump()) == before


def test_existing_signed_read_auth_and_anonymous_denial(tmp_path, monkeypatch):
    key = tmp_path / 'read.key'
    key.write_bytes(b'x' * 32)
    monkeypatch.setenv('BOBTV_INTERNAL_EPG_KEY', str(key))
    monkeypatch.setattr(epg_catalog, 'DATABASE', tmp_path / 'epg.sqlite3')
    app = FastAPI()
    app.include_router(epg_catalog.router)
    client = TestClient(app)
    url = 'https://bobtv.briconbric.com/api/v1/epg/observation'
    headers = internal_epg_auth.headers_for(url)
    response = client.get('/api/v1/epg/observation', headers=headers).json()
    assert response['state'] == 'not_started'
    assert response['sourceExecutionDiagnostic']['state'] == 'missing'
    assert 'sourceExecutionReadError' not in response
    assert not (tmp_path / 'rotation-observation.sqlite3').exists()
    assert client.get('/api/v1/epg/observation').status_code == 401
    assert not internal_epg_auth.authorized('POST', '/api/v1/epg/observation', headers)


def test_full_catalogue_freezes_unadmitted_ids_without_claiming_they_were_visited(tmp_path, monkeypatch):
    import types
    db = source()
    monkeypatch.setattr(observation, 'cached_capture', lambda *_: snapshot([]))
    helper = types.ModuleType('epg_auto_search_worker')
    helper.target_hash = lambda c, p: 'hash-' + c['id']
    monkeypatch.setitem(sys.modules, 'epg_auto_search_worker', helper)
    channels = [{'id': cid, 'name': 'Fixture', 'countryCode': 'CN'}
                for cid in ('due', 'later', 'unadmitted')]
    rotation = observation.start(db, tmp_path, {'version': 'v', 'channelCount': 3}, 100,
                                 channels=channels, paths={c['id']: [] for c in channels})
    observation.finish(db, tmp_path, rotation, {'checkedAtUtc': 100, 'processedChannels': []}, 110)
    result = observation.read(tmp_path / 'rotation-observation.sqlite3')
    assert result['scope']['frozenCatalogIds'] == 3
    assert result['groups']['mainland_other']['unaccounted'] == 2
    assert result['groups']['mainland_other']['uniqueAttempted'] == 0
    assert 'finishedAtUtc' not in result


def test_published_snapshot_capture_does_not_rebuild_private_payload(tmp_path, monkeypatch):
    import gzip
    import epg_store as store
    import epg_coverage as coverage
    db = sqlite3.connect(':memory:')
    payload = {'channels': [], 'programmes': []}
    raw = gzip.compress(json.dumps(payload).encode())
    digest = hashlib.sha256(raw).hexdigest()
    snapshots = tmp_path / 'public/snapshots'
    snapshots.mkdir(parents=True)
    (snapshots / (digest + '.json.gz')).write_bytes(raw)
    monkeypatch.setattr(store, 'active_manifest', lambda _: {'sha256': digest, 'version': 'verified'})
    def forbidden(*args, **kwargs):
        raise AssertionError('Private programme rebuilding must never run')
    monkeypatch.setattr(store, 'build_payload', forbidden)
    def published(conn, path, mappings, now, result):
        result.update(publishedSnapshotVerifiedLocally=True, publishedCurrentAndFutureChannels=0)
    monkeypatch.setattr(coverage, '_published', published)
    result = observation.cached_capture(db, tmp_path, 200)
    assert result['snapshotSha256'] == digest and result['publishedIds'] == []


def test_api_read_uses_one_snapshot_when_writer_commits_between_queries(tmp_path, monkeypatch):
    source_db = source()
    monkeypatch.setattr(observation, 'cached_capture', lambda *_: snapshot([]))
    rotation = observation.start(source_db, tmp_path, {'version': 'v'}, 100)
    path = tmp_path / 'rotation-observation.sqlite3'
    actual_connect = sqlite3.connect
    writer = actual_connect(path)
    writer.execute('PRAGMA journal_mode=WAL')
    with writer:
        writer.execute('UPDATE rotations SET started=started')
    committed = []
    def connect(*args, **kwargs):
        reader = actual_connect(*args, **kwargs)
        def trace(statement):
            if statement.startswith('SELECT * FROM members') and not committed:
                with writer:
                    writer.execute('UPDATE rotations SET finished=999 WHERE id=?', (rotation,))
                    writer.execute('UPDATE members SET attempts=7 WHERE rotation_id=?', (rotation,))
                committed.append(True)
        reader.set_trace_callback(trace)
        return reader
    monkeypatch.setattr(observation.sqlite3, 'connect', connect)
    result = observation.read(path)
    writer.close()
    assert committed
    assert result['state'] == 'open'
    assert result['groups']['mainland_other']['uniqueAttempted'] == 0


def test_snapshot_failure_keeps_real_attempts_and_deferrals_and_unknown_coverage(tmp_path, monkeypatch):
    db = source()
    monkeypatch.setattr(observation, 'cached_capture', lambda *_: snapshot(['existing']))
    rotation = observation.start(db, tmp_path, {'version': 'v'}, 100)
    with db:
        db.execute("UPDATE epg_channel_research_jobs SET next_retry=300 WHERE channel_id='due'")
    def unavailable(*args):
        raise ValueError('snapshot validation failed')
    monkeypatch.setattr(observation, 'cached_capture', unavailable)
    observation.finish(db, tmp_path, rotation, {'checkedAtUtc': 100,
        'processedChannels': [{'channelId': 'due', 'state': 'waiting_validation',
                              'auditRecorded': True, 'nextRetryAtUtc': 300}]}, 110)
    result = observation.read(tmp_path / 'rotation-observation.sqlite3')
    assert result['batchCount'] == 1
    assert result['groups']['mainland_other']['uniqueAttempted'] == 1
    assert result['groups']['mainland_other']['deferred'] == 2
    assert result['latestPublicCount'] is None
    assert result['addedPublishedChannelIds'] is None
    assert result['verificationErrorType'] == 'ValueError'
    assert result['latestVerifiedAtUtc'] is None
    assert result['state'] == 'open'
    assert 'finishedAtUtc' not in result


def test_source_execution_is_read_only_and_omits_unrelated_data(tmp_path):
    path = tmp_path / 'source.sqlite3'
    db = sqlite3.connect(path)
    db.execute('CREATE TABLE epg_checkpoints(name TEXT PRIMARY KEY,value TEXT)')
    db.execute('INSERT INTO epg_checkpoints VALUES(?,?)',
               ('channel_auto_search_last_execution', json.dumps({
                   'state': 'progressed', 'observationErrorType': 'OperationalError',
                   'unrelatedPrivateField': 'must-not-be-exposed'})))
    db.commit()
    before = path.read_bytes()
    assert observation.source_execution(path) == {
        'state': 'progressed', 'observationErrorType': 'OperationalError'}
    assert path.read_bytes() == before
    db.close()


def test_search_evidence_deduplicates_batches_and_resumes_after_accounting(tmp_path, monkeypatch):
    db = source()
    monkeypatch.setattr(observation, 'cached_capture', lambda *_: snapshot(['later']))
    rotation = observation.start(db, tmp_path, {'version': 'v'}, 100)
    path = tmp_path / 'rotation-observation.sqlite3'

    def item(state, dispatched=None, source_search=False):
        return {'channelId': 'due', 'claimRecorded': True, 'queryObservation': {
            'state': state, 'identityHash': 'hash-due', 'dispatchedAtUtc': dispatched,
            'responseAtUtc': dispatched + 1 if dispatched is not None else None,
            'finishedAtUtc': dispatched + 2 if dispatched is not None else None,
            'sourceSearch': source_search}}

    def finish(started, entry, version='v'):
        batch = {'catalogVersion': version, 'checkedAtUtc': started, 'processedChannels': [entry],
                 'state': 'waiting_upstream', 'safeError': 'fixture_retry', 'admissionRetryAtUtc': 300}
        observation.finish(db, tmp_path, rotation, batch, started + 10)
        observation.finish(db, tmp_path, rotation, batch, started + 10)
        return observation.read(path)

    early = finish(101, item('not_sent'))
    assert early['state'] == 'accounted'
    assert early['searchCompletion']['claimed'] == early['searchCompletion']['notSent'] == 1
    assert early['searchCompletion']['attempted'] == 0
    assert early['searchCompletion']['verifiedSkips'] == 1
    assert early['addedPublishedChannelIds'] == []
    assert observation.start(db, tmp_path, {'version': 'v'}, 120) == rotation

    failed = finish(121, item('failed', 122))['searchCompletion']
    assert failed['attempted'] == failed['failed'] == 1
    assert failed['state'] == 'incomplete' and 'wallClockElapsedSeconds' not in failed and 'querySpanElapsedSeconds' not in failed

    identity = finish(141, item('valid', 142))['searchCompletion']
    assert identity['validResponses'] == 1 and identity['state'] == 'incomplete'
    assert 'wallClockElapsedSeconds' not in identity and 'querySpanElapsedSeconds' not in identity

    assert observation.start(db, tmp_path, {'version': 'v2'}, 160) == rotation
    final = finish(161, item('valid', 162, source_search=True), version='v2')
    evidence = final['searchCompletion']
    assert evidence['state'] == 'complete'
    assert evidence['attempted'] == evidence['validResponses'] == evidence['verifiedSkips'] == 1
    assert evidence['evidenceByChannelId']['due']['http_attempts'] == 3
    assert evidence['coverageComplete'] is True and evidence['timingComplete'] is True
    assert evidence['wallClockStartedAtUtc'] == 100 and evidence['wallClockFinishedAtUtc'] == 164
    assert evidence['wallClockElapsedSeconds'] == 64
    assert evidence['querySpanStartedAtUtc'] == 122 and evidence['querySpanFinishedAtUtc'] == 164
    assert evidence['querySpanElapsedSeconds'] == 42
    assert final['batchCount'] == 4 and final['baselinePublicCount'] == final['latestPublicCount'] == 1

    with sqlite3.connect(path) as observer_db:
        versions = [json.loads(receipt)['catalogVersion'] for (receipt,) in observer_db.execute(
            'SELECT receipt FROM batches WHERE rotation_id=? ORDER BY started', (rotation,))]
        frozen = observer_db.execute('SELECT catalog_version FROM rotations WHERE id=?',
                                     (rotation,)).fetchone()
        identity = observer_db.execute('SELECT identity_hash FROM members WHERE rotation_id=? AND channel_id=?',
                                       (rotation, 'due')).fetchone()
    assert frozen == ('v',) and identity == ('hash-due',)
    assert versions == ['v', 'v', 'v', 'v2']

    # The claim hash alone cannot authorize evidence for a changed current job.
    db.execute("UPDATE epg_channel_research_jobs SET identity_hash='other' WHERE channel_id='due'")
    changed = finish(181, item('valid', 182, source_search=True), version='v2')['searchCompletion']
    assert changed['coverageComplete'] is False and changed['timingComplete'] is False
    assert changed['evidenceByChannelId']['due']['http_attempts'] == 3
    assert not any(key.startswith(('wallClock', 'querySpan')) for key in changed)

    # The current job hash alone cannot authorize evidence for another claim.
    db.execute("UPDATE epg_channel_research_jobs SET identity_hash='hash-due' WHERE channel_id='due'")
    wrong_claim = item('valid', 202, source_search=True)
    wrong_claim['queryObservation']['identityHash'] = 'other'
    uncertain = finish(201, wrong_claim, version='v2')['searchCompletion']
    assert uncertain['evidenceByChannelId']['due']['http_attempts'] == 3
    assert uncertain['unknownAttempts'] == 1
    assert uncertain['coverageComplete'] is True and uncertain['timingComplete'] is False
    assert not any(key.startswith(('wallClock', 'querySpan')) for key in uncertain)


def test_old_database_has_unknown_attempts_and_read_does_not_migrate(tmp_path, monkeypatch):
    db = source()
    monkeypatch.setattr(observation, 'cached_capture', lambda *_: snapshot([]))
    rotation = observation.start(db, tmp_path, {'version': 'v'}, 100)
    path = tmp_path / 'rotation-observation.sqlite3'
    with sqlite3.connect(path) as legacy:
        legacy.execute('DROP TABLE search_evidence')
        legacy.execute("UPDATE members SET attempts=2,outcome='deferred',retry=110 WHERE channel_id='due'")
        legacy.execute('UPDATE rotations SET finished=110 WHERE id=?', (rotation,))
    before = path.read_bytes()
    result = observation.read(path)
    assert path.read_bytes() == before
    assert result['searchCompletion']['unknownAttempts'] == 1
    assert result['searchCompletion']['attempted'] == 0
    assert result['searchCompletion']['coverageComplete'] is False
    assert result['searchCompletion']['timingComplete'] is False
    assert not any(key.startswith(('wallClock', 'querySpan')) for key in result['searchCompletion'])

    observation.finish(db, tmp_path, rotation, {
        'catalogVersion': 'v2', 'checkedAtUtc': 120, 'state': 'progressed',
        'processedChannels': [{'channelId': 'due', 'claimRecorded': True, 'queryObservation': {
            'state': 'valid', 'identityHash': 'hash-due', 'dispatchedAtUtc': 121,
            'responseAtUtc': 122, 'finishedAtUtc': 123, 'sourceSearch': True,
        }}],
    }, 124)
    continued = observation.read(path)['searchCompletion']
    assert continued['attempted'] == 1 and continued['unknownAttempts'] == 1
    assert continued['timingComplete'] is False
    assert not any(key.startswith(('wallClock', 'querySpan')) for key in continued)
