"""A film with no English file is translated from whichever real file exists."""
import json
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import subtitle_ai
import subtitle_stremio
from subtitle_ai import SubtitleAI
from subtitle_cache import SubtitleCache
from subtitle_catalog import foreign_candidates, save_resource
from subtitle_edition import merge_editions, source_language
from subtitle_cache import srt_bytes

FILM = dict(movieId='film', marketCode='uk', title='Film', year=2018, imdbId='tt8820590',
            searchable=True, identityEvidence='official_movie_record', key='film-key')
ENGLISH = ['We should leave the station before midnight', 'Nobody told me about the second letter',
           'The old lighthouse was painted bright red', 'Please bring my brother some hot coffee',
           'That bridge was closed for seven winters']
SPANISH = ['Deberiamos salir de la estacion antes de medianoche', 'Nadie me hablo de la segunda carta',
           'El viejo faro estaba pintado de rojo vivo', 'Por favor lleva cafe caliente a mi hermano',
           'Ese puente estuvo cerrado siete inviernos']


def cues(lines, count=60):
    return [dict(index=i+1, start=100.+i*4, end=102.+i*4,
                 text=lines[i] if i < len(lines) else f'{lines[0].split()[0]} numero {i} {i*7}')
            for i in range(count)]


def save(root, language, lines, number=1, imdb='tt8820590', **facts):
    url = f'https://subs5.strem.io/en/download/subencoding-stremio-utf8/src-api/file/{number}'
    return save_resource(root, url, language, 'Film 2018', srt_bytes(cues(lines)),
                         'OpenSubtitles via Stremio', imdbId=imdb, identityLookup='https://lookup', **facts)


