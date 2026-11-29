import pytest
import epg_programme_probe as probe
from tests import test_epg_evidence_review as fixture
import epg_evidence_review as review
import epg_channel_research as queue
import epg_auto_search as search

@pytest.mark.parametrize('kind',['text/html','application/xhtml+xml'])
def test_standard_html_doctype_is_navigation_not_encoding_or_schedule(kind):
    result=probe.inspect_programme_content(b'<!DOCTYPE html><html><body>Channel guide</body></html>',kind,fixture.NOW)
    assert result['result']=='page_read_client_contract_required'
    assert result['validIntervalRecords']==0 and result['published'] is False

def test_xml_doctype_security_is_preserved():
    result=probe.inspect_programme_content(b'<!DOCTYPE tv SYSTEM "file:///private"><tv/>','application/xml',fixture.NOW)
    assert result['result']=='response_read_invalid_encoding'

@pytest.mark.parametrize('check',[
 {'httpStatus':404,'contentType':'application/xml'},
 {'httpStatus':200,'contentType':'text/html','result':'page_read_client_contract_required'},
 {'httpStatus':200,'contentType':'application/json','result':'response_read_invalid_json'},
])
def test_failed_or_navigation_page_does_not_become_source_task(tmp_path,check):
    from epg_ingest import database
    import epg_auto_search_worker as worker
    import epg_store as store
    c=database(tmp_path);worker.migrate(c);store.migrate(c)
    queue.enqueue(c,fixture.channel(),'fixture-v1',fixture.PATH,fixture.NOW)
    claim=queue.claim_one(c,fixture.NOW)
    facts={**fixture.VALUES,'categoryPath':fixture.PATH,'evidenceUrls':[fixture.URL]}
    queue.confirm_identity(c,claim,facts,fixture.NOW,explicitly_reviewed=True)
    request=search.plan(fixture.channel(),fixture.PATH,facts,0)
    evidence={'technicalChecks':[{'url':'https://broadcaster.example.org/guide',**check}]}
    assert review.handoff_sources(c,claim,request,evidence,fixture.NOW)==[]
    assert len(evidence['nonProgrammeChecks'])==1
    assert c.execute('SELECT count(*) FROM epg_research_source_candidates').fetchone()[0]==0
    assert c.execute('SELECT count(*) FROM epg_data_grants').fetchone()[0]==0
    c.close()
