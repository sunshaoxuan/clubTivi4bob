"""Installed market guard compatibility through actual inventory transactions."""
import hashlib
import importlib.util
import sqlite3
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).parents[1]))
import catalog_inventory as inventory

URL = 'https://media.example.org/qa.m3u8'
DIGEST = hashlib.sha256(URL.encode()).hexdigest()
EVENT = {'id': 'a' * 32, 'kind': 'classify', 'url': URL,
         'group': 'International / UK', 'baseRevision': 0}


def seed(folder):
    inventory.ingest([dict(name='QA', url=URL, group='Original', source='fixture',
                           blocked=False)], 'fixture', folder)


def stored(folder):
    with sqlite3.connect(folder / 'channel_inventory.sqlite3') as conn:
        return conn.execute('SELECT group_name,revision FROM routes').fetchone(), conn.execute(
            'SELECT count(*) FROM sync_receipts').fetchone()[0]


def absent(monkeypatch):
    original = inventory.importlib.import_module
    def load(name):
        if name == 'market_review_hold':
            raise ModuleNotFoundError(name=name)
        return original(name)
    monkeypatch.setattr(inventory.importlib, 'import_module', load)


def test_absent_module_allows_standalone_fixture(tmp_path, monkeypatch):
    absent(monkeypatch)
    seed(tmp_path)
    assert inventory.ingest_events([EVENT], 'fixture', tmp_path)['receipts'][0]['status'] == 'applied'


def test_absent_module_with_existing_holds_fails_closed(tmp_path, monkeypatch):
    absent(monkeypatch)
    seed(tmp_path)
    with sqlite3.connect(tmp_path / 'channel_inventory.sqlite3') as conn:
        conn.execute('CREATE TABLE catalog_market_review_holds(id TEXT)')
    with pytest.raises(RuntimeError, match='guard unavailable'):
        inventory.ingest_events([EVENT], 'fixture', tmp_path)
    assert stored(tmp_path) == (('Original', 0), 0)


def test_internal_missing_dependency_is_not_optional(tmp_path, monkeypatch):
    def broken(name):
        raise ModuleNotFoundError(name='installed_guard_dependency')
    monkeypatch.setattr(inventory.importlib, 'import_module', broken)
    with pytest.raises(RuntimeError, match='dependency unavailable'):
        with inventory.database(tmp_path):
            pytest.fail('caller must not be reached')


def test_refresh_commits_before_explicit_caller_transaction(tmp_path, monkeypatch):
    def refresh(conn, directory):
        conn.execute('CREATE TABLE qa_guard(value TEXT)')
        conn.execute("INSERT INTO qa_guard VALUES ('refreshed')")
    monkeypatch.setitem(sys.modules, 'market_review_hold', SimpleNamespace(refresh_holds=refresh))
    with inventory.database(tmp_path) as conn:
        assert not conn.in_transaction
        conn.execute('BEGIN IMMEDIATE')
        with sqlite3.connect(tmp_path / 'channel_inventory.sqlite3') as other:
            assert other.execute('SELECT value FROM qa_guard').fetchone()[0] == 'refreshed'


@pytest.mark.parametrize('error', [ValueError, TypeError, RuntimeError])
def test_refresh_failure_never_enters_caller(tmp_path, monkeypatch, error):
    def broken(*args):
        raise error('synthetic guard error')
    monkeypatch.setitem(sys.modules, 'market_review_hold', SimpleNamespace(refresh_holds=broken))
    with pytest.raises(RuntimeError, match='guard failed'):
        with inventory.database(tmp_path):
            pytest.fail('caller must not be reached')


@pytest.mark.parametrize('error', [ValueError, TypeError, RuntimeError])
def test_manual_guard_failure_rolls_back_event_and_audit(tmp_path, monkeypatch, error):
    absent(monkeypatch)
    seed(tmp_path)
    monkeypatch.undo()
    def override(conn, *args):
        conn.execute('CREATE TABLE IF NOT EXISTS qa_audit(id TEXT)')
        conn.execute("INSERT INTO qa_audit VALUES ('attempted')")
        raise error('synthetic guard error')
    monkeypatch.setitem(sys.modules, 'market_review_hold', SimpleNamespace(
        refresh_holds=lambda *a: None, manual_category_override=override))
    with pytest.raises(RuntimeError, match='guard failed'):
        inventory.ingest_events([EVENT], 'fixture', tmp_path)
    assert stored(tmp_path) == (('Original', 0), 0)


