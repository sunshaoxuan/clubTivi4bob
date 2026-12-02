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
            (76, DiscoveryDeferred, 'subtitle_provider_memory_error_unknown'),
            (81, DiscoveryDeferred, 'subtitle_provider_memory_error_imports'),
            (82, DiscoveryDeferred, 'subtitle_provider_memory_error_tls'),
            (83, DiscoveryDeferred, 'subtitle_provider_memory_error_download'),
            (84, DiscoveryDeferred, 'subtitle_provider_memory_error_parse'),
            (85, DiscoveryDeferred, 'subtitle_provider_memory_error_cache'),
            (86, DiscoveryDeferred, 'subtitle_provider_memory_error_persist'),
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

    def test_memory_phase_uses_innermost_whitelisted_frame(self):
        cases = (
            ('importlib._bootstrap', '_find_and_load', 81),
            ('ssl', 'create_default_context', 82),
            ('subtitle_catalog', 'read', 83),
            ('subtitle_catalog', 'parse_srt', 84),
            ('subtitle_cache', 'load', 85),
            ('subtitle_cache', 'persist_blob', 86),
            ('subtitle_cache', 'unsupported_fixture', 76),
            ('private_fixture_module', 'persist_blob', 76),
        )
        secret = 'https://private.invalid/path?token=fixture-secret'
        for module, function, expected in cases:
            with self.subTest(stage=expected):
                scope = {'__name__': module, 'payload': secret}
                exec(compile(f'def {function}():\n    raise MemoryError(payload)\n', secret, 'exec'), scope)
                with patch.object(discovery_worker, 'run_discovery', scope[function]):
                    self.assertEqual(discovery_worker.main(), expected)

        from subtitle_catalog import read
        scope = {'__name__': 'ssl', 'payload': secret}
        exec(compile('def create_default_context():\n    raise MemoryError(payload)\n', secret, 'exec'), scope)
        with patch('subtitle_catalog._tls_context', None), \
                patch('subtitle_catalog.ssl.create_default_context', scope['create_default_context']), \
                patch.object(discovery_worker, 'run_discovery',
                             lambda: read('https://www.subtitlecat.com/subs/fixture.html')):
            self.assertEqual(discovery_worker.main(), 82)

    def test_worker_process_does_not_print_sensitive_memory_failure(self):
        fixture = """import discovery_worker
namespace = {'__name__': 'subtitle_cache', 'secret': 'https://private.invalid/sub.srt?token=fixture-secret'}
exec(compile('def persist_blob():\\n    raise MemoryError(secret)\\n', namespace['secret'], 'exec'), namespace)
discovery_worker.run_discovery = namespace['persist_blob']
raise SystemExit(discovery_worker.main())
"""
        result = subprocess.run([sys.executable, '-c', fixture], cwd=Path(__file__).parent,
                                capture_output=True, timeout=10, check=False)
        self.assertEqual(result.returncode, 86)
        self.assertEqual((result.stdout, result.stderr), (b'', b''))
