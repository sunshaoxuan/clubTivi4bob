import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).parents[1]))
from catalog_inventory import database
from channel_ai_matching import apply_result, claim, run_batch
from channel_matching import Matcher, migrate
from process_channel_inventory import process
from test_channel_matching import add
from test_channel_inventory import snapshot


def answer(name='Local News', country='US', **values):
    return {'index': 0, 'canonicalName': name, 'countryCode': country,
            'regionCode': None, 'kind': 'television', 'channelId': None,
            'confidence': .99, 'evidence': 'The local broadcaster identity is established.', **values}


def pending(data, name='Local News', suffix='pending', verified=True):
    digest = add(data, name, suffix)
    process(data, verifier=lambda _: verified)
    return digest


def state(data, digest):
    with database(data) as conn:
        return dict(conn.execute('SELECT * FROM catalog_channel_routes WHERE digest=?', (digest,)).fetchone())


def test_ai_identifies_country_publishes_and_keeps_card_identity(tmp_path):
    digest = pending(tmp_path)
    old = snapshot(tmp_path)['channels'][0]['id']
    request_id, groups = claim(tmp_path, 'test-model', now=100)
    assert apply_result(tmp_path, request_id, groups, {'items': [answer()]}, now=101)['accepted'] == 1
    result = process(tmp_path, limit=0)
    channel = snapshot(tmp_path)['channels'][0]
    assert result['published']
    assert channel['id'] == old
    assert channel['countryCode'] == 'US'
    assert state(tmp_path, digest)['state'] == 'assigned'
    assert any(c['name'] == '美国' for c in snapshot(tmp_path)['categories'])
    assert not process(tmp_path, limit=0)['published']
    assert claim(tmp_path, 'test-model', now=200)[1] == []


def test_ai_alias_joins_existing_channel_and_preserves_other_routes(tmp_path):
    original = add(tmp_path, 'BBC One', 'old', epg='BBCOne.uk')
    process(tmp_path, verifier=lambda _: True)
    identity = state(tmp_path, original)['channel_id']
    new = pending(tmp_path, 'BBC Television One', 'new')
    request_id, groups = claim(tmp_path, 'test-model', now=100)
    assert identity in {c['channelId'] for c in groups[0]['candidates']}
    decision = answer('BBC One', 'GB', channelId=identity)
    assert apply_result(tmp_path, request_id, groups, {'items': [decision]}, now=101)['accepted'] == 1
    process(tmp_path, limit=0)
    assert state(tmp_path, new)['channel_id'] == identity
    assert len(snapshot(tmp_path)['channels']) == 1
    assert len(snapshot(tmp_path)['channels'][0]['routes']) == 2


def test_grouped_metadata_is_sent_without_urls_and_network_holds_no_db_lock(tmp_path):
    first = pending(tmp_path)
    second = add(tmp_path, 'Local News', 'same-metadata')
    process(tmp_path, verifier=lambda _: True)
    def request(content, prompt):
        assert len(content['inputs']) == 1
        assert 'https://' not in json.dumps(content)
        with database(tmp_path) as conn:
            conn.execute('UPDATE routes SET success_votes=success_votes+1')
        return {'items': [answer()]}
    result = run_batch(tmp_path, 'test-model', request)
    assert result['accepted'] == 2
    process(tmp_path, limit=0)
    assert state(tmp_path, first)['channel_id'] == state(tmp_path, second)['channel_id']


@pytest.mark.parametrize('change', [
    "blocked=1", "deleted=1", "manual_category=1,group_name='中国 / 河北'",
    "manual_name=1,name='Custom'", "revision=revision+1", "transferred=1",
])
def test_ai_inflight_cannot_override_tombstone_or_manual_change(tmp_path, change):
    digest = pending(tmp_path)
    request_id, groups = claim(tmp_path, 'test-model', now=100)
    with database(tmp_path) as conn:
        conn.execute('UPDATE routes SET ' + change + ' WHERE digest=?', (digest,))
    result = apply_result(tmp_path, request_id, groups, {'items': [answer()]}, now=101)
    assert result == {'accepted': 0, 'deferred': 0, 'stale': 1}
    process(tmp_path, limit=0)
    if change in ('blocked=1', 'deleted=1'):
        assert snapshot(tmp_path)['channels'] == []
        assert claim(tmp_path, 'test-model', now=200)[1] == []


def test_tombstone_after_ai_commit_before_publication_is_excluded(tmp_path):
    digest = pending(tmp_path)
    request_id, groups = claim(tmp_path, 'test-model', now=100)
    apply_result(tmp_path, request_id, groups, {'items': [answer()]}, now=101)
    with database(tmp_path) as conn:
        conn.execute('UPDATE routes SET blocked=1 WHERE digest=?', (digest,))
    process(tmp_path, limit=0)
    assert snapshot(tmp_path)['channels'] == []
    # A new address for that channel remains eligible, with its own metadata ticket.
    new = pending(tmp_path, suffix='independent-new-address')
    request_id, groups = claim(tmp_path, 'test-model', now=200)
    assert {m['digest'] for g in groups for m in g['members']} == {new}


