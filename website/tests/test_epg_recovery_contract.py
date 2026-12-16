"""Version-matched legacy behavior and exact-byte recovery checks; authored data."""
import hashlib
import io
import itertools
import json
from pathlib import Path
import subprocess
import sys
import tarfile

import pytest

sys.path.insert(0, str(Path(__file__).parents[1] / 'deploy'))
import activate_approved_backend as gate
import receive_resource_lifecycle as receiver
from test_epg_evidence_review import conn
from test_epg_followup_planning import CASES, PRECISE_NAME, plan_after_partial_review
from test_epg_channel_research import NOW, channel
import epg_evidence_review as review
import epg_channel_research as queue

ROOT = Path(__file__).parents[2]
PAYLOAD = '0f2f56f46065446d055b5ec8281585655abde11d'
FORWARD = '80ea5d106be774ff0fd3321bc8f6c59e488888c3'
HASHES = {
    'website/epg_auto_search.py': 'f704b33ecef7706b7e34c6670b678653fcbf84745c70976c853f94a5ee60fb80',
    'website/epg_evidence_review.py': '2e9bae4c403e62466f060c24c7a637858d6dda6c3cde795bfcfedc1f132fba79',
}


def digest(data):
    return hashlib.sha256(data).hexdigest()


def test_old_runtime_hashes_remain_exact_capture():
    for name, expected in HASHES.items():
        assert digest((ROOT / name).read_bytes()) == expected


@pytest.mark.parametrize('country,operator', CASES)
def test_legacy_partial_review_remains_unapproved_and_does_not_store_new_clues(conn, country, operator):
    _, request, record = plan_after_partial_review(conn, country, operator)
    row = conn.execute('SELECT * FROM epg_channel_research_jobs').fetchone()
    hint = review.search_hint(conn, row, NOW + 2)
    packet = json.loads(conn.execute('SELECT packet FROM epg_research_evidence_reviews').fetchone()[0])
    assert 'provisionalSearchClues' not in hint and 'provisionalSearchClues' not in packet
    assert PRECISE_NAME not in request['query'] and operator not in request['query']
    assert record['countryMissingTermRetained'] and record['editionMissingTermRetained']
    assert row['identity_evidence'] is None
    assert conn.execute('SELECT count(*) FROM epg_research_source_candidates').fetchone()[0] == 0


def test_legacy_multi_route_limitation_is_explicit_but_does_not_approve_country(conn):
    _, request, record = plan_after_partial_review(conn, *CASES[0], multiple_routes=True)
    assert not record['countryMissingTermRetained'] and not record['editionMissingTermRetained']
    assert 'stream.example.org' in request['query']
    assert record['countryWasNotPromoted'] and 'GB' not in request['query']
    assert conn.execute('SELECT count(*) FROM epg_mapping_approvals').fetchone()[0] == 0


@pytest.mark.parametrize('mutation', [
    lambda f: f['operator'].update(value='Unverified Operator'),
    lambda f: f['operator'].update(quote='Unverified quote'),
    lambda f: f['operator'].update(url='https://unread.example.org/profile'),
    lambda f: f['operator'].update(value='Bad\nOperator'),
])
def test_legacy_stores_no_unchecked_model_clue(conn, mutation):
    _, request, _ = plan_after_partial_review(conn, *CASES[0], mutate_fields=mutation)
    assert all(value not in request['query'] for value in ('Unverified Operator', 'Unverified quote', 'unread.example.org', 'Bad\nOperator'))
    row = conn.execute('SELECT * FROM epg_channel_research_jobs').fetchone()
    assert 'provisionalSearchClues' not in review.search_hint(conn, row, NOW + 2)
    assert row['identity_evidence'] is None


def test_legacy_target_change_does_not_reuse_other_identity(conn):
    plan_after_partial_review(conn, *CASES[0])
    target = channel(name='Cinema', identity='fixture-GB', country='GB')
    target['routes'] = [{'url': 'https://different.example.org/live'}]
    queue.enqueue(conn, target, 'authored-v2', ['International', 'GB', 'Movies'], NOW + 2)
    row = conn.execute('SELECT * FROM epg_channel_research_jobs').fetchone()
    assert review.search_hint(conn, row, NOW + 2) is None


