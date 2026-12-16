"""Synthetic diagnostic metadata through the real worker; never real requests."""
import json
import socket
import sys
import types
import urllib.error
import urllib.request

import pytest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parents[1]))

import epg_identity_search as transport_module
import epg_auto_search_worker as worker
from test_epg_auto_search import conn, run, rows, targets, NOW

SECRET = 'synthetic-secret@example.invalid/private?token=never-store'


@pytest.mark.parametrize('reason,category', [
    (socket.gaierror(-2, SECRET), 'dns'),
    (TimeoutError(SECRET), 'open_timeout'),
    (ConnectionRefusedError(61, SECRET), 'tcp_or_io'),
    (SECRET, 'unclassified'),
])
def test_real_transport_failure_reaches_existing_audit(conn, monkeypatch, reason, category):
    monkeypatch.setitem(sys.modules, 'server_worker', types.SimpleNamespace(
        LocalTlsHandler=lambda: object(), NoRedirect=lambda: object()))
    monkeypatch.setattr(transport_module.time, 'time', lambda: NOW)
    calls = []

    def fail(*args, **kwargs):
        calls.append(1)
        raise urllib.error.URLError(reason)

    monkeypatch.setattr(urllib.request, 'build_opener', lambda *args:
                        types.SimpleNamespace(open=fail))
    result = run(conn, targets()[:1], max_channels=1, transport=transport_module.transport)
    item = result['processedChannels'][0]
    expected = {'phase': 'request_open', 'category': category}
    assert {k:item['transportDiagnostic'][k] for k in expected} == expected
    assert item['queryObservation']['state'] == 'unknown'
    assert item['safeError'] == 'identity_search_transport_unavailable'
    assert item['nextRetryAtUtc'] == NOW + 3600
    assert len(calls) == result['aiRequestsAttempted'] == 1
    audit = json.loads(conn.execute("SELECT evidence FROM epg_channel_research_audit "
                                   "WHERE event='channel_auto_search_finished'").fetchone()[0])
    assert {k:audit['transportDiagnostic'][k] for k in expected} == expected
    assert audit['searchEvidence'] is None and not audit['programmeSearchPerformed']
    assert audit['nextRetryAt'] == NOW + 3600
    assert not audit['newProgrammeRows'] and not audit['newMappings'] and not audit['published']
    assert SECRET not in json.dumps(result) and SECRET not in json.dumps(audit)


@pytest.mark.parametrize('diagnostic', [
    None, SECRET, {'phase': SECRET, 'category': 'dns'},
    {'phase': 'request_open', 'category': SECRET},
    {'phase': 'request_open', 'category': 'dns', 'message': SECRET},
    {'phase': True, 'category': 'dns'},
])
def test_invalid_metadata_is_not_persisted(conn, diagnostic):
    def failed(*args):
        error = transport_module.SearchDeferred('identity_search_transport_unavailable', NOW + 3600)
        error.transport_diagnostic = diagnostic
        raise error

    result = run(conn, targets()[:1], max_channels=1, transport=failed)
    assert 'transportDiagnostic' not in result['processedChannels'][0]
    audit = conn.execute("SELECT evidence FROM epg_channel_research_audit "
                         "WHERE event='channel_auto_search_finished'").fetchone()[0]
    assert 'transportDiagnostic' not in json.loads(audit)
    assert SECRET not in audit
    assert result['processedChannels'][0]['nextRetryAtUtc'] == NOW + 3600


def test_http_error_cannot_attach_transport_metadata(conn):
    def failed(*args):
        error = transport_module.SearchDeferred('identity_search_upstream_rate_limit', NOW + 120)
        error.upstream_status = 429
        error.transport_diagnostic = {'phase': 'request_open', 'category': 'dns'}
        raise error

    result = run(conn, targets()[:1], max_channels=1, transport=failed)
    assert result['upstreamHttpStatus'] == 429
    assert result['admissionRetryAtUtc'] == NOW + 120
    assert 'transportDiagnostic' not in result['processedChannels'][0]