@pytest.mark.parametrize('patch', [
    {'confidence': .9}, {'confidence': True}, {'confidence': float('nan')},
    {'countryCode': 'ZZ'}, {'countryCode': []}, {'regionCode': []},
    {'channelId': 'channel-not-offered'}, {'channelId': []},
    {'canonicalName': 'Wrong +1'}, {'canonicalName': 'Wrong 4K'},
    {'evidence': ''}, {'kind': 'unknown'},
])
def test_invalid_uncertain_or_changed_feed_is_deferred(tmp_path, patch):
    digest = pending(tmp_path)
    request_id, groups = claim(tmp_path, 'test-model', now=100)
    result = apply_result(tmp_path, request_id, groups, {'items': [answer(**patch)]}, now=101)
    assert result['deferred'] == 1
    assert state(tmp_path, digest)['state'] == 'pending'
    assert claim(tmp_path, 'test-model', now=102)[1] == []


@pytest.mark.parametrize('items', [None, [], [answer(), answer()], [answer(index=True)], [answer(index=8)]])
def test_malformed_batch_never_applies_partial_results(tmp_path, items):
    pending(tmp_path)
    request_id, groups = claim(tmp_path, 'test-model', now=100)
    assert apply_result(tmp_path, request_id, groups, {'items': items}, now=101)['deferred'] == 1


def test_expired_reclaimed_ticket_rejects_old_result(tmp_path):
    pending(tmp_path)
    old, groups = claim(tmp_path, 'test-model', now=100)
    assert claim(tmp_path, 'test-model', now=101)[1] == []
    assert apply_result(tmp_path, old, groups, {'items': [answer()]}, now=701)['stale'] == 1
    current, newer = claim(tmp_path, 'test-model', now=702)
    assert apply_result(tmp_path, old, groups, {'items': [answer()]}, now=703)['stale'] == 1
    assert apply_result(tmp_path, current, newer, {'items': [answer()]}, now=703)['accepted'] == 1
    assert apply_result(tmp_path, current, newer, {'items': [answer()]}, now=704)['stale'] == 1


def test_rule_assignment_during_ai_is_authoritative(tmp_path):
    digest = pending(tmp_path)
    request_id, groups = claim(tmp_path, 'test-model', now=100)
    with database(tmp_path) as conn:
        conn.execute("UPDATE catalog_channel_routes SET state='assigned',reason='rule' WHERE digest=?", (digest,))
    assert apply_result(tmp_path, request_id, groups, {'items': [answer()]}, now=101)['stale'] == 1


def test_changed_metadata_requeues_without_waiting_for_old_retry(tmp_path):
    digest = pending(tmp_path)
    request_id, groups = claim(tmp_path, 'test-model', now=100)
    apply_result(tmp_path, request_id, groups, {'items': [answer(confidence=0)]}, now=101)
    with database(tmp_path) as conn:
        conn.execute("UPDATE routes SET name='A genuinely different station' WHERE digest=?", (digest,))
    assert claim(tmp_path, 'test-model', now=102)[1]


def test_unverified_ai_result_does_not_grant_playback(tmp_path):
    digest = pending(tmp_path, verified=False)
    request_id, groups = claim(tmp_path, 'test-model', now=100)
    apply_result(tmp_path, request_id, groups, {'items': [answer()]}, now=101)
    process(tmp_path, limit=0)
    assert state(tmp_path, digest)['state'] == 'assigned'
    assert not (tmp_path / 'channel-catalog/manifest.json').exists()
    with database(tmp_path) as conn:
        conn.execute('UPDATE routes SET checked_at=0')
    process(tmp_path, verifier=lambda _: True)
    assert len(snapshot(tmp_path)['channels']) == 1


def test_target_retired_during_ai_is_not_reused(tmp_path):
    original = add(tmp_path, 'BBC One', 'old', epg='BBCOne.uk')
    process(tmp_path, verifier=lambda _: True)
    identity = state(tmp_path, original)['channel_id']
    pending(tmp_path, 'BBC Television One', 'new')
    request_id, groups = claim(tmp_path, 'test-model', now=100)
    with database(tmp_path) as conn:
        conn.execute('UPDATE routes SET blocked=1 WHERE digest=?', (original,))
    assert apply_result(tmp_path, request_id, groups, {'items': [answer('BBC One', 'GB', channelId=identity)]}, now=101)['deferred'] == 1


@pytest.mark.parametrize('decision', [
    answer('BBC One', 'US'), answer('BBC Two', 'GB'),
    answer('BBC One', 'GB', kind='radio'),
])
def test_existing_target_country_name_and_kind_must_agree(tmp_path, decision):
    original = add(tmp_path, 'BBC One', 'old', epg='BBCOne.uk')
    process(tmp_path, verifier=lambda _: True)
    identity = state(tmp_path, original)['channel_id']
    pending(tmp_path, 'BBC Television One', 'new')
    request_id, groups = claim(tmp_path, 'test-model', now=100)
    decision = {**decision, 'channelId': identity}
    assert apply_result(tmp_path, request_id, groups, {'items': [decision]}, now=101)['deferred'] == 1


