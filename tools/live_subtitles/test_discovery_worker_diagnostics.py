import signal
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import discovery_worker
from resource_limits import DiscoveryDeferred
from subtitle_cache import SubtitleCache


class DiscoveryWorkerDiagnosticTests(unittest.TestCase):
    def test_worker_translates_only_reviewed_failures_to_exit_status(self):
        cases = (
            (MemoryError('synthetic private diagnostic'), 76),
            (DiscoveryDeferred('subtitle_workspaces_busy'), 77),
            (DiscoveryDeferred('subtitle_workspace_budget'), 78),
            (DiscoveryDeferred('subtitle_download_queue_full'), 79),
            (DiscoveryDeferred('subtitle_index_size_limit'), 80),
            (DiscoveryDeferred('private-' * 10000), 75),
            (DiscoveryDeferred({'private': 'fixture'}), 75),
            (ValueError('synthetic private diagnostic'), 1),
        )
        for error, expected in cases:
            with self.subTest(status=expected), patch.object(discovery_worker, 'run_discovery', side_effect=error):
                self.assertEqual(discovery_worker.main(), expected)

    def test_parent_accepts_fixed_statuses_and_rejects_unknown_status(self):
        cases = (
            (75, DiscoveryDeferred, 'subtitle_provider_process_deferred'),
            (76, DiscoveryDeferred, 'subtitle_provider_memory_error'),
            (77, DiscoveryDeferred, 'subtitle_workspaces_busy'),
            (78, DiscoveryDeferred, 'subtitle_workspace_budget'),
            (79, DiscoveryDeferred, 'subtitle_download_queue_full'),
            (80, DiscoveryDeferred, 'subtitle_index_size_limit'),
            (-signal.SIGKILL, DiscoveryDeferred, 'subtitle_provider_signal_kill'),
            (-signal.SIGTERM, DiscoveryDeferred, 'subtitle_provider_signal_term'),
            (-signal.SIGUSR1, DiscoveryDeferred, 'subtitle_provider_signal_other'),
            (1, RuntimeError, 'subtitle_provider_process_failed'),
            (255, RuntimeError, 'subtitle_provider_process_invalid_status'),
        )
        self.assertIsNone(discovery_worker.check_worker_status(0))
        for status, error, reason in cases:
            with self.subTest(status=status), self.assertRaises(error) as caught:
                discovery_worker.check_worker_status(status)
            self.assertEqual(str(caught.exception), reason)
            self.assertLessEqual(len(str(caught.exception).encode('ascii')), 48)

    def test_service_discards_all_child_text_and_classifies_real_signal(self):
        real_run = subprocess.run
        script = """import os, signal, sys
sys.stdin.read()
os.write(1, b'private-fixture' * 20000)
os.write(2, b'private-fixture' * 20000)
os.kill(os.getpid(), signal.SIGTERM)
"""

        def run_fixture(command, **kwargs):
            self.assertEqual(kwargs['stdout'], subprocess.DEVNULL)
            self.assertEqual(kwargs['stderr'], subprocess.DEVNULL)
            result = real_run([sys.executable, '-c', script], **kwargs)
            self.assertIsNone(result.stdout)
            self.assertIsNone(result.stderr)
            return result

        with tempfile.TemporaryDirectory() as root:
            cache = SubtitleCache(Path(root))
            with patch('subtitle_cache.ensure_discovery_headroom'), patch('subtitle_cache.subprocess.run', run_fixture):
                with self.assertRaisesRegex(DiscoveryDeferred, '^subtitle_provider_signal_term$'):
                    cache.discover_for_service({})