@pytest.fixture
def actual_pair(tmp_path):
    old = {n: subprocess.check_output(['git', 'show', PAYLOAD + ':' + n], cwd=ROOT) for n in HASHES}
    new = {n: subprocess.check_output(['git', 'show', FORWARD + ':' + n], cwd=ROOT) for n in HASHES}
    assert {n: digest(b) for n, b in old.items()} == HASHES
    plan = {n: {'before': [digest(old[n]), digest(new[n])], 'after': digest(old[n])} for n in HASHES}
    return old, new, plan


def archive(tmp_path, contents):
    path = tmp_path / 'recovery.tar.gz'
    with tarfile.open(path, 'w:gz') as out:
        for name, data in contents.items():
            entry = tarfile.TarInfo(name)
            entry.size = len(data)
            out.addfile(entry, io.BytesIO(data))
    return path


@pytest.mark.parametrize('states', list(itertools.product(('old', 'new'), repeat=2)))
def test_actual_archived_recovery_pair_covers_all_four_interruption_states(tmp_path, actual_pair, states):
    old, new, plan = actual_pair
    site = tmp_path / 'site'; site.mkdir()
    contents = {name: (old if state == 'old' else new)[name] for name, state in zip(sorted(HASHES), states)}
    for name, data in contents.items():
        (site / Path(name).name).write_bytes(data)
    changes = gate.prepare(archive(tmp_path, old), plan, {'website': site, 'tools/live_subtitles': tmp_path})
    assert len(changes) == states.count('new')
    assert all(change.replacement == old['website/' + change.path.name] for change in changes)
    assert all((site / Path(name).name).read_bytes() == data for name, data in contents.items())


@pytest.mark.parametrize('fault', ['missing_archive_member', 'half_group', 'wrong_old_bytes', 'unknown_current', 'absent_before'])
def test_recovery_refuses_missing_or_mismatched_bytes(tmp_path, actual_pair, fault):
    old, new, plan = actual_pair
    site = tmp_path / 'site'; site.mkdir()
    for name, data in new.items(): (site / Path(name).name).write_bytes(data)
    contents = dict(old); first = min(plan)
    if fault == 'missing_archive_member': contents.pop(first)
    if fault == 'half_group': contents.pop(first); plan.pop(first)
    if fault == 'wrong_old_bytes': contents[first] += b'\n# wrong captured version\n'
    if fault == 'unknown_current': (site / Path(first).name).write_bytes(b'unknown = True\n')
    if fault == 'absent_before': plan[first]['before'] = [None]
    with pytest.raises(ValueError):
        gate.prepare(archive(tmp_path, contents), plan, {'website': site, 'tools/live_subtitles': tmp_path})


def test_wrong_recovery_source_identity_never_reaches_launcher(tmp_path, monkeypatch):
    contents = {'backend.tar.gz': b'not yet inspected', 'source-commit': FORWARD.encode(), 'PRODUCTION-BASELINE.json': b'{}'}
    contents['SHA256SUMS'] = ''.join(digest(data) + '  ' + name + '\n' for name, data in contents.items()).encode()
    packet = io.BytesIO()
    with tarfile.open(fileobj=packet, mode='w') as out:
        for name, data in contents.items():
            entry = tarfile.TarInfo(name); entry.size = len(data); out.addfile(entry, io.BytesIO(data))
    def forbidden(*args, **kwargs): raise AssertionError('launcher must not run')
    monkeypatch.setattr(receiver.subprocess, 'run', forbidden)
    with pytest.raises(ValueError, match='release_commit_mismatch'):
        receiver.receive(io.BytesIO(packet.getvalue()), PAYLOAD, {'website': tmp_path, 'tools/live_subtitles': tmp_path},
                         tmp_path / 'local.lock', tmp_path / 'launcher')
