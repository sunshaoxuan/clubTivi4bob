"""Fixed exception metadata, using the actual transport/worker with no network."""
import errno
import http.client
import json
import socket
import sys
import types
import urllib.error
import urllib.request
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parents[1]))
import pytest
import epg_identity_search as t
import epg_auto_search_worker as w
from test_epg_auto_search import conn, run, targets, NOW
SECRET = 'synthetic-secret.invalid/?token=never-persist'

@pytest.mark.parametrize('reason,kind,code,name', [
    (ConnectionRefusedError(errno.ECONNREFUSED,SECRET),'ConnectionRefusedError',errno.ECONNREFUSED,'ECONNREFUSED'),
    (ConnectionResetError(errno.ECONNRESET,SECRET),'ConnectionResetError',errno.ECONNRESET,'ECONNRESET'),
    (BrokenPipeError(errno.EPIPE,SECRET),'BrokenPipeError',errno.EPIPE,'EPIPE'),
    (OSError(errno.ENETUNREACH,SECRET),'OSError',errno.ENETUNREACH,'ENETUNREACH'),
    (OSError(errno.EMFILE,SECRET),'OSError',errno.EMFILE,'EMFILE'),
    (http.client.RemoteDisconnected(SECRET),'RemoteDisconnected',None,None),
    (socket.gaierror(socket.EAI_NONAME,SECRET),'gaierror',socket.EAI_NONAME,'EAI_NONAME'),
])
def test_actual_failure_persists_exact_safe_details(conn,monkeypatch,reason,kind,code,name):
    monkeypatch.setitem(sys.modules,'server_worker',types.SimpleNamespace(LocalTlsHandler=lambda:object(),NoRedirect=lambda:object()))
    monkeypatch.setattr(t.time,'time',lambda:NOW)
    calls=[]
    def fail(*a,**k):
        calls.append(1)
        raise urllib.error.URLError(reason)
    monkeypatch.setattr(urllib.request,'build_opener',lambda *a:types.SimpleNamespace(open=fail))
    result=run(conn,targets()[:1],max_channels=1,transport=t.transport)
    item=result['processedChannels'][0]
    diagnostic=item['transportDiagnostic']
    assert (diagnostic['exceptionType'],diagnostic['errno'],diagnostic['errnoName'])==(kind,code,name)
    assert item['nextRetryAtUtc']==NOW+3600 and item['queryObservation']['state']=='unknown'
    audit=conn.execute("SELECT evidence FROM epg_channel_research_audit WHERE event='channel_auto_search_finished'").fetchone()[0]
    assert json.loads(audit)['transportDiagnostic']==diagnostic
    assert SECRET not in audit and SECRET not in json.dumps(result) and len(calls)==1

@pytest.mark.parametrize('extra', [
    {'exceptionType':SECRET,'errno':None,'errnoName':None},
    {'exceptionType':'OSError','errno':111,'errnoName':SECRET},
    {'exceptionType':'OSError','errno':True,'errnoName':'EPERM'},
    {'exceptionType':'OSError','errno':999999,'errnoName':'unknown'},
    {'exceptionType':'OSError','errno':None,'errnoName':None,'message':SECRET},
])
def test_untrusted_details_rejected(extra):
    assert w._safe_transport_diagnostic({'phase':'request_open','category':'tcp_or_io',**extra}) is None
