"""Offline characterization of admission pause before the official directory path."""
import json
import socket
import importlib.util
import sys
import types
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "website/tests"))

import pytest

# This probe reads authored JSON only. A missing optional HTML parser must
# fail on use, while permitting the worker's JSON directory path to be tested.
if importlib.util.find_spec('scrapling') is None:
    parser_stub = types.ModuleType('scrapling.parser')
    def unavailable_html_parser(*args, **kwargs):
        raise AssertionError('HTML parsing is outside the authored JSON probe')
    parser_stub.Selector = unavailable_html_parser
    package_stub = types.ModuleType('scrapling')
    package_stub.parser = parser_stub
    sys.modules['scrapling'] = package_stub
    sys.modules['scrapling.parser'] = parser_stub

from test_epg_auto_search import conn, run, rows
from test_epg_channel_research import channel, facts, NOW, PATH
import epg_auto_search as search
import epg_auto_search_worker as worker
import epg_channel_research as queue
from epg_official_directory import inspect_schedule, schedule_urls


@pytest.mark.parametrize('pause', ['none', 'shared', 'manual'])
@pytest.mark.parametrize('ready', [True, False])
def test_official_directory_admission_entry(conn, monkeypatch, pause, ready):
    def forbidden(*args, **kwargs):
        raise AssertionError('Network or model access is forbidden in this probe')

    monkeypatch.setattr(socket, 'create_connection', forbidden)
    monkeypatch.setattr(socket.socket, 'connect', forbidden)
    target = channel(identity='fixture-official-cctv5', name='CCTV-5')
    queue.enqueue(conn, target, 'fixture-v1', PATH, NOW)
    row = queue.claim_one(conn, NOW)
    identity = {**facts(), 'fullName': 'CCTV-5 体育', 'operator': 'Fixture broadcaster',
                'evidenceUrls': ['https://api.cntv.cn/fixture-identity']}
    queue.confirm_identity(conn, row, identity, NOW, explicitly_reviewed=True)
    with conn:
        conn.execute('UPDATE epg_channel_research_jobs SET next_retry=?, attempts=1, lease_token=NULL, lease_until=0',
                     (NOW if ready else NOW + 600,))
        conn.execute('INSERT INTO epg_research_search_progress VALUES(?,?,?)',
                     (target['id'], rows(conn)[target['id']]['identity_hash'], 1))
    planned = search.plan(target, PATH, identity, 1, 1)
    urls = schedule_urls(planned, NOW)
    allowed = [url for url in urls if search.candidate_allowed(
        url, planned['domains'], planned['stage'], request=planned)]
    assert planned['stage'] == 'structured_api'
    assert len(allowed) == 2

    if pause != 'none':
        worker.control(conn, NOW, 'fixture_shared_pause', NOW + 3600,
                       manual=pause == 'manual')
    calls = []
    raw = json.dumps({'data': {'cctv5': {'channelName': 'CCTV-5 体育', 'list': [
        {'startTime': NOW - 10, 'endTime': NOW + 60, 'title': 'Authored sample'}
    ]}}}).encode()

    def checker(url, request):
        calls.append(url)
        return {'url': url, 'httpStatus': 200, 'bodyBytes': len(raw),
                **inspect_schedule(url, raw, NOW)}

    result = run(conn, [target], max_channels=1, official_directory=True,
                 settings_factory=forbidden, transport=forbidden, reserve=forbidden,
                 checker=checker)
    expected = 2 if ready and pause == 'none' else 0
    assert len(calls) == expected
    assert result['programmeResponsesRead'] == expected
    assert result['aiRequestsAttempted'] == 0
    assert result['newMappings'] == result['newGrants'] == result['newProgrammeRows'] == 0
    assert not result['published']
    if pause != 'none':
        assert result['state'] == ('waiting_manual_action' if pause == 'manual'
                                   else 'waiting_shared_admission')
        assert result['admissionRetryAtUtc'] == NOW + 3600
    else:
        assert result['state'] == ('progressed' if ready else 'idle')
    print(json.dumps({'scope': 'offline authored worker entry probe',
                      'channelId': target['id'], 'ready': ready, 'pause': pause,
                      'stage': planned['stage'], 'allowedDirectoryUrls': len(allowed),
                      'checkerCalls': len(calls), 'state': result['state'],
                      'admissionRetryAtUtc': result.get('admissionRetryAtUtc'),
                      'programmeResponsesRead': result['programmeResponsesRead'],
                      'published': result['published']}, sort_keys=True))
