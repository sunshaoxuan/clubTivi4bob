"""Run the actual worker twice with optional offline post-run observations."""
import copy
import hashlib
import json
from pathlib import Path
import socket
import sqlite3
import tempfile

import pytest

# Reuse the prior isolated probe's dependencies and fail-on-use optional HTML stub.
from epg_directory_admission_probe_test import worker, queue, channel, facts, NOW, PATH
from test_epg_auto_search import run, settings, response
from epg_official_directory import inspect_schedule
from epg_worker_observer import observe
from epg_rotation_ledger import ingest


def execute(enabled, output):
    conn = sqlite3.connect(':memory:')
    conn.row_factory = sqlite3.Row
    worker.migrate(conn)
    conn.execute('CREATE TABLE epg_mapping_approvals(channel_id TEXT PRIMARY KEY,revoked INTEGER)')
    channels = [channel(identity='sample-first', name='CCTV-5'),
                channel(identity='sample-second', name='北京卫视')]
    for target in channels:
        queue.enqueue(conn, target, 'fixture-v1', PATH, NOW)
    for target in channels:
        claim = queue.claim_one(conn, NOW)
        identity = {**facts(), 'fullName': target['name'],
                    'evidenceUrls': ['https://api.cntv.cn/fixture-identity']}
        if target['id'] == 'sample-second':
            queue.confirm_identity(conn, claim, identity, NOW, explicitly_reviewed=True)
        with conn:
            conn.execute('UPDATE epg_channel_research_jobs SET next_retry=?,attempts=1,'
                         'lease_until=? WHERE channel_id=?', (NOW if target['id'] == 'sample-first' else NOW + 1, NOW + 120, target['id']))
            conn.execute('INSERT INTO epg_research_search_progress VALUES(?,?,?)',
                         (target['id'], claim['identity_hash'], 1))
    with conn:
        conn.execute('UPDATE epg_channel_research_jobs SET lease_token=NULL,lease_until=0')
    hashes = dict(conn.execute('SELECT channel_id,identity_hash FROM epg_channel_research_jobs'))
    inventory = {'rotationId': 'worker-fixture', 'catalogVersion': 'fixture-v1',
                 'scope': 'authored worker entry observations', 'startedAtUtc': NOW,
                 'eligibleChannels': [{'channelId': t['id'], 'identityHash': hashes[t['id']],
                                       'group': 'mainland_official'} for t in channels]}
    raw = json.dumps({'channels': [{'id': 'sample-second'}], 'programmes': [
        {'channelId': 'sample-second', 'startUtc': NOW - 10, 'stopUtc': NOW + 60},
        {'channelId': 'sample-second', 'startUtc': NOW + 60, 'stopUtc': NOW + 120}
    ]}).encode()
    snapshot = {'raw': raw, 'sha256': hashlib.sha256(raw).hexdigest(),
                'approvedIds': ['sample-second']}
    calls, results, receipts = [], [], []
    def forbidden(*args, **kwargs):
        raise AssertionError('Model/settings/admission access forbidden')
    def checker(url, request):
        calls.append(url)
        code = 'cctv5' if 'c=cctv5&' in url else 'btv1'
        name = '北京卫视'
        body = json.dumps({'data': {code: {'channelName': name, 'list': [
            {'startTime': NOW - 10, 'endTime': NOW + 60, 'title': 'Authored programme'}
        ]}}}).encode()
        return {'url': url, 'httpStatus': 200, 'bodyBytes': len(body),
                **inspect_schedule(url, body, NOW)}
    def model_transport(configuration, body):
        calls.append('mock-model')
        return response(body, [])
    def reserve(*args):
        calls.append('mock-admission')
    for number in range(2):
        result = run(conn, channels, max_channels=1, official_directory=True,
                     clock=lambda: NOW + number, checker=checker, settings_factory=settings,
                     transport=model_transport, reserve=reserve)
        before = copy.deepcopy(result)
        if enabled:
            receipt = observe(inventory, f'batch-{number}', result, hashes, snapshot)
            assert result == before
            receipts.append(receipt)
            ledger = ingest(output / 'ledger.sqlite3', inventory, [receipt])
        results.append(result)
    # Include all SQLite effects, including original admission policy/checkpoints.
    database = list(conn.iterdump())
    conn.close()
    if enabled:
        (output / 'worker-results.json').write_text(json.dumps(results, indent=2))
        (output / 'observations.jsonl').write_text(''.join(json.dumps(r) + '\n' for r in receipts))
        (output / 'ledger-result.json').write_text(json.dumps(ledger, indent=2))
    return results, calls, database


def test_worker_observer_enabled_disabled_equivalence(monkeypatch, tmp_path):
    def forbidden(*args, **kwargs):
        raise AssertionError('Real network forbidden')
    monkeypatch.setattr(socket, 'create_connection', forbidden)
    monkeypatch.setattr(socket.socket, 'connect', forbidden)
    # UUID lease values are transient. With completed claims, DB dumps match.
    disabled = execute(False, tmp_path)
    enabled = execute(True, tmp_path)
    assert disabled == enabled
    assert enabled[1].count('mock-model') == 1
    assert enabled[1].count('mock-admission') == 1
    assert len(enabled[1]) == 4
    assert all(not r['published'] and r['newMappings'] == 0 and r['aiRequestsAttempted'] <= 1
               for r in enabled[0])
    ledger = json.loads((tmp_path / 'ledger-result.json').read_text())
    group = ledger['groups']['mainland_official']
    assert group['uniqueAttempted'] == 2
    assert len(group['deferred']) == group['verifiedPublicCount'] == 1
    assert group['unaccountedIds'] == []
    print(json.dumps(ledger))


def test_observer_failures_leave_worker_results_untouched(tmp_path):
    # Check checksum failure independently of worker execution.
    inventory = {'catalogVersion': 'v', 'rotationId': 'r', 'eligibleChannels': []}
    result = {'catalogVersion': 'v', 'checkedAtUtc': NOW, 'processedChannels': []}
    original = copy.deepcopy(result)
    with pytest.raises(ValueError, match='checksum'):
        observe(inventory, 'b', result, {}, {'raw': b'{}', 'sha256': 'invalid', 'approvedIds': []})
    assert result == original
