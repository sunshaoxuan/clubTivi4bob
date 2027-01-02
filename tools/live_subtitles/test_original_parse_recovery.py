import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path
from subtitle_cache import discovery_aliases, release_matches, SubtitleCache, DiscoveryDeferred
from types import SimpleNamespace


class OriginalRecovery(unittest.TestCase):
    film = dict(title='The Long Journey', year=2002, imdbId='tt1234567',
                identityEvidence='exact_unique_title_metadata_pending_audio_verification')

    def test_article_keeps_id_title_and_year(self):
        f = self.film
        self.assertIn('Long Journey, The', discovery_aliases(f, ()))
        self.assertFalse(discovery_aliases(dict(f, imdbId=None), ()))
        for label, expected in [('Long Journey, The (2002)', True),
                                ('Long Journey The 2002', False),
                                ('Long Journey, The 2022', False),
                                ('Long Journey, The Sequel 2002', False),
                                ('Long Journey 2002', False)]:
            for imdb in [None, 'tt1111111', f['imdbId']]:
                self.assertEqual(release_matches(f, imdb, label, f['title'], 2002),
                                 expected and imdb == f['imdbId'])

    def test_parse_limit_recovers_once_in_fresh_worker(self):
        with tempfile.TemporaryDirectory() as d, patch('subtitle_cache.ensure_discovery_headroom') as check, \
                patch('subtitle_cache.subprocess.run', side_effect=[SimpleNamespace(returncode=84), SimpleNamespace(returncode=0)]) as run:
            import json
            cache = SubtitleCache(Path(d))
            with patch.object(cache, '_admitted_service_cache', side_effect=[[], [{'tracks': {'en': [1]}}]]):
                self.assertEqual(cache.discover_for_service(self.film, requested_language='zh-CN'), [{'tracks': {'en': [1]}}])
            self.assertEqual(check.call_count, 2)
            self.assertEqual(json.loads(run.call_args.kwargs['input'])['options'],
                             {'requested_language':'en','recover_original':True})

    def test_no_recursive_repair_or_unverified_lookup(self):
        for status, film, opts in [(84,self.film,dict(recover_original=True)),(84,self.film,dict(refresh=True)),
                                  (84,dict(self.film,identityEvidence=None),{}),(82,self.film,{})]:
            with tempfile.TemporaryDirectory() as d, patch('subtitle_cache.ensure_discovery_headroom'), \
                    patch('subtitle_cache.subprocess.run',return_value=SimpleNamespace(returncode=status)) as run:
                cache = SubtitleCache(Path(d))
                with self.assertRaises(DiscoveryDeferred):
                    cache.discover_for_service(film, **opts)
                self.assertEqual(run.call_count, 1)

    def test_download_memory_error_retries_only_verified_original(self):
        import json
        for fallback in (0, 83):
            with self.subTest(fallback=fallback), tempfile.TemporaryDirectory() as d, \
                    patch('subtitle_cache.ensure_discovery_headroom'), \
                    patch('subtitle_cache.subprocess.run', side_effect=[
                        SimpleNamespace(returncode=83), SimpleNamespace(returncode=fallback)]) as run:
                cache = SubtitleCache(Path(d))
                with patch.object(cache, '_admitted_service_cache', return_value=[]):
                    with self.assertRaisesRegex(DiscoveryDeferred, 'memory_error_download'):
                        cache.discover_for_service(self.film)
                self.assertEqual(run.call_count, 2)
                self.assertEqual(json.loads(run.call_args.kwargs['input'])['options'],
                                 {'requested_language':'en','recover_original':True})
