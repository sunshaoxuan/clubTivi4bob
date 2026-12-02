import json
import platform
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

from resource_limits import BoundedExecutor, DiscoveryDeferred, clock_event, collect_workspaces, workspace, write_workspace


class ResourceLimitsTests(unittest.TestCase):
    def test_cancelled_queue_entry_releases_admission_capacity(self):
        pool = BoundedExecutor(1, 1, 'fixture')
        ready = threading.Event()
        try:
            running = pool.submit(ready.wait, 5)
            pending = pool.submit(lambda: None)
            with self.assertRaisesRegex(DiscoveryDeferred, 'queue_full'):
                pool.submit(lambda: None)
            self.assertTrue(pending.cancel())
            new = pool.submit(lambda: 42)
            ready.set()
            self.assertTrue(running.result(timeout=5))
            self.assertEqual(new.result(timeout=5), 42)
        finally:
            ready.set()
            pool.executor.shutdown()

    def test_workspace_reclaims_a_crashed_process_and_preserves_live_owner(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            command = """from pathlib import Path
import os, sys
from resource_limits import workspace
with workspace(Path(sys.argv[1]), slots=1) as path:
    (path / 'partial').write_bytes(b'uncommitted')
    print('ready', flush=True)
    sys.stdin.readline()
    os._exit(9)
"""
            with subprocess.Popen([sys.executable, '-c', command, directory],
                                  cwd=Path(__file__).parent, stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE, text=True) as child:
                self.assertEqual(child.stdout.readline().strip(), 'ready')
                with self.assertRaisesRegex(DiscoveryDeferred, 'workspaces_busy'):
                    with workspace(root, slots=1):
                        self.fail('live workspace was admitted twice')
                self.assertEqual(collect_workspaces(root, slots=1), 0)
                self.assertTrue((root / 'slot-0' / 'partial').exists())
                child.stdin.write('\n')
                child.stdin.flush()
                self.assertEqual(child.wait(timeout=5), 9)
            self.assertEqual(collect_workspaces(root, slots=1), 1)
            with workspace(root, slots=1) as path:
                self.assertEqual(list(path.iterdir()), [])
            self.assertFalse(path.exists())

    def test_workspace_budget_and_exception_cleanup(self):
        with tempfile.TemporaryDirectory() as directory, patch('resource_limits.WORKSPACE_BYTES', 4):
            with self.assertRaisesRegex(DiscoveryDeferred, 'workspace_budget'):
                with workspace(Path(directory), slots=1) as path:
                    write_workspace(path / 'first', b'1234')
                    write_workspace(path / 'second', b'!')
            self.assertFalse(path.exists())

    def test_log_rotation_bounds_files_and_omits_token(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for index in range(25):
                clock_event(root, 'fixture', {'session': 'private-token', 'count': index}, max_bytes=132, copies=2)
            files = list(root.glob('*.jsonl*'))
            self.assertEqual(len(files), 3)
            for path in files:
                self.assertLessEqual(path.stat().st_size, 132)
                for line in path.read_text().splitlines():
                    self.assertNotIn('session', json.loads(line))

    def test_blob_collection_protects_indexed_content_and_inflight_cache(self):
        from subtitle_cache import SubtitleCache

        ticks = [1000]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            cache = SubtitleCache(root, clock=lambda: ticks[0])
            used, orphan = 'a' * 64, 'b' * 64
            for digest in (used, orphan):
                (root / 'blobs' / (digest + '.srt')).write_bytes(b'fixture')
            with cache.locked('fixture') as folder:
                (folder / 'index.json').write_text(json.dumps({'resources': [{'sha256': used}]}))
                self.assertEqual(cache.collect()['reason'], 'cache_in_use')
            self.assertEqual(cache.collect(grace=10)['files'], 0)
            ticks[0] += 10
            self.assertEqual(cache.collect(grace=10, byte_limit=1)['reason'], 'byte_limit')
            self.assertEqual(cache.collect(grace=10)['files'], 1)
            self.assertTrue((root / 'blobs' / (used + '.srt')).exists())

    def test_index_metadata_is_lazy_and_active_body_pin_blocks_collection(self):
        from subtitle_cache import CachedCues, SubtitleCache, decode_body
        from subtitle_variants import SubtitleVariants
        from test_subtitle_cache import candidate

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            cache = SubtitleCache(root / 'cache', clock=lambda: 1000)
            download = root / 'download'
            download.mkdir()
            programme = {'title': 'The Movie', 'year': 2001}
            with cache.locked('fixture') as index:
                cache.store(index, programme, [candidate(['en', 'fr'])], download, searched=True)
                decode_body.cache_clear()
                rows, _ = cache.load(index, lazy=True)
                cues = rows[0]['tracks']['en']
                self.assertIsInstance(cues, CachedCues)
                self.assertTrue(SubtitleVariants(rows).choices(None))
                self.assertEqual(decode_body.cache_info().misses, 0)
                self.assertTrue(list(cues))
                self.assertEqual(decode_body.cache_info().misses, 1)
                (index / 'index.json').unlink()
            pin = cues.shared_pin()
            self.assertIs(pin, cues.shared_pin())
            cache.collect(grace=0)
            self.assertTrue(cues.path.exists())
            del pin
            cache.collect(grace=0)
            self.assertFalse(cues.path.exists())

    def test_legacy_inventory_is_bounded_and_leaves_unleased_data_untouched(self):
        from resource_limits import audit_legacy_workspaces

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            prior = root / 'channel' / 'discovery' / ('a' * 32)
            prior.mkdir(parents=True)
            (prior.parent / ('b' * 32)).symlink_to(prior)
            self.assertEqual(audit_legacy_workspaces(root)['legacyWorkspaces'], 1)
            self.assertTrue(audit_legacy_workspaces(root, scan_limit=1)['legacyScanLimited'])
            self.assertTrue(prior.is_dir())

    @unittest.skipUnless(sys.platform == 'linux', 'Linux discovery worker RLIMIT_AS contract')
    def test_isolated_service_worker_reads_existing_cache_without_outbound_access(self):
        from subtitle_cache import CachedCues, SubtitleCache
        from test_subtitle_cache import candidate

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            cache = SubtitleCache(root / 'cache')
            programme = {'title': 'Film', 'year': 2003, 'imdbId': 'tt1234567'}
            download = root / 'download'
            download.mkdir()
            with cache.locked(cache.identity(programme)) as folder:
                cache.store(folder, programme, [candidate()], download, searched=True)
            with patch('subtitle_cache.ensure_discovery_headroom'):
                result = cache.discover_for_service(programme, requested_language='fr')
            self.assertIsInstance(result[0]['tracks']['fr'], CachedCues)
            self.assertEqual(len(result[0]['tracks']['fr']), 3)

    @unittest.skipUnless(sys.platform == 'linux', 'Linux discovery worker RLIMIT_AS contract')
    def test_worker_address_space_limit_is_enforced_by_the_os(self):
        test = """from discovery_worker import limit_memory, MEMORY_LIMIT
limit_memory()
from scrapling.parser import Selector
assert Selector(b'<a href="/subs/fixture.html">Fixture</a>').css('a')[0].get_all_text() == 'Fixture'
try:
    bytearray(MEMORY_LIMIT + 1)
except MemoryError:
    raise SystemExit(0)
raise SystemExit(1)
"""
        result = subprocess.run([sys.executable, '-c', test], cwd=Path(__file__).parent,
                                timeout=10, check=False)
        self.assertEqual(result.returncode, 0)

    def test_collector_fails_closed_on_incomplete_index_scan(self):
        from subtitle_cache import SubtitleCache

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            cache = SubtitleCache(root, clock=lambda: 1000)
            orphan = root / 'blobs' / ('a' * 64 + '.srt')
            orphan.write_bytes(b'fixture')
            with patch('subtitle_cache.MAX_SCAN_ENTRIES', 0):
                self.assertEqual(cache.collect(grace=0)['reason'], 'index_scan_limit')
            self.assertTrue(orphan.exists())

    def test_discovery_reserves_headroom_under_real_service_limit(self):
        from resource_limits import ensure_discovery_headroom

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            group = root / 'bobtv.service'
            group.mkdir()
            membership = root / 'membership'
            membership.write_text('0::/bobtv.service\n')
            (group / 'memory.max').write_text(str(512 << 20))
            current = group / 'memory.current'
            current.write_text(str(352 << 20))
            ensure_discovery_headroom(root, membership)
            current.write_text(str((352 << 20) + 1))
            with self.assertRaisesRegex(DiscoveryDeferred, 'subtitle_service_memory_pressure'):
                ensure_discovery_headroom(root, membership)

    @unittest.skipUnless(sys.platform == 'linux' and platform.libc_ver()[0] == 'glibc',
                         'Linux glibc discovery worker address-space regression')
    def test_cold_discovery_with_parallel_native_parsing_fits_worker_limit(self):
        from subtitle_cache import SubtitleCache

        fixture = """import io, socket, ssl, threading
from unittest.mock import patch
from discovery_worker import main

barrier = threading.Barrier(8, timeout=5)
contexts = []

def read(url):
    if 'index.php?' in url:
        return ''.join(
            f'<a href="/subs/{n}.html">Fixture Film 2003 Edition {n}</a>'
            for n in range(8)
        ).encode()
    if url.endswith('.html'):
        barrier.wait()
        return b'<a id="download_en" href="/fixture.srt">Download</a>' + b'<p>fixture listing</p>' * 11000
    if url.endswith('/fixture.srt'):
        return (b'1\\n00:00:01,000 --> 00:00:02,000\\nOne\\n\\n'
                b'2\\n00:00:03,000 --> 00:00:04,000\\nTwo\\n\\n'
                b'3\\n00:00:05,000 --> 00:00:06,000\\nThree\\n')
    raise AssertionError('unexpected fixture URL')

class Response(io.BytesIO):
    def geturl(self):
        return self.url

def opener(redirect, https):
    context = https._context
    assert context.check_hostname and context.verify_mode == ssl.CERT_REQUIRED
    contexts.append(context)
    class FixtureOpener:
        def open(self, request, timeout):
            assert request.get_header('Authorization') is None
            response = Response(read(request.full_url))
            response.url = request.full_url
            return response
    return FixtureOpener()

with patch.object(socket.socket, 'connect', side_effect=AssertionError('offline fixture')), \\
        patch('subtitle_catalog.build_opener', opener), \\
        patch('subtitle_cache.resolve_identity', side_effect=lambda programme, _: programme):
    status = main()
    if not status:
        assert len(contexts) == 10 and len({id(context) for context in contexts}) == 1
    raise SystemExit(status)
"""
        real_run = subprocess.run

        def run_fixture(command, **kwargs):
            self.assertEqual(kwargs['env']['MALLOC_ARENA_MAX'], '1')
            kwargs['timeout'] = 10
            return real_run([command[0], '-c', fixture], cwd=Path(__file__).parent, **kwargs)

        with tempfile.TemporaryDirectory() as directory:
            cache = SubtitleCache(Path(directory))
            programme = {'title': 'Fixture Film', 'year': 2003}
            with patch('subtitle_cache.ensure_discovery_headroom'), \
                    patch('subtitle_cache.resolve_identity', return_value=programme), \
                    patch('subtitle_cache.subprocess.run', run_fixture):
                rows = cache.discover_for_service(programme, requested_language='en')
            self.assertTrue(rows)
            self.assertEqual([cue['text'] for cue in rows[0]['tracks']['en']], ['One', 'Two', 'Three'])