@pytest.mark.parametrize('kind', ['radio', 'digital'])
def test_implicit_canonical_target_kind_must_agree(tmp_path, kind):
    add(tmp_path, 'BBC One', 'old', epg='BBCOne.uk')
    process(tmp_path, verifier=lambda _: True)
    pending(tmp_path, 'BBC Television One', 'new')
    request_id, groups = claim(tmp_path, 'test-model', now=100)
    decision = answer('BBC One', 'GB', kind=kind)
    assert apply_result(tmp_path, request_id, groups, {'items': [decision]}, now=101)['deferred'] == 1


def test_cctv_plus_station_cannot_be_rewritten_by_ai(tmp_path):
    digest = pending(tmp_path, 'CCTV-5+')
    with database(tmp_path) as conn:
        conn.execute("UPDATE catalog_channel_routes SET state='pending' WHERE digest=?", (digest,))
    request_id, groups = claim(tmp_path, 'test-model', now=100)
    assert apply_result(tmp_path, request_id, groups, {'items': [answer('CCTV-5', 'CN')]}, now=101)['deferred'] == 1


def test_ai_migration_rolls_back_and_retries(tmp_path):
    with database(tmp_path):
        pass
    with pytest.raises(RuntimeError), database(tmp_path) as conn:
        migrate(conn)
        raise RuntimeError('interrupted')
    with database(tmp_path) as conn:
        assert not conn.execute("SELECT 1 FROM catalog_migrations WHERE name='channel_ai_v1'").fetchone()
        migrate(conn)
        migrate(conn)
        assert conn.execute("SELECT count(*) FROM catalog_migrations WHERE name='channel_ai_v1'").fetchone()[0] == 1


def test_runner_automatically_publishes_and_replays_committed_hints(tmp_path, monkeypatch):
    import process_pending_channel_ai as worker
    pending(tmp_path)
    states = []
    monkeypatch.setattr(worker, 'DATA', tmp_path)
    monkeypatch.setitem(sys.modules, 'server_worker', SimpleNamespace(
        config=lambda: {'model': 'test-model'},
        ai=lambda content, task, settings: {'items': [answer()]},
        write_state=lambda path, value: states.append(json.loads(json.dumps(value))),
        error_code=lambda exc: 'network_unavailable'))
    result = worker.run(1)
    assert result['state'] == 'idle'
    assert result['batches'][0]['publication']['published']
    assert snapshot(tmp_path)['channels'][0]['countryCode'] == 'US'
    assert worker.run(1)['batches'][0]['groups'] == 0
    assert states[-1]['finishedAt']


def test_transport_failure_defers_and_next_batch_advances(tmp_path, monkeypatch):
    pending(tmp_path)
    monkeypatch.setitem(sys.modules, 'server_worker', SimpleNamespace(error_code=lambda exc: 'budget_deferred'))
    def fail(content, prompt):
        raise RuntimeError('private upstream details must never be persisted')
    result = run_batch(tmp_path, 'test-model', fail)
    assert result['errorCode'] == 'budget_deferred'
    with database(tmp_path) as conn:
        record = dict(conn.execute('SELECT * FROM catalog_ai_decisions').fetchone())
        assert record['state'] == 'deferred'
        assert record['error_code'] == 'budget_deferred'
        assert 'private' not in json.dumps(record)
    assert claim(tmp_path, 'test-model')[1] == []
    pending(tmp_path, name='Different Local Station', suffix='next')
    assert claim(tmp_path, 'test-model')[1][0]['metadata']['name'] == 'Different Local Station'


def test_worker_replays_unpublished_hints_without_another_ai_request(tmp_path, monkeypatch):
    import process_pending_channel_ai as worker
    pending(tmp_path)
    request_id, groups = claim(tmp_path, 'test-model', now=100)
    apply_result(tmp_path, request_id, groups, {'items': [answer()]}, now=101)
    monkeypatch.setattr(worker, 'DATA', tmp_path)
    def unexpected_request(*args):
        raise AssertionError('A committed hint must not require another request')
    monkeypatch.setitem(sys.modules, 'server_worker', SimpleNamespace(
        config=lambda: {'model': 'test-model'}, ai=unexpected_request,
        write_state=lambda path, value: None, error_code=lambda exc: 'unexpected_request'))
    result = worker.run(1)
    assert result['state'] == 'idle'
    assert result['batches'][0]['groups'] == 0
    assert snapshot(tmp_path)['channels'][0]['countryCode'] == 'US'


def test_worker_does_not_rebuild_an_empty_ai_publication_queue(tmp_path, monkeypatch):
    import process_pending_channel_ai as worker
    monkeypatch.setattr(worker, 'DATA', tmp_path)
    def unexpected_publication(*args, **kwargs):
        raise AssertionError('No accepted hint requires replay')
    monkeypatch.setattr(worker, 'process', unexpected_publication)
    monkeypatch.setitem(sys.modules, 'server_worker', SimpleNamespace(
        config=lambda: {'model': 'test-model'}, ai=lambda *args: None,
        write_state=lambda path, value: None, error_code=lambda exc: 'unexpected_publication'))
    assert worker.run(1)['state'] == 'idle'
