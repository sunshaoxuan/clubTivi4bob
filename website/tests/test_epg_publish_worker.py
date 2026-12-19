"""Synthetic fixtures only; no real data grants or public publications."""
import fcntl
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).parents[1]))
import epg_ingest as epg
import epg_publish_worker as publisher
import epg_schedule_worker as ingestion
from test_epg_schedule_worker import NOW, SOURCE, setup, body, public_fetch, active


@pytest.fixture(autouse=True)
def short_interval(monkeypatch):
    """The fixture guide is too short for the real interval."""
    assert publisher.MINIMUM_INTERVAL == 1800
    monkeypatch.setattr(publisher, 'MINIMUM_INTERVAL', 600)
    # What is held back leaves room for one more publication before a channel runs out.
    assert publisher.RUNWAY_SECONDS > publisher.HELD_MARGIN + 1800 > 3600
    monkeypatch.setattr(publisher, 'HELD_MARGIN', 0)
    monkeypatch.setattr(publisher, 'RUNWAY_SECONDS', 0)


def test_missing_database_creates_no_database_or_network_calls(tmp_path):
    assert publisher.run(tmp_path, now=NOW)['state'] == 'waiting_for_database'
    assert not list(tmp_path.iterdir())


def test_unapproved_or_empty_data_never_fetches_or_activates(tmp_path):
    setup(tmp_path, approve=False)
    result = publisher.run(tmp_path, now=NOW, node_fetcher=lambda _: pytest.fail('no HTTP without grants'))
    assert result['state'] == 'waiting_for_approved_programmes'
    assert result['failures'] == 0 and result['nextRetryAt'] == 0
    assert result['activeVersion'] is None and not result['published']
    assert active(tmp_path) is None
    with epg.database(tmp_path) as conn:
        assert conn.execute('SELECT count(*) FROM epg_publisher_attempts').fetchone()[0] == 1
        assert conn.execute('SELECT count(*) FROM epg_publication_audit').fetchone()[0] == 0


def test_two_automatic_fixture_versions_and_unchanged_no_redownload(tmp_path):
    setup(tmp_path)
    ingestion.run(tmp_path, now=NOW)
    calls = []
    first = publisher.run(tmp_path, now=NOW, node_fetcher=public_fetch(tmp_path, calls))
    early = publisher.run(tmp_path, now=NOW + 1, node_fetcher=lambda _: pytest.fail('too soon'))
    assert early['state'] == 'waiting_for_interval' and early['lastPublishedChannelCount'] == 1
    unchanged = publisher.run(tmp_path, now=NOW + 600, node_fetcher=lambda _: pytest.fail('unchanged must not download'))
    assert first['state'] == 'published' and unchanged['state'] == 'unchanged'
    epg.probe_batch(tmp_path, [SOURCE], NOW + 900, lambda _: (body('second'), {}))
    ingestion.run(tmp_path, now=NOW + 900)
    second = publisher.run(tmp_path, now=NOW + 900, node_fetcher=public_fetch(tmp_path, calls))
    assert second['published'] and first['version'] != second['version']
    assert len(calls) == 4 and all(any(url.startswith(node + '/api/v1/epg/snapshots/')
        for node in publisher.store.NODES) for url in calls)
    assert active(tmp_path)['version'] == second['version']


