"""The actual generic hub admits film identity independently of channel branding."""
import json
import tempfile
import time
from unittest.mock import patch

import unittest
from multi_client_clock import MultiTextHub
from programme_guide import ProgrammeGuide

SOURCE = 'https://media.example.org/published/movie.m3u8'
TITLE = 'Synthetic Feature'


def run_hub(kind, *, ambiguous=False, conflicting_type=None, programme_type=None):
    now = int(time.time())
    catalogue = {'channels': [{'id': 'published-fixture', 'routes': [{'url': SOURCE}]}]}
    programmes = [{'channelId': 'published-fixture', 'sourceId': 'approved-xmltv-fixture',
                   'originalChannelId': 'fixture', 'title': TITLE,
                   'startUtc': now - 60, 'stopUtc': now + 3600, 'provenance': {}}]
    if programme_type:
        programmes[0]['provenance']['programmeType'] = programme_type
    metadata = [{'id': 'tt1234567', 'qid': kind, 'l': TITLE, 'y': 2020}]
    if ambiguous:
        metadata.append({'id': 'tt7654321', 'qid': kind, 'l': TITLE, 'y': 2021})
    if conflicting_type:
        metadata.append({'id': 'tt7654321', 'qid': conflicting_type, 'l': TITLE, 'y': 2020})
    calls = []

    class Cache:
        def get_or_discover(self, programme, *args, **kwargs):
            calls.append(programme)
            return []

    with tempfile.TemporaryDirectory() as root, \
            patch('programme_guide.snapshot', return_value=catalogue), \
            patch('programme_guide.channel_programmes', return_value=programmes), \
            patch('programme_guide.public_read', return_value=json.dumps({'d': metadata}).encode()), \
            patch('programme_guide.film_alias', return_value=None):
        hub = MultiTextHub(root, Cache(), maintenance=False)
        try:
            token = hub.create(SOURCE, None, 'en', ['clientClockV1'])
            child = hub.owner(token)
            child.discovery_thread.result(timeout=3)
            return bool(child.programme['searchable']), calls
        finally:
            hub.close()


class GenericEpgDiscoveryTypes(unittest.TestCase):
    def assert_film_type_reaches_discovery(self, kind):
        searchable, calls = run_hub(kind)
        self.assertTrue(searchable)
        self.assertTrue(calls)
        self.assertTrue(all(row['imdbId'] == 'tt1234567' and row['year'] == 2020 for row in calls))

    def test_movie_reaches_discovery(self):
        self.assert_film_type_reaches_discovery('movie')

    def test_television_film_reaches_discovery(self):
        self.assert_film_type_reaches_discovery('tvMovie')

    def test_direct_video_film_reaches_discovery(self):
        self.assert_film_type_reaches_discovery('video')

    def test_series_without_episode_identity_is_not_misidentified_as_a_film(self):
        searchable, calls = run_hub('tvSeries')
        self.assertFalse(searchable)
        self.assertEqual(calls, [])

    def test_same_title_remakes_remain_unresolved(self):
        searchable, calls = run_hub('movie', ambiguous=True)
        self.assertFalse(searchable)
        self.assertEqual(calls, [])

    def test_same_named_series_and_film_are_not_resolved_by_filtering_out_the_series(self):
        searchable, calls = run_hub('tvSeries', conflicting_type='movie')
        self.assertFalse(searchable)
        self.assertEqual(calls, [])

    def test_same_named_episode_and_film_require_more_programme_facts(self):
        searchable, calls = run_hub('tvEpisode', conflicting_type='movie')
        self.assertFalse(searchable)
        self.assertEqual(calls, [])

    def test_same_name_podcast_does_not_block_video_search(self):
        for audio in ('podcastSeries', 'podcastEpisode'):
            with self.subTest(audio=audio):
                searchable, calls = run_hub('movie', conflicting_type=audio)
                self.assertTrue(searchable)
                self.assertTrue(calls)
                self.assertTrue(all(row['imdbId'] == 'tt1234567' for row in calls))

    def test_published_film_type_distinguishes_series_but_not_remakes(self):
        searchable, calls = run_hub('movie', conflicting_type='tvSeries', programme_type='movie')
        self.assertTrue(searchable and calls)
        self.assertEqual(run_hub('movie', ambiguous=True, programme_type='movie'), (False, []))

    def test_nonfilm_programme_and_unknown_conflict_are_not_films(self):
        for kind in ('tvSeries', 'tvEpisode', 'podcastSeries', 'podcastEpisode'):
            self.assertEqual(run_hub('movie', programme_type=kind), (False, []))
        self.assertEqual(run_hub('movie', conflicting_type='unknown'), (False, []))
        self.assertEqual(run_hub('podcastSeries'), (False, []))

    def test_unpublished_private_route_does_not_reach_identity_or_discovery(self):
        guide = ProgrammeGuide()
        with patch('programme_guide.snapshot', return_value={'channels': []}), \
                patch('programme_guide.public_read') as read:
            with self.assertRaisesRegex(ValueError, 'unbound_public_route'):
                guide.resolve('https://private.invalid/live?token=synthetic')
            read.assert_not_called()