class ForeignSourceTests(unittest.TestCase):
    def test_foreign_files_are_offered_only_without_english(self):
        with tempfile.TemporaryDirectory() as root:
            save(root, 'es', SPANISH)
            save(root, 'fr', [line + ' oui' for line in SPANISH], 2, imdb='tt0000001')
            rows = foreign_candidates(root, 'tt8820590')
            self.assertEqual([row['sourceLanguage'] for row in rows], ['es'])
            save(root, 'en', ENGLISH, 3)
            self.assertEqual(foreign_candidates(root, 'tt8820590'), [])

    def test_foreign_edition_survives_storage_and_real_english_replaces_it(self):
        with tempfile.TemporaryDirectory() as directory, patch('subtitle_cache.release_year', return_value=None):
            cache = SubtitleCache(Path(directory)/'cache')
            work = Path(directory)/'work'
            work.mkdir()
            def find(title, year, root, **options):
                save(root, 'de', SPANISH)
                return foreign_candidates(root, 'tt8820590')
            cache.get_or_discover(FILM, work, find, requested_language='zh-CN')
            with cache.locked(cache.identity(FILM)) as folder:
                for lazy in (False, True):
                    rows, _ = cache.load(folder, lazy=lazy)
                    self.assertEqual([source_language(row) for row in rows], ['de'])
                    self.assertEqual(len(rows[0]['tracks']['de']), 60)
            english = dict(page='en', label='Film 2018', tracks={'en': cues(ENGLISH)},
                           provenance={'en': dict(imdbId='tt8820590')})
            merged = merge_editions([*rows, english])
            self.assertEqual([source_language(row) for row in merged], ['en'])

    def translated(self, source, target, lines):
        prompts = []
        def transport(instruction, data):
            prompts.append(instruction)
            return {'rows': [dict(id=cue['id'], text=lines) for cue in data['cues']]}
        with tempfile.TemporaryDirectory() as directory:
            cache = SubtitleCache(Path(directory)/'cache')
            cache.ai = SubtitleAI(cache.root/'.ai', transport)
            row = dict(page='p', label='Film', sourceLanguage=source, tracks={source: cues(SPANISH)},
                       provenance={source: dict(imdbId='tt8820590', provider='OpenSubtitles via Stremio')})
            return row, cache.with_ai_translation(FILM, [row], target)[0], prompts

    def test_translation_keeps_timeline_proofreads_and_is_marked_generated(self):
        for target, text in (('zh-CN', '我们应该在午夜之前离开车站'), ('en', 'We should leave now')):
            row, result, prompts = self.translated('es', target, text)
            self.assertEqual([(c['start'], c['end']) for c in result['tracks'][target]],
                             [(c['start'], c['end']) for c in row['tracks']['es']])
            facts = result['provenance'][target]
            self.assertTrue(facts['generated'])
            self.assertFalse(facts['partial'])
            self.assertEqual(facts['translatedFrom'], 'es')
            self.assertIn('every Spanish subtitle cue', prompts[0])
            self.assertIn('against the Spanish originals', prompts[1])

    def hub(self, root, transport, sources):
        from test_client_clock import ClientClockTests
        hub = ClientClockTests().hub(root)
        hub.discovery_generation = 0
        hub.programme.update(startUtc=time.time()-130)
        hub.resource_identity = dict(FILM)
        hub.resource_identity_programme = hub.programme['key']
        hub.cache = SubtitleCache(Path(root)/'cache')
        hub.cache.ai = SubtitleAI(hub.cache.root/'.ai', transport)
        hub.candidates = [dict(page=f'page-{language}', label='Film', sourceLanguage=language,
            tracks={language: cues(lines)}, provenance={language: dict(
                imdbId='tt8820590', provider='OpenSubtitles via Stremio')}) for language, lines in sources]
        return hub, hub.create(hub.source, None, 'zh-CN', ['clientClockV1'])

    def observe(self, hub, token, serial, lines):
        words = []
        for i, line in enumerate(lines):
            for j, word in enumerate(line.split()):
                words.append(dict(word=word, start=i*4+j*.2, end=i*4+j*.2+.15, probability=.95))
        hub.ingest(token, dict(source=hub.source, programme=None, programmeKey=hub.programme['key'], epoch=1,
            asset='film', ad=False, start=20., end=44., position=44., serial=serial, words=words,
            audioLanguage='en', language='zh-CN'))

    def wait(self, condition):
        deadline = time.monotonic()+5
        while time.monotonic() < deadline:
            if condition():
                return
            time.sleep(.01)
        self.fail('worker did not reach expected state')

    @staticmethod
    def transport(instruction, data):
        if 'English dialogue most likely spoken' in instruction:
            return {'rows': [dict(id=c['id'], text=ENGLISH[SPANISH.index(c['text'])]
                    if c['text'] in SPANISH else f'line {c["id"]}') for c in data['cues']]}
        return {'rows': [dict(id=c['id'], text=f'这是第{c["id"]}句中文对白') for c in data['cues']]}

    def test_english_speech_locks_a_spanish_file_and_shows_ai_translation(self):
        with tempfile.TemporaryDirectory() as root:
            hub, token = self.hub(root, self.transport, [('es', SPANISH)])
            self.observe(hub, token, 1, ENGLISH)
            self.assertIsNone(hub.sessions[token]['reference'])
            self.wait(lambda: not hub.clock_draft_job['running'])
            self.observe(hub, token, 2, ENGLISH)
            self.assertAlmostEqual(hub.sessions[token]['intercept'], 80., places=2)
            self.assertNotIn('en', hub.candidates[0]['tracks'])
            before = hub.response(token)
            self.assertEqual({w['state'] for w in before['windows']}, {'TRANSLATING'})
            self.assertIsNone(before['subtitleStatus']['activeVariantId'])
            self.wait(lambda: hub.translation_jobs and all(not j['running'] for j in hub.translation_jobs.values()))
            response = hub.response(token)
            self.assertEqual(response['windows'][-1]['state'], 'LOCKED')
            tracks = {t['language']: t for t in response['windows'][-1]['tracks']}
            self.assertEqual(set(tracks), {'es', 'zh-CN'})
            self.assertEqual([(c['start'], c['end']) for c in tracks['es']['cues']],
                             [(c['start'], c['end']) for c in tracks['zh-CN']['cues']])
            choice = next(c for c in response['subtitleStatus']['variantCandidates'] if c['language'] == 'zh-CN')
            self.assertTrue(choice['generated'])
            self.assertEqual(response['subtitleStatus']['activeVariantId'], choice['id'])

    def test_speech_heard_before_the_draft_arrived_still_counts(self):
        release = threading.Event()
        def transport(instruction, data):
            release.wait(3)
            return self.transport(instruction, data)
        with tempfile.TemporaryDirectory() as root:
            hub, token = self.hub(root, transport, [('es', SPANISH)])
            self.observe(hub, token, 1, ENGLISH)
            release.set()
            self.wait(lambda: not hub.clock_draft_job['running'])
            hub.ingest(token, dict(source=hub.source, programme=None, programmeKey=hub.programme['key'], epoch=1,
                asset='film', ad=False, start=44., end=60., position=60., serial=2, audioLanguage='en',
                language='zh-CN', words=[dict(word='Okay', start=1, end=1.2, probability=.9)]))
            self.assertAlmostEqual(hub.sessions[token]['intercept'], 80., places=2)

    def test_scene_near_the_expected_position_is_recovered_first(self):
        starts = []
        entered, release = threading.Event(), threading.Event()
        def transport(instruction, data):
            starts.append(data['cues'][0]['id'])
            entered.set()
            release.wait(3)
            return self.transport(instruction, data)
        with tempfile.TemporaryDirectory() as root:
            hub, token = self.hub(root, transport, [('es', SPANISH)])
            hub.candidates[0]['tracks']['es'] = cues(SPANISH, 400)
            hub.programme['startUtc'] = time.time()-1110/.81  # film second 1110, cue 252
            self.observe(hub, token, 1, ENGLISH)
            self.assertTrue(entered.wait(2))
            hub.sessions[token]['exhausted'] = True
            self.assertEqual(hub.response(token)['subtitleStatus']['phase'], 'synchronizing')
            release.set()
            self.wait(lambda: not hub.clock_draft_job['running'])
            self.assertIn(240, starts[:3])
            self.assertEqual(set(starts[:3]), {200, 240, 280})

    def test_unrelated_dialogue_never_locks_a_recovered_draft(self):
        with tempfile.TemporaryDirectory() as root:
            hub, token = self.hub(root, self.transport, [('es', SPANISH)])
            self.observe(hub, token, 1, ENGLISH)
            self.wait(lambda: not hub.clock_draft_job['running'])
            self.observe(hub, token, 2, ['Completely different words are spoken here tonight'] * 4)
            self.assertIsNone(hub.sessions[token]['reference'])

    def test_unmatched_editions_do_not_exchange_an_accepted_clock(self):
        with tempfile.TemporaryDirectory() as root:
            hub, token = self.hub(root, self.transport, [('es', SPANISH)])
            self.observe(hub, token, 1, ENGLISH)
            self.wait(lambda: not hub.clock_draft_job['running'])
            self.observe(hub, token, 2, ENGLISH)
            accepted = hub.sessions[token]['reference']
            other = dict(page='other', label='Film', sourceLanguage='fr',
                tracks={'fr': cues(SPANISH), 'zh-CN': cues(['另一个版本的字幕'])},
                provenance={'fr': {}, 'zh-CN': {}})
            hub.candidates = [*hub.candidates, other]
            hub.refresh_reference_languages(hub.sessions[token])
            self.assertEqual(hub.sessions[token]['reference']['page'], accepted['page'])

    def test_real_english_never_starts_a_clock_draft(self):
        with tempfile.TemporaryDirectory() as root:
            hub, token = self.hub(root, self.transport, [('es', SPANISH)])
            hub.candidates.append(dict(page='en', label='Film', tracks={'en': cues(ENGLISH)}, provenance={'en': {}}))
            self.observe(hub, token, 1, ENGLISH)
            self.assertFalse(hasattr(hub, 'clock_draft_job'))

    def test_source_only_language_is_never_offered_to_a_viewer(self):
        with tempfile.TemporaryDirectory() as root:
            hub, token = self.hub(root, self.transport, [('de', SPANISH)])
            self.observe(hub, token, 1, ENGLISH)
            self.wait(lambda: not hub.clock_draft_job['running'])
            self.observe(hub, token, 2, ENGLISH)
            hub.cache.ai.transport = None  # keep the translation from starting
            response = hub.response(token)
            self.assertEqual(response['subtitleStatus']['phase'], 'matched')
            self.assertEqual(response['subtitleStatus']['availableLanguages'], [])
            self.assertEqual([t for w in response['windows'] for t in w['tracks']], [])
            self.assertIsNone(response['subtitleStatus']['activeVariantId'])

    def test_stremio_reviews_foreign_labels_only_when_english_is_missing(self):
        def row(lang, label, number):
            return dict(lang=lang, movieReleaseName=label, url='https://subs5.strem.io/en/download/'
                        f'subencoding-stremio-utf8/src-api/file/{number}')
        for rows, expected, asked in (
                ([row('spa', 'Another.Name.2019', 1)], ['es'], 1),
                ([row('deu', 'Film.2018.WEBRip', 1)], ['de'], 0),
                ([row('spa', 'Another.Name.2019', 1), row('eng', 'Film.2018', 2)], ['en'], 0)):
            calls = []
            def reviewer(title, year, imdb, labels):
                calls.append(labels)
                return {0} if labels else set()
            def read(url):
                return json.dumps(dict(subtitles=rows)).encode() if url.endswith('.json') else srt_bytes(cues(SPANISH))
            with tempfile.TemporaryDirectory() as root, patch.object(subtitle_stremio, 'read', read):
                subtitle_stremio.discover('Film', 2018, root, imdb_id='tt8820590', reviewer=reviewer)
                stored = [json.loads(p.read_text())['language'] for p in Path(root).glob('subtitle-resource-*.json')]
            self.assertEqual(stored, expected)
            self.assertEqual(len([c for c in calls if c]), asked)


