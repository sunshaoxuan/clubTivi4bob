"""Local-only diagnostics: real temporary SQLite and authenticated in-process HTTP."""
import json
from pathlib import Path
import sqlite3
import sys

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).parents[1]))
import epg_catalog
import epg_rotation_observation as observation
import internal_epg_auth

SECRET = 'synthetic-secret /private/fixture.sqlite sqlite:///fixture?token=private ENV=private'


def checkpoint(path, value, *, present=True):
    with sqlite3.connect(path) as db:
        db.execute('CREATE TABLE epg_checkpoints(name TEXT PRIMARY KEY,value TEXT)')
        if present:
            db.execute('INSERT INTO epg_checkpoints VALUES(?,?)',
                       ('channel_auto_search_last_execution', value))


def test_normal_read_and_missing_checkpoint_preserve_source_bytes(tmp_path):
    path = tmp_path / 'source.sqlite3'
    checkpoint(path, json.dumps({'state': 'progressed', 'claimedChannels': 2,
                                'privateContent': SECRET}))
    before = path.read_bytes()
    health, diagnostic = observation.source_execution_diagnostic(path)
    assert health == {'state': 'progressed', 'claimedChannels': 2}
    assert set(diagnostic) == {'state', 'checkedAtUtc', 'diagnosticVersion'}
    assert diagnostic['state'] == 'ok'
    assert diagnostic['diagnosticVersion'] == 'source-execution-v1'
    assert type(diagnostic['checkedAtUtc']) is int
    assert SECRET not in json.dumps([health, diagnostic])
    assert path.read_bytes() == before

    absent = tmp_path / 'empty.sqlite3'
    checkpoint(absent, None, present=False)
    before = absent.read_bytes()
    assert observation.source_execution_diagnostic(absent)[1]['state'] == 'missing'
    assert absent.read_bytes() == before
    missing = tmp_path / 'absent.sqlite3'
    assert observation.source_execution_diagnostic(missing)[1]['state'] == 'missing'
    assert not missing.exists()


@pytest.mark.parametrize('value', ['{invalid-json', '42', 'null', '[]', '"state"', None])
def test_invalid_checkpoint_is_read_failure_without_payload(tmp_path, value):
    path = tmp_path / 'source.sqlite3'
    checkpoint(path, value)
    before = path.read_bytes()
    health, diagnostic = observation.source_execution_diagnostic(path)
    assert health is None
    assert diagnostic['state'] == 'read_failed'
    assert diagnostic['errorCategory'] == 'invalid_checkpoint'
    assert 'sqliteCode' not in diagnostic
    assert str(path) not in json.dumps(diagnostic)
    assert path.read_bytes() == before


@pytest.mark.parametrize('code,name,state', [
    (5, 'SQLITE_BUSY', 'temporarily_unavailable'),
    (261, 'SQLITE_BUSY', 'temporarily_unavailable'),
    (6, 'SQLITE_LOCKED', 'temporarily_unavailable'),
    (262, 'SQLITE_LOCKED', 'temporarily_unavailable'),
    (11, 'SQLITE_CORRUPT', 'read_failed'),
    (14, 'SQLITE_CANTOPEN', 'read_failed'),
    (1, 'SQLITE_ERROR', 'read_failed'),
    (None, 'SQLITE_UNKNOWN', 'read_failed'),
    (9999, 'SQLITE_UNKNOWN', 'read_failed'),
])
def test_sqlite_codes_are_bounded_and_unknown_is_not_guessed(monkeypatch, code, name, state):
    error = sqlite3.OperationalError(SECRET)
    if code is not None:
        error.sqlite_errorcode = code
    error.sqlite_errorname = SECRET
    calls = []

    def failed(path):
        calls.append(path)
        raise error

    monkeypatch.setattr(observation, 'source_execution', failed)
    health, diagnostic = observation.source_execution_diagnostic(Path('/synthetic/only'))
    assert health is None
    assert diagnostic['state'] == state
    assert diagnostic['errorCategory'] == 'sqlite'
    assert diagnostic['sqliteCode'] == name
    assert set(diagnostic) == {'state', 'checkedAtUtc', 'diagnosticVersion', 'errorCategory', 'sqliteCode'}
    assert len(calls) == 1  # Diagnostics must not retry.
    assert SECRET not in json.dumps(diagnostic)
    assert '/synthetic/only' not in json.dumps(diagnostic)


