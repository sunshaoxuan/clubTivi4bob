import io
import json
import sys
from pathlib import Path
from urllib.error import HTTPError

import pytest

sys.path.insert(0, str(Path(__file__).parents[1]))
import network_probe_agent as agent


def test_identified_probe_fetches_targets_and_submits_authenticated_results(monkeypatch):
    requests = []
    redirects = []
    target = 'https://media.example.org/live.m3u8'

    class Api:
        def open(self, request, timeout):
            # Reproduce the observed edge refusal of a library-default request.
            if request.get_header('User-agent') != 'BobTV-Network-Probe/1.0':
                raise HTTPError(request.full_url, 403, 'client signature', {}, None)
            assert request.get_header('Authorization') == 'Bearer fixture-only'
            requests.append((request, timeout))
            value = ({'schemaVersion': 1, 'urls': [target]} if request.data is None
                else {'receipts': [{'status': 'applied'}]})
            response = io.BytesIO(json.dumps(value).encode())
            response.url = request.full_url
            return response

    def opener(*handlers):
        redirects.extend(handlers)
        return Api()

    monkeypatch.setattr(agent.urllib.request, 'build_opener', opener)
    monkeypatch.setattr(agent, 'probe', lambda url: url == target)
    assert agent.run({'baseUrl': 'https://bobtv.example.org',
        'nodeId': 'fixture node', 'token': 'fixture-only'}) == {'checked': 1, 'accepted': 1}
    get, post = requests
    assert get[0].get_method() == 'GET' and get[1] == 20
    assert get[0].full_url.endswith('/probe-targets?nodeId=fixture+node')
    assert post[0].get_method() == 'POST' and post[1] == 30
    assert post[0].full_url.endswith('/probe-results')
    body = json.loads(post[0].data)
    assert body['schemaVersion'] == 1 and body['nodeId'] == 'fixture node'
    assert body['results'][0]['url'] == target
    assert body['results'][0]['success'] is True
    assert body['results'][0]['observation'] == 'probe'
    assert isinstance(redirects[0], agent._NoRedirect)


@pytest.mark.parametrize('status', [301, 302, 303, 307, 308])
def test_authenticated_probe_still_refuses_redirects(status):
    with pytest.raises(ValueError, match='redirects are not permitted'):
        agent._NoRedirect().redirect_request(None, None, status, '', {},
            'https://other.example.org/probe-results')
