"""The guide is read for the channels being watched, and is given back afterwards."""
import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import threading
import time
import tracemalloc
import unittest
from unittest.mock import patch

import service
from multi_client_clock import MultiTextHub
from programme_guide import ProgrammeGuide
from resource_limits import InUse


def programme(channel, start, stop, title='节目 🎬', **facts):
    return dict(channelId=channel, title=title, startUtc=start, stopUtc=stop, sourceId='xmltv',
                originalChannelId=channel, provenance=facts)


class GuideOnDemandTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        environment = patch.dict(os.environ, BOBTV_SUBTITLE_SNAPSHOT_ROOT=str(self.root))
        environment.start()
        self.addCleanup(environment.stop)
        network = patch('service.public_read', side_effect=AssertionError('unexpected network'))
        network.start()
        self.addCleanup(network.stop)
        service.unload_snapshots()
        self.now = int(time.time())
        self.programmes = service.ChannelProgrammes()

    def publish(self, rows, corrupt=False):
        raw = gzip.compress(json.dumps(dict(channels=[dict(id='a')], programmes=rows, schemaVersion=1),
                                       ensure_ascii=False).encode())
        digest = hashlib.sha256(raw).hexdigest()
        snapshots = self.root / 'epg' / 'public' / 'snapshots'
        snapshots.mkdir(parents=True, exist_ok=True)
        (snapshots / (digest + '.json.gz')).write_bytes(b'corrupt' if corrupt else raw)
        connection = sqlite3.connect(self.root / 'epg' / 'epg.sqlite3')
        with connection:
            connection.executescript('''CREATE TABLE IF NOT EXISTS epg_publication_state(id INTEGER PRIMARY KEY,audit_id INTEGER);
                CREATE TABLE IF NOT EXISTS epg_publication_manifests(audit_id INTEGER,manifest TEXT);
                CREATE TABLE IF NOT EXISTS epg_publication_audit(id INTEGER PRIMARY KEY,version TEXT,sha256 TEXT);''')
            audit = connection.execute('INSERT INTO epg_publication_audit(version,sha256) VALUES(?,?)', (digest, digest)).lastrowid
            connection.execute('INSERT INTO epg_publication_manifests VALUES(?,?)',
                               (audit, json.dumps(dict(version=digest, sha256=digest))))
            connection.execute('INSERT OR REPLACE INTO epg_publication_state VALUES(1,?)', (audit,))
        connection.close()

    def reads(self):
        return patch('service.array_items', wraps=service.array_items)

    def test_only_the_requested_channel_is_held_and_read_once(self):
        mine = [programme('a', self.now - 60, self.now + 60), programme('a', self.now + 60, self.now + 900)]
        self.publish([programme('a', self.now - 900, self.now - 60), *mine,
                      *[programme(f'other-{i}', self.now, self.now + 60) for i in range(500)]])
        self.assertEqual(self.programmes.held, {})
        with self.reads() as reads:
            self.assertEqual(self.programmes('a'), mine)
            self.assertEqual(self.programmes('a'), mine)
            self.assertEqual(self.programmes('unknown'), [])
            self.assertEqual(self.programmes('unknown'), [])
        self.assertEqual(reads.call_count, 2)
        self.assertEqual({channel: len(entry['rows']) for channel, entry in self.programmes.held.items()},
                         dict(a=2, unknown=0))

    def test_unused_channels_are_unloaded_and_can_be_read_again(self):
        self.publish([programme(c, self.now, self.now + 9000) for c in 'ab'])
        self.programmes('a'), self.programmes('b')
        clock = time.monotonic()
        with patch('service.time.monotonic', return_value=clock + 40):
            self.programmes('b')
        with patch('service.time.monotonic', return_value=clock + 70):
            self.programmes.unload()
            self.assertEqual(list(self.programmes.held), ['b'])
            self.assertEqual(len(self.programmes('a')), 1)

    def test_ended_programmes_are_unloaded_at_once(self):
        self.publish([programme('a', self.now, self.now + 60), programme('a', self.now + 60, self.now + 90)])
        self.programmes('a')
        with patch('service.time.time', return_value=self.now + 60), self.reads() as reads:
            self.programmes.unload()
            self.assertEqual([row['stopUtc'] for row in self.programmes.held['a']['rows']], [self.now + 90])
            self.programmes('a')
        with patch('service.time.time', return_value=self.now + 90):
            self.programmes.unload()
            self.assertEqual(self.programmes.held['a']['rows'], [])
        reads.assert_not_called()

    def test_new_publication_replaces_every_watched_channel_in_one_read(self):
        self.publish([programme(c, self.now, self.now + 900, 'old') for c in 'abc'])
        self.programmes('a'), self.programmes('b')
        self.publish([programme(c, self.now, self.now + 900, 'new') for c in 'abc'])
        with self.reads() as reads:
            self.assertEqual([self.programmes(c)[0]['title'] for c in 'ab'], ['new', 'new'])
        self.assertEqual(reads.call_count, 1)
        self.assertEqual(sorted(self.programmes.held), ['a', 'b'])

    def test_damaged_publication_is_refused_and_never_held(self):
        self.publish([programme('a', self.now, self.now + 900)], corrupt=True)
        with self.assertRaisesRegex(ValueError, 'local_snapshot_checksum'):
            self.programmes('a')
        self.assertEqual(self.programmes.held, {})

    def test_channel_already_held_does_not_wait_for_another_being_read(self):
        self.publish([programme(c, self.now, self.now + 900) for c in 'ab'])
        self.programmes('a')
        started, release, original = threading.Event(), threading.Event(), service.array_items
        def slow(*args):
            started.set()
            release.wait(5)
            return original(*args)
        with patch('service.array_items', side_effect=slow):
            reader = threading.Thread(target=self.programmes, args=('b',))
            reader.start()
            self.assertTrue(started.wait(5))
            before = time.monotonic()
            self.assertEqual(len(self.programmes('a')), 1)
            self.assertLess(time.monotonic() - before, 1)
            release.set()
            reader.join()

    def test_simultaneous_viewers_of_one_channel_cause_one_read(self):
        self.publish([programme('a', self.now, self.now + 900)])
        with self.reads() as reads:
            threads = [threading.Thread(target=self.programmes, args=('a',)) for _ in range(12)]
            for thread in threads: thread.start()
            for thread in threads: thread.join()
        self.assertEqual(reads.call_count, 1)

    def test_reading_a_large_guide_needs_little_memory(self):
        self.publish([programme(f'channel-{i // 20}', self.now, self.now + 900, f'{i} 很长的节目名称 🎬 ' * 4)
                      for i in range(40000)])
        tracemalloc.start()
        try:
            self.assertEqual(len(self.programmes('channel-7')), 20)
            held, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        self.assertLess(peak, 12 * 1024 * 1024)
        self.assertLess(held, 1024 * 1024)

    def test_reader_matches_the_ordinary_parser_at_every_chunk_boundary(self):
        rows = [dict(n=123456, f=-1.5e3, t='é"\\ 🎬 "programmes":[', nested=dict(programmes=[1, {}])), 12, [], {}, None, 'x', 345]
        for value in (dict(a=[1, 23], count=12345, b=dict(programmes=[9]), empty=[], programmes=rows, z=1),
                      dict(programmes=[], z=1)):
            for text in (json.dumps(value), json.dumps(value, ensure_ascii=False, separators=(',', ':')), json.dumps(value, indent=1)):
                for size in (1, 2, 3, 7, 1 << 18):
                    class Pieces(io.TextIOWrapper):
                        def read(self, _):return super().read(size)
                    with patch('service.io.TextIOWrapper', Pieces):
                        self.assertEqual(list(service.array_items(io.BytesIO(text.encode()), 'programmes')), value['programmes'])

    def test_reader_refuses_incomplete_or_other_documents(self):
        for text in ('', '{', '{"programmes":[1,2', '{"programmes":[1 2]}', '{"other":[1]}', '[1]', '{"programmes":[{"a":'):
            with self.assertRaises(ValueError, msg=text):
                list(service.array_items(io.BytesIO(text.encode()), 'programmes'))
        with patch('service.SNAPSHOT_LIMIT', 50), self.assertRaisesRegex(ValueError, 'decoded_limit'):
            list(service.array_items(io.BytesIO(json.dumps(dict(programmes=['x' * 60])).encode()), 'programmes'))

    def test_catalogue_is_unloaded_when_idle_and_returns_on_the_next_request(self):
        catalogue = dict(channels=[dict(id='a', routes=[dict(url='https://example.org/a.m3u8')])])
        guide = ProgrammeGuide()
        with patch('programme_guide.snapshot', return_value=catalogue) as reads:
            guide.channel('https://example.org/a.m3u8')
            self.assertFalse(guide.unload_idle())
            with patch('programme_guide.time.monotonic', return_value=time.monotonic() + 61):
                self.assertTrue(guide.unload_idle())
                self.assertFalse(guide.unload_idle())
            self.assertIsNone(guide.catalog)
            self.assertEqual((guide.indexed_catalog, guide.route_index), (None, {}))
            self.assertEqual(guide.channel('https://example.org/a.m3u8')['id'], 'a')
        self.assertEqual(reads.call_count, 2)


