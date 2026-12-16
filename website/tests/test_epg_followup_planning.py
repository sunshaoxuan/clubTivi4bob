"""Authored homonymous targets; planning regression only, no network."""
import hashlib
import json
import pytest
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parents[1]))
import epg_auto_search as search
import epg_auto_search_worker as worker
import epg_channel_research as queue
import epg_evidence_review as review
from test_epg_evidence_review import conn
from test_epg_channel_research import NOW, channel

CASES = [('GB', 'Fixture Broadcaster Alpha'), ('CA', 'Fixture Broadcaster Beta')]
PRECISE_NAME = 'Fixture Shared Cinema'


def plan_after_partial_review(c, country, operator, multiple_routes=False, mutate_fields=None):
    target = channel(name='Cinema', identity='fixture-' + country, country=country)
    target['epgId'] = 'Cinema'
    target['routes'] = [{'url':'https://stream.example.org/' + country.lower() + '/edition-a.m3u8'}]
    if multiple_routes:
        target['routes'].append({'url':'https://backup.example.org/' + country.lower() + '/edition-b.m3u8'})
    category = ['International', country, 'Movies']
    page_url = 'https://publisher.example.org/profile/' + country.lower() + '/cinema'
    text = PRECISE_NAME + '. ' + operator + '. Channel 7. Language en.'
    quote_hash = hashlib.sha256(text.encode()).hexdigest()
    route_hashes = [hashlib.sha256(r['url'].encode()).hexdigest() for r in target['routes']]
    queue.enqueue(c, target, 'authored-v1', category, NOW)
    claim = queue.claim_one(c, NOW, channel_id=target['id'])
    first = search.plan(target, category, None, 0)
    check = {'url':page_url,'httpStatus':200,'bodyBytes':len(text),'bodySha256':quote_hash,'visibleText':text,'linkedRouteSha256':route_hashes,'bodyReferenceSha256':route_hashes,'result':'partial_named_identity_evidence','checkedAtUtc':NOW}
    assert review.stage_identity(c, claim, first, {'technicalChecks':[check]}, NOW)
    worker.finish(c, claim, first, {'technicalChecks':[]}, NOW)
    task = c.execute('SELECT * FROM epg_research_evidence_reviews WHERE channel_id=?',(target['id'],)).fetchone()
    claim = review.claim_review(c, task, NOW+1, set())
    values = {'fullName':PRECISE_NAME,'operator':operator,'countryCode':'','channelNumber':'7','language':'en','feedVariant':''}
    fields = {k:({'value':v,'url':page_url,'quote':text} if v else {'value':'','url':'','quote':''}) for k,v in values.items()}
    # These partial clues are independently present in this authored checked page.
    assert fields['fullName']['value'] in fields['fullName']['quote'] == text
    assert fields['operator']['value'] in fields['operator']['quote'] == text
    if mutate_fields:
        mutate_fields(fields)
    result = {'status':'completed','output':[{'type':'message','content':[{'type':'output_text','text':json.dumps({'supported':False,'reason':'Authored country and edition unresolved','fields':fields})}]}]}
    review.finish_review(c, claim, task, result, NOW+1)
    row = c.execute('SELECT * FROM epg_channel_research_jobs WHERE channel_id=?',(target['id'],)).fetchone()
    hint = review.search_hint(c, row, now=NOW+1)
    assert set(hint['unresolvedFields']) == {'countryCode','feedVariant'}
    assert row['identity_evidence'] is None
    second = search.plan(target, category, None, 1, review_hint=hint)
    record = {'fixtureCountryContext':country,'multipleRoutes':multiple_routes,'firstQuery':first['query'],'secondQuery':second['query'],'secondBodyQuery':second['body']['input'][0]['content'],'unresolvedFields':hint['unresolvedFields'],'checkedEvidenceDomains':hint['checkedEvidenceDomains'],'secondDomainFilter':second['domains'],'preciseNameRetained':PRECISE_NAME in second['query'],'operatorTextRetained':operator in second['query'],'publisherDomainRetained':'publisher.example.org' in second['domains'],'countryWasNotPromoted':row['identity_evidence'] is None,'countryMissingTermRetained':'国家 country' in second['query'],'editionMissingTermRetained':'regional delayed feed' in second['query'],'stage':second['stage']}
    print(json.dumps(record,ensure_ascii=False))
    return first, second, record


@pytest.mark.parametrize('country,operator',CASES)
def test_missing_fields_are_explicit_without_category_country_promotion(conn,country,operator):
    first, second, record = plan_after_partial_review(conn,country,operator)
    assert second['stage'] == 'identity'
    assert record['countryWasNotPromoted']
    assert record['countryMissingTermRetained'] and record['editionMissingTermRetained']
    assert first['query'] != second['query']
    assert second['body']['input'][0]['content'] == second['query']
    assert record['publisherDomainRetained']