@pytest.mark.parametrize('kind', ['timeout', 'checksum', 'rate_limit', 'unsafe_error'])
def test_node_failure_keeps_pointer_and_backoff_recovers(tmp_path, kind):
    setup(tmp_path)
    ingestion.run(tmp_path, now=NOW)
    first = publisher.run(tmp_path, now=NOW, node_fetcher=public_fetch(tmp_path, []))
    epg.probe_batch(tmp_path, [SOURCE], NOW + 900, lambda _: (body('second'), {}))
    ingestion.run(tmp_path, now=NOW + 900)
    def broken(url):
        if kind == 'rate_limit':
            raise epg.EpgError('http_429', 900)
        if kind == 'unsafe_error':
            raise epg.EpgError('secret unsafe upstream body')
        if kind == 'timeout':
            raise TimeoutError('not exposed')
        return b'wrong'
    failed = publisher.run(tmp_path, now=NOW + 900, node_fetcher=broken)
    delay = 900 if kind == 'rate_limit' else 60
    assert failed['state'] == 'failed' and failed['nextRetryAt'] == NOW + 900 + delay
    assert 'secret' not in json.dumps(failed) and 'not exposed' not in json.dumps(failed)
    assert active(tmp_path)['version'] == first['version']
    waiting = publisher.run(tmp_path, now=NOW + 900 + delay - 1, node_fetcher=lambda _: pytest.fail('backoff HTTP'))
    assert waiting['state'] == 'waiting_for_retry'
    recovered = publisher.run(tmp_path, now=NOW + 900 + delay, node_fetcher=public_fetch(tmp_path, []))
    assert recovered['state'] == 'published' and recovered['failures'] == 0
    with epg.database(tmp_path) as conn:
        assert conn.execute('SELECT count(*) FROM epg_publisher_attempts').fetchone()[0] == 3