class InUseTests(unittest.TestCase):
    def free(self, path):
        other = InUse(path)
        other.touch()
        taken = other.file is not None
        other.LINGER_SECONDS = -1
        other.expire()
        return taken

    def test_mark_lasts_from_the_request_until_a_while_after_the_last_viewer(self):
        class Guide:
            def resolve(self, source, context):raise ValueError('unbound_public_route')
        with tempfile.TemporaryDirectory() as root:
            hub = MultiTextHub(root, None, Guide(), maintenance=False)
            mark = Path(root) / 'in-use.lock'
            hub.release_idle()
            self.assertFalse(mark.exists())
            # Also while the programme is still being looked up.
            with self.assertRaises(ValueError):
                hub.create('source', None, 'en')
            self.assertFalse(self.free(mark))
            clock = time.monotonic()
            hub.channels['a'] = type('Child', (), dict(sessions=dict(token={})))()
            with patch('resource_limits.time.monotonic', return_value=clock + 500):
                hub.release_idle()
            hub.channels.clear()
            with patch('resource_limits.time.monotonic', return_value=clock + 550):
                hub.release_idle()
                self.assertFalse(self.free(mark))
            with patch('resource_limits.time.monotonic', return_value=clock + 561):
                hub.release_idle()
            self.assertTrue(self.free(mark))

    def test_mark_that_cannot_be_written_does_not_stop_subtitles(self):
        class Guide:
            def resolve(self, source, context):raise ValueError('unbound_public_route')
        with tempfile.TemporaryDirectory() as root:
            hub = MultiTextHub(root, None, Guide(), maintenance=False)
            hub.in_use = InUse(Path(root) / 'missing' / 'in-use.lock')
            with self.assertRaisesRegex(ValueError, 'unbound_public_route'):
                hub.create('source', None, 'en')


if __name__ == '__main__':
    unittest.main()