@pytest.mark.parametrize('country,operator',CASES)
def test_quote_checked_name_and_operator_survive_partial_review(conn,country,operator):
    _, second, record = plan_after_partial_review(conn,country,operator)
    assert record['preciseNameRetained'] and record['operatorTextRetained'], 'partial-review follow-up dropped quote-checked fullName/operator text clues'


def test_homonymous_cross_country_targets_keep_distinct_checked_context(conn):
    _, a, _ = plan_after_partial_review(conn,*CASES[0])
    _, b, _ = plan_after_partial_review(conn,*CASES[1])
    print(json.dumps({'homonymousActualRequestBodiesEqual':a['body']==b['body']}))
    assert a['body'] != b['body'], 'same generic title collapsed distinct checked publisher contexts into identical follow-up requests'


def test_generic_title_multi_route_keeps_missing_field_constraints(conn):
    _, second, record = plan_after_partial_review(conn,*CASES[0],multiple_routes=True)
    assert record['countryMissingTermRetained'] and record['editionMissingTermRetained'], 'multi-route focus overwrote country/feedVariant补证 terms with generic identity search'


@pytest.mark.parametrize('mutation', [
    lambda fields: fields['operator'].update(value='Unverified Operator'),
    lambda fields: fields['operator'].update(quote='Unverified quote'),
    lambda fields: fields['operator'].update(url='https://unread.example.org/profile'),
    lambda fields: fields['operator'].update(value='Bad\nOperator'),
])
def test_unchecked_model_text_is_not_retained(conn, mutation):
    plan_after_partial_review(conn, *CASES[0], mutate_fields=mutation)
    row = conn.execute('SELECT * FROM epg_channel_research_jobs').fetchone()
    hint = review.search_hint(conn, row, NOW + 2)
    assert hint['provisionalSearchClues'] == {'fullName': PRECISE_NAME}
    assert row['identity_evidence'] is None


@pytest.mark.parametrize('mutation', [
    lambda p: p['provisionalSearchClues'].update(identityHash='0' * 64),
    lambda p: p['provisionalSearchClues'].update(evidenceHash='0' * 64),
    lambda p: p['target'].update(countryCode='US'),
    lambda p: p['pages'][0].update(bodySha256='0' * 64),
    lambda p: p['pages'][0].update(checkedAtUtc=NOW - 86401),
    lambda p: p['pages'][0].update(text='Replaced checked page text'),
])
def test_stale_or_cross_identity_clues_cannot_be_used(conn, mutation):
    plan_after_partial_review(conn, *CASES[0])
    task = conn.execute('SELECT * FROM epg_research_evidence_reviews').fetchone()
    packet = json.loads(task['packet'])
    mutation(packet)
    conn.execute('UPDATE epg_research_evidence_reviews SET packet=?', (json.dumps(packet),))
    row = conn.execute('SELECT * FROM epg_channel_research_jobs').fetchone()
    assert review.search_hint(conn, row, NOW + 2)['provisionalSearchClues'] == {}
    assert row['identity_evidence'] is None


def test_route_and_independent_index_keep_constraints_without_category_as_fact(conn):
    _, request, _ = plan_after_partial_review(conn, *CASES[0], multiple_routes=True)
    for query in (request['query'], request['independentQuery']):
        assert '国家 country' in query and 'regional delayed feed' in query
        assert PRECISE_NAME in query and CASES[0][1] in query
        assert 'stream.example.org' in query
        assert 'GB' not in query
        assert len(query) <= 650
    assert request['body']['input'][0]['content'] == request['query']
    assert conn.execute('SELECT count(*) FROM epg_research_source_candidates').fetchone()[0] == 0
    assert conn.execute('SELECT count(*) FROM epg_mapping_approvals').fetchone()[0] == 0


def test_long_labels_cannot_truncate_missing_field_constraints():
    target = channel(name='C' * 256)
    target['routes'] = [{'url': 'https://a.example.org/live'}, {'url': 'https://b.example.org/live'}]
    hint = {'unresolvedFields': list(review.FIELDS),
            'provisionalSearchClues': {'fullName': 'N' * 256, 'operator': 'O' * 256}}
    request = search.plan(target, ['GB'], None, 1, review_hint=hint)
    for query in (request['query'], request['independentQuery']):
        assert '国家 country' in query and 'regional delayed feed' in query
        assert len(query) <= 650


def test_changed_target_does_not_reuse_previous_identity_review(conn):
    plan_after_partial_review(conn, *CASES[0])
    target = channel(name='Cinema', identity='fixture-GB', country='GB')
    target['routes'] = [{'url': 'https://different.example.org/live'}]
    queue.enqueue(conn, target, 'authored-v2', ['International', 'GB', 'Movies'], NOW + 2)
    row = conn.execute('SELECT * FROM epg_channel_research_jobs').fetchone()
    assert review.search_hint(conn, row, NOW + 2) is None
