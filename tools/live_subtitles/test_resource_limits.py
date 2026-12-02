import json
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