@pytest.mark.parametrize('error,category', [
    (PermissionError(SECRET), 'io'),
    (ValueError(SECRET), 'invalid_checkpoint'),
    (TypeError(SECRET), 'invalid_checkpoint'),
])
def test_non_sqlite_exceptions_export_categories_only(monkeypatch, error, category):
    def failed(_):
        raise error
    monkeypatch.setattr(observation, 'source_execution', failed)
    health, diagnostic = observation.source_execution_diagnostic(Path('/synthetic/only'))
    assert health is None
    assert diagnostic['state'] == 'read_failed'
    assert diagnostic['errorCategory'] == category
    assert set(diagnostic) == {'state', 'checkedAtUtc', 'diagnosticVersion', 'errorCategory'}
    assert SECRET not in json.dumps(diagnostic)


def test_real_sqlite_schema_error_is_safe(tmp_path):
    path = tmp_path / 'source.sqlite3'
    with sqlite3.connect(path) as db:
        db.execute('CREATE TABLE unrelated(value TEXT)')
    before = path.read_bytes()
    health, diagnostic = observation.source_execution_diagnostic(path)
    assert health is None
    assert diagnostic['state'] == 'read_failed'
    assert diagnostic['errorCategory'] == 'sqlite'
    assert diagnostic['sqliteCode'] in ('SQLITE_ERROR', 'SQLITE_UNKNOWN')
    assert path.read_bytes() == before


@pytest.mark.parametrize('state', ['ok', 'missing', 'temporarily_unavailable', 'read_failed'])
def test_http_keeps_ledger_auth_and_old_error_flag(monkeypatch, tmp_path, state):
    key = tmp_path / 'synthetic-read.key'
    key.write_bytes(b'x' * 32)
    monkeypatch.setenv('BOBTV_INTERNAL_EPG_KEY', str(key))
    baseline = {'state': 'open', 'batchCount': 96, 'latestPublicCount': 38,
                'verifiedPublishedIds': ['fixture-id']}
    monkeypatch.setattr(observation, 'read', lambda *_: dict(baseline))
    calls = []

    def optional_read(_):
        calls.append(1)
        if state == 'temporarily_unavailable':
            error = sqlite3.OperationalError(SECRET)
            error.sqlite_errorcode = 5
            raise error
        if state == 'read_failed':
            raise PermissionError(SECRET)
        return {'state': 'progressed'} if state == 'ok' else None

    def forbidden(*_, **__):
        raise AssertionError('A read request must not execute worker or publication stages')

    monkeypatch.setattr(observation, 'source_execution', optional_read)
    for name in ('start', 'finish', 'cached_capture'):
        monkeypatch.setattr(observation, name, forbidden)
    app = FastAPI()
    app.include_router(epg_catalog.router)
    client = TestClient(app)
    path = '/api/v1/epg/observation'
    assert client.get(path).status_code == 401
    assert calls == []
    headers = internal_epg_auth.headers_for('https://bobtv.briconbric.com' + path)
    response = client.get(path, headers=headers)
    assert response.status_code == 200
    payload = response.json()
    assert {k: payload[k] for k in baseline} == baseline
    assert payload['sourceExecutionDiagnostic']['state'] == state
    assert payload.get('sourceExecutionReadError', False) == (state in ('temporarily_unavailable', 'read_failed'))
    assert ('sourceExecution' in payload) == (state == 'ok')
    assert SECRET not in response.text
    assert len(calls) == 1
    assert not (tmp_path / 'rotation-observation.sqlite3').exists()