def test_manual_override_same_transaction_and_duplicate_receipt(tmp_path, monkeypatch):
    absent(monkeypatch)
    seed(tmp_path)
    monkeypatch.undo()
    calls = []
    def refresh(conn, directory):
        conn.execute('CREATE TABLE IF NOT EXISTS qa_audit(digest TEXT,event TEXT)')
    def override(conn, digest, group, event):
        assert conn.in_transaction
        assert conn.execute('SELECT group_name FROM routes WHERE digest=?', (digest,)).fetchone()[0] == 'Original'
        conn.execute('INSERT INTO qa_audit VALUES (?,?)', (digest, event))
        calls.append(event)
    monkeypatch.setitem(sys.modules, 'market_review_hold', SimpleNamespace(
        refresh_holds=refresh, manual_category_override=override))
    first = inventory.ingest_events([EVENT], 'fixture', tmp_path)
    assert first['receipts'][0]['status'] == 'applied'
    assert inventory.ingest_events([EVENT], 'fixture', tmp_path) == first
    assert calls == [EVENT['id']]
    assert stored(tmp_path) == ((EVENT['group'], 1), 1)
    with sqlite3.connect(tmp_path / 'channel_inventory.sqlite3') as conn:
        assert conn.execute('SELECT * FROM qa_audit').fetchall() == [(DIGEST, EVENT['id'])]


def test_existing_real_guard_module_runs_on_fixture(tmp_path, monkeypatch):
    path = Path(__file__).parents[2] / 'production/catalog/market_review_hold.py'
    spec = importlib.util.spec_from_file_location('qa_real_market_guard', path)
    guard = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(guard)
    monkeypatch.setitem(sys.modules, 'market_review_hold', guard)
    seed(tmp_path)
    assert inventory.ingest_events([EVENT], 'fixture', tmp_path)['receipts'][0]['status'] == 'applied'


def test_real_hold_and_manual_classify_audit_are_atomic(tmp_path, monkeypatch):
    import json
    path = Path(__file__).parents[2] / 'production/catalog/market_review_hold.py'
    spec = importlib.util.spec_from_file_location('qa_real_hold', path)
    guard = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(guard)
    monkeypatch.setitem(sys.modules, 'market_review_hold', guard)
    seed(tmp_path)
    metadata = dict(id='qa', name='QA', epgId=None, countryCode='US', regionCode=None)
    with inventory.database(tmp_path) as conn:
        conn.execute('CREATE TABLE catalog_channels(id TEXT PRIMARY KEY,metadata TEXT,group_name TEXT,profile TEXT)')
        conn.execute('CREATE TABLE catalog_channel_routes(digest TEXT PRIMARY KEY,channel_id TEXT,state TEXT)')
        conn.execute('INSERT INTO catalog_channels VALUES (?,?,?,?)',
                     ('qa', json.dumps(metadata), 'Original', json.dumps({'country': 'US'})))
        conn.execute('INSERT INTO catalog_channel_routes VALUES (?,?,?)', (DIGEST, 'qa', 'matched'))
    (tmp_path / 'broadcast-market-review-queue.json').write_text(json.dumps({
        'reviewFindings': [dict(channelId='qa', name='QA', countryCode='US',
                                expectedIdentity=metadata, categoryPath=['Original'])]}))
    event = dict(EVENT, group='国际 / 英国 / 电影')
    assert inventory.ingest_events([event], 'fixture', tmp_path)['receipts'][0]['status'] == 'applied'
    with inventory.database(tmp_path) as conn:
        row = conn.execute('SELECT * FROM catalog_market_review_holds').fetchone()
        assert row['status'] == 'manual_override_pending_evidence'
        assert row['manual_event_id'] == event['id']
        assert json.loads(row['frozen_metadata'])['countryCode'] == 'GB'
        assert conn.execute("SELECT count(*) FROM catalog_market_hold_events WHERE kind='explicit_manual_category'").fetchone()[0] == 1
        assert conn.execute('SELECT group_name FROM routes').fetchone()[0] == event['group']
        assert conn.execute('SELECT count(*) FROM catalog_market_verified_releases').fetchone()[0] == 0