class UnlimitedCallTests(unittest.TestCase):
    ENV = {'BOBTV_SUBTITLE_AI_DAILY_ATTEMPTS': '64', 'BOBTV_SUBTITLE_AI_LOCAL_TLS': ''}

    class Opener:
        def __init__(self, error=None):
            self.error = error
        def open(self, request, timeout):
            if self.error:
                raise self.error
            import io
            return io.BytesIO(json.dumps(dict(status='completed', output=[dict(type='message', content=[
                dict(type='output_text', text='{"rows":[]}')])])).encode())

    SETTINGS = dict(BASE_URL='https://gateway.test/v1', TOKEN='test', MODEL='test')

    def test_daily_attempts_are_not_capped(self):
        with tempfile.TemporaryDirectory() as root, patch.dict(os.environ, self.ENV), \
                patch.object(subtitle_ai, 'build_opener', return_value=self.Opener()):
            ai = SubtitleAI(root)
            for _ in range(80):
                self.assertEqual(ai.request(self.SETTINGS, b'{}', timeout=60), {'rows': []})

    def test_upstream_failure_pauses_for_a_minute(self):
        from urllib.error import HTTPError
        import sqlite3
        with tempfile.TemporaryDirectory() as root, patch.dict(os.environ, self.ENV), \
                patch.object(subtitle_ai, 'build_opener',
                             return_value=self.Opener(HTTPError('https://gateway.test', 503, 'busy', {}, None))):
            ai = SubtitleAI(root)
            with self.assertRaisesRegex(ValueError, 'subtitle_ai_upstream_failed'):
                ai.request(self.SETTINGS, b'{}', timeout=60)
            with sqlite3.connect(Path(root)/'budget.sqlite3') as db:
                until = db.execute('SELECT until_epoch FROM backoff').fetchone()[0]
            self.assertLessEqual(until-time.time(), 61)
            with self.assertRaisesRegex(ValueError, 'subtitle_ai_backoff'):
                ai.request(self.SETTINGS, b'{}', timeout=60)

    def test_requests_beyond_the_slots_wait(self):
        with tempfile.TemporaryDirectory() as root, patch.object(subtitle_ai, 'TRANSLATION_REQUESTS', 2):
            ai = SubtitleAI(root)
            third = threading.Event()
            def wait_for_slot():
                with ai.transport_slot(True):
                    third.set()
            with ai.transport_slot(True):
                with ai.transport_slot(True):
                    thread = threading.Thread(target=wait_for_slot)
                    thread.start()
                    self.assertFalse(third.wait(.4))
                self.assertTrue(third.wait(2))
                thread.join()

    def test_failed_scene_keeps_the_other_recovered_scenes(self):
        def transport(instruction, data):
            if data['cues'][0]['id'] == 40:
                raise ValueError('subtitle_ai_backoff')
            return {'rows': [dict(id=c['id'], text='line') for c in data['cues']]}
        with tempfile.TemporaryDirectory() as root:
            seen = []
            with self.assertRaises(ValueError):
                SubtitleAI(root, transport).clock_draft('Film', cues(SPANISH, 120), 'es',
                                                       parallel=lambda: 3, on_progress=seen.append)
            self.assertEqual(len(seen[-1]), 80)
            calls = []
            def retry(instruction, data):
                calls.append(data['cues'][0]['id'])
                return {'rows': [dict(id=c['id'], text='line') for c in data['cues']]}
            SubtitleAI(root, retry).clock_draft('Film', cues(SPANISH, 120), 'es')
            self.assertEqual(calls, [40])


if __name__ == '__main__':
    unittest.main()
