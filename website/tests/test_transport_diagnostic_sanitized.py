import io,logging,socket,ssl,sys,types,urllib.error,urllib.request
import pytest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parents[1]))
import epg_identity_search as s
SECRET='synthetic-secret-token@example.invalid/private?token=do-not-log'
@pytest.mark.parametrize('phase,exc,category',[
 ('request_open',urllib.error.URLError(socket.gaierror(-2,SECRET)),'dns'),
 ('request_open',urllib.error.URLError(ssl.SSLError(1,SECRET)),'tls'),
 ('request_open',ConnectionRefusedError(61,SECRET),'tcp_or_io'),
 ('request_open',TimeoutError(SECRET),'open_timeout'),
 ('response_read',TimeoutError(SECRET),'read_timeout'),
 ('response_read',ConnectionResetError(54,SECRET),'tcp_or_io'),
 ('response_read',ValueError(SECRET),'format'),
 ('request_open',urllib.error.URLError(SECRET),'unclassified')])
def test_real_transport_error_logging(monkeypatch,caplog,phase,exc,category):
 monkeypatch.setitem(sys.modules,'server_worker',types.SimpleNamespace(LocalTlsHandler=lambda:object(),NoRedirect=lambda:object()))
 monkeypatch.setattr(s.time,'time',lambda:1000)
 calls=[];observed=[]
 class Response:
  status=200;headers={}
  def __enter__(self):return self
  def __exit__(self,*a):pass
  def geturl(self):return 'https://fixture.invalid/v1/responses'
  def read1(self,*a):raise exc
 def open_request(*a,**k):
  calls.append(1)
  if phase=='request_open':raise exc
  return Response()
 monkeypatch.setattr(urllib.request,'build_opener',lambda *a:types.SimpleNamespace(open=open_request))
 with caplog.at_level(logging.WARNING):
  with pytest.raises(s.SearchDeferred) as err:
   s.transport({'baseUrl':'https://fixture.invalid/v1','apiKey':SECRET,'model':'gpt-6.2-sol','localTls':False},s.request_body('gpt-6.2-sol'),observe_http=lambda *a:observed.append(a))
 assert err.value.code=='identity_search_transport_unavailable'
 assert err.value.requires_manual_action is False
 assert err.value.retry_at==4600
 assert len(calls)==1
 assert len(observed)==(0 if phase=='request_open' else 1)
 logs=[r.getMessage() for r in caplog.records if r.name==s.__name__]
 assert logs==[f'epg_identity_transport_failure phase={phase} category={category}']
 assert SECRET not in str(err.value) and SECRET not in caplog.text
 assert all(r.exc_info is None for r in caplog.records)


def test_diagnostic_logger_failure_preserves_deferral(monkeypatch):
 monkeypatch.setitem(sys.modules,'server_worker',types.SimpleNamespace(LocalTlsHandler=lambda:object(),NoRedirect=lambda:object()))
 monkeypatch.setattr(s.time,'time',lambda:1000)
 calls=[]
 def fail(*a,**k):
  calls.append(1)
  raise TimeoutError(SECRET)
 monkeypatch.setattr(urllib.request,'build_opener',lambda *a:types.SimpleNamespace(open=fail))
 def broken_log(*a,**k):
  monkeypatch.setattr(s.time,'time',lambda:2000)
  raise RuntimeError(SECRET)
 monkeypatch.setattr(logging.getLogger(s.__name__),'warning',broken_log)
 with pytest.raises(s.SearchDeferred) as err:
  s.transport({'baseUrl':'https://fixture.invalid/v1','apiKey':SECRET,'model':'gpt-6.2-sol'},s.request_body('gpt-6.2-sol'))
 assert len(calls)==1 and err.value.retry_at==4600
 assert err.value.code=='identity_search_transport_unavailable'
 assert SECRET not in str(err.value)


def test_loopback_request_contract_without_network(monkeypatch,caplog):
 # Preserves the request/response assertions of the existing socket test;
 # actual socket reachability remains outside this no-network test.
 import json
 from test_epg_identity_search import event,response,NOW
 monkeypatch.setitem(sys.modules,'server_worker',types.SimpleNamespace(LocalTlsHandler=lambda:object(),NoRedirect=lambda:object()))
 seen=[];observations=[]
 body=event({'type':'response.completed','response':response()})
 class Response:
  status=200;headers={}
  def __init__(self):self.stream=io.BytesIO(body);self.closed=False
  def __enter__(self):return self
  def __exit__(self,*a):self.closed=True
  def geturl(self):return 'http://127.0.0.1:12345/v1/responses'
  def read1(self,n):return self.stream.read(n)
 reply=Response()
 def open_request(req,timeout):
  seen.append((req.full_url,req.get_header('Authorization'),timeout,json.loads(req.data)))
  return reply
 monkeypatch.setattr(urllib.request,'build_opener',lambda *a:types.SimpleNamespace(open=open_request))
 configured={'baseUrl':'http://127.0.0.1:12345/v1','apiKey':'fixture-not-a-key','model':'gpt-6.2-sol'}
 result=s.transport(configured,s.request_body('gpt-6.2-sol'),observe_http=lambda *a:observations.append(a),clock=lambda:1000)
 assert s.decode(result,NOW)['toolCalls']==1
 assert len(seen)==1 and seen[0][:3]==('http://127.0.0.1:12345/v1/responses','Bearer fixture-not-a-key',35)
 assert seen[0][3]==s.request_body('gpt-6.2-sol')
 assert observations==[(1000,1000)] and reply.closed
 assert not [r for r in caplog.records if r.name==s.__name__]


@pytest.mark.parametrize('status,expected,retry_at,manual', [
 (400,'identity_search_proxy_protocol_unverified',22600,False),
 (401,'identity_search_upstream_auth_or_balance',None,True),
 (429,'identity_search_upstream_rate_limit',1120,False),
 (503,'identity_search_upstream_unavailable',1120,False)])
def test_http_diagnostic_and_retry_unchanged(monkeypatch,caplog,status,expected,retry_at,manual):
 monkeypatch.setitem(sys.modules,'server_worker',types.SimpleNamespace(LocalTlsHandler=lambda:object(),NoRedirect=lambda:object()))
 monkeypatch.setattr(s.time,'time',lambda:1000)
 calls=[];observed=[]
 def fail(*a,**k):
  calls.append(1)
  raise urllib.error.HTTPError('https://fixture.invalid/private?token='+SECRET,status,SECRET,{'Retry-After':'120'},io.BytesIO(b'{}'))
 monkeypatch.setattr(urllib.request,'build_opener',lambda *a:types.SimpleNamespace(open=fail))
 with pytest.raises(s.SearchDeferred) as err:
  s.transport({'baseUrl':'https://fixture.invalid/v1','apiKey':SECRET,'model':'gpt-6.2-sol'},s.request_body('gpt-6.2-sol'),observe_http=lambda *a:observed.append(a),clock=lambda:1000)
 assert err.value.code==expected and err.value.upstream_status==status
 assert err.value.retry_at==retry_at and err.value.requires_manual_action is manual
 assert len(calls)==1 and observed==[(1000,1000)]
 assert not [r for r in caplog.records if r.name==s.__name__]
 assert SECRET not in str(err.value)


def test_finish_timeout_is_not_reported_as_connection_timeout():
 assert s._transport_error_category(TimeoutError(SECRET),'response_finish')=='timeout'
 assert s._transport_error_category(ssl.SSLCertVerificationError(1,SECRET),'request_open')=='tls'