def test_worker_lock_and_interrupted_lease_resume_preserve_audit(tmp_path):
    setup(tmp_path)
    ingestion.run(tmp_path, now=NOW)
    with (tmp_path / 'publisher-worker.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert publisher.run(tmp_path, now=NOW)['state'] == 'waiting_for_lock'
    with epg.database(tmp_path) as conn:
        publisher.migrate(conn)
        with conn:
            conn.execute("INSERT INTO epg_publisher_attempts(started_at,state,next_retry) VALUES(?,'publishing',?)", (NOW, NOW + 120))
            conn.execute('INSERT OR REPLACE INTO epg_checkpoints VALUES(?,?)',
                ('publisher', json.dumps({'failures': 0, 'nextRetryAt': NOW + 120, 'state': 'publishing'})))
    assert publisher.run(tmp_path, now=NOW + 119)['state'] == 'waiting_for_retry'
    assert publisher.run(tmp_path, now=NOW + 120, node_fetcher=public_fetch(tmp_path, []))['published']
    with epg.database(tmp_path) as conn:
        rows = conn.execute('SELECT state,error_code FROM epg_publisher_attempts ORDER BY id').fetchall()
        assert [tuple(row) for row in rows] == [('interrupted', 'worker_interrupted'), ('published', None)]


def test_invalid_retry_checkpoint_is_not_reset(tmp_path):
    setup(tmp_path)
    with epg.database(tmp_path) as conn:
        conn.execute('INSERT OR REPLACE INTO epg_checkpoints VALUES(?,?)', ('publisher', '{bad'))
        conn.commit()
    with pytest.raises(epg.EpgError, match='publisher_checkpoint_invalid'):
        publisher.run(tmp_path, now=NOW)
    with epg.database(tmp_path) as conn:
        assert conn.execute("SELECT value FROM epg_checkpoints WHERE name='publisher'").fetchone()[0] == '{bad'


def test_another_writer_only_delays_publication(tmp_path, monkeypatch):
    setup(tmp_path)
    ingestion.run(tmp_path, now=NOW)
    with (tmp_path / 'worker.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert publisher.run(tmp_path, now=NOW, lock_wait=0)['state'] == 'waiting_for_lock'
    def changing(*_, **__):
        raise epg.EpgError('approval_changed_during_publication')
    with monkeypatch.context() as patch:
        patch.setattr(publisher.store, 'publish', changing)
        for turn in range(1, 8):
            result = publisher.run(tmp_path, now=NOW + 60 * turn)
            assert (result['state'], result['failures'], result['nextRetryAt']) == ('deferred', 0, NOW + 60 * turn + 60)
    def busy(url):
        with (tmp_path / 'worker.lock').open('a') as lock, pytest.raises(BlockingIOError):
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)  # nobody writes guides meanwhile
        return public_fetch(tmp_path, [])(url)
    assert publisher.run(tmp_path, now=NOW + 480, node_fetcher=busy)['published']


def test_sudden_loss_keeps_the_last_guide_for_a_while(tmp_path):
    setup(tmp_path, count=5)
    ingestion.run(tmp_path, now=NOW)
    first = publisher.run(tmp_path, now=NOW, node_fetcher=public_fetch(tmp_path, []))
    assert first['lastPublishedChannelCount'] == 5
    with epg.database(tmp_path) as conn:
        conn.execute("UPDATE epg_mapping_approvals SET revoked=1 WHERE channel_id IN ('c1','c2')")
    held = publisher.run(tmp_path, now=NOW + 600, node_fetcher=lambda _: pytest.fail('held back'))
    assert (held['state'], held['error'], held['heldSince']) == ('held', 'coverage_drop_held', NOW + 600)
    assert active(tmp_path)['version'] == first['version']
    with epg.database(tmp_path) as conn:
        conn.execute("UPDATE epg_mapping_approvals SET revoked=0 WHERE channel_id='c1'")
    assert publisher.run(tmp_path, now=NOW + 1200, node_fetcher=public_fetch(tmp_path, []))['lastPublishedChannelCount'] == 4


def test_a_lasting_loss_is_published_in_the_end(tmp_path, monkeypatch):
    monkeypatch.setattr(publisher, 'HELD_SECONDS', 900)
    setup(tmp_path, count=5)
    ingestion.run(tmp_path, now=NOW)
    publisher.run(tmp_path, now=NOW, node_fetcher=public_fetch(tmp_path, []))
    with epg.database(tmp_path) as conn:
        conn.execute("UPDATE epg_mapping_approvals SET revoked=1 WHERE channel_id IN ('c1','c2')")
    states = [publisher.run(tmp_path, now=NOW + 600 * n, node_fetcher=public_fetch(tmp_path, []))['state'] for n in (1, 2, 3)]
    assert states == ['held', 'held', 'published']


def test_a_channel_that_runs_out_soon_is_left_out(tmp_path, monkeypatch):
    """Clients refuse the whole guide once one channel has nothing left to come."""
    setup(tmp_path, count=2)
    ingestion.run(tmp_path, now=NOW)
    with epg.database(tmp_path) as conn:
        last = {r[0]: r[1] for r in conn.execute('SELECT channel_id,max(starts) FROM epg_programmes GROUP BY channel_id')}
        short = sorted(last)[0]
        conn.execute('UPDATE epg_programmes SET starts=starts+36000,stops=stops+36000 WHERE channel_id<>? AND starts>?', (short, NOW))
    monkeypatch.setattr(publisher, 'RUNWAY_SECONDS', last[short] - NOW)
    result = publisher.run(tmp_path, now=NOW, node_fetcher=public_fetch(tmp_path, []))
    assert (result['state'], result['lastPublishedChannelCount']) == ('published', 1)


def test_a_held_guide_is_replaced_before_a_channel_in_it_runs_out(tmp_path, monkeypatch):
    setup(tmp_path, count=5)
    ingestion.run(tmp_path, now=NOW)
    monkeypatch.setattr(publisher, 'RUNWAY_SECONDS', 0)
    first = publisher.run(tmp_path, now=NOW, node_fetcher=public_fetch(tmp_path, []))
    with epg.database(tmp_path) as conn:
        assert first['runsOutAt'] == conn.execute(
            'SELECT min(m) FROM (SELECT max(starts) AS m FROM epg_programmes GROUP BY channel_id)').fetchone()[0]
        conn.execute("UPDATE epg_mapping_approvals SET revoked=1 WHERE channel_id IN ('c1','c2')")
    assert publisher.run(tmp_path, now=NOW + 600, node_fetcher=public_fetch(tmp_path, []))['state'] == 'held'
    monkeypatch.setattr(publisher, 'HELD_MARGIN', first['runsOutAt'] - NOW - 1200)
    assert publisher.run(tmp_path, now=NOW + 1200, node_fetcher=public_fetch(tmp_path, []))['state'] == 'published'
