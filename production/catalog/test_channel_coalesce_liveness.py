import hashlib
from http.client import HTTPException, IncompleteRead
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest import mock

WEBSITE = Path(__file__).resolve().parents[2] / 'website'
sys.path[:0] = [str(Path(__file__).parent), *([str(WEBSITE)] if WEBSITE.is_dir() else [])]

from catalog_inventory import database
import channel_coalesce
from channel_coalesce import coalesce, endpoint_contradicts, within_limit
from channel_matching import profile
import route_liveness


def card(identity, name, url, *, epg=None, country='CN', region=None, order=0):
    urls = [url] if isinstance(url, str) else url
    return {'id': identity, 'name': name, 'countryCode': country, 'regionCode': region, 'epgId': epg,
            'logoUrl': None, 'sortOrder': order, 'routes': [
                {'id': 'route-' + hashlib.sha256(u.encode()).hexdigest()[:24], 'url': u} for u in urls]}


def merged(cards, group='中国 / 央视', **context):
    entities = {c['id']: {'group': group if isinstance(group, str) else group[c['id']],
                'profile': profile(c['name'], c['epgId'], '', c['countryCode'], c['regionCode'])} for c in cards}
    return coalesce({c['id']: c for c in cards}, entities, **context)


class CoalesceTests(unittest.TestCase):
    def test_split_cards_join_the_guide_identity_and_keep_every_route(self):
        cards = [card('main', 'CCTV-4', ['http://a/1', 'http://a/2'], epg='CCTV-4'),
                 card('old', 'CCTV-4', 'http://b/hls/4/index.m3u8'), card('new', 'CCTV4', 'http://c/live/cctv4hd.m3u8')]
        result = merged(cards)
        self.assertEqual(set(result), {'main'})
        self.assertEqual({r['url'] for r in result['main']['routes']}, {r['url'] for c in cards for r in c['routes']})
        self.assertEqual(len(cards[0]['routes']), 2)  # the input is not edited

    def test_a_satellite_station_joins_with_or_without_its_province(self):
        result = merged([card('main', '浙江卫视', 'http://a/1', epg='浙江卫视'),
                         card('split', '浙江卫视', 'http://b/zjwshd.m3u8', region='浙江')], protected={'main'})
        self.assertEqual(set(result), {'main'})
        self.assertEqual(len(result['main']['routes']), 2)
        # A person's own merge receives its station's routes but never disappears.
        person = {**card('person', '湖南卫视', 'http://a/1', epg='湖南卫视'), 'mergeId': 'm'}
        split = card('split', '湖南卫视', ['http://b/1', 'http://b/2'], region='湖南')
        self.assertEqual(set(merged([person, split], protected={'person'})), {'person'})
        film = {**card('person', '周星驰', 'http://a/1'), 'mergeId': 'm'}
        self.assertEqual(len(merged([film, card('split', '周星驰', 'http://b/1')], protected={'person'})), 2)
        # An ordinary channel's region still separates it.
        self.assertEqual(len(merged([card('a', '新闻综合', 'http://a/1', region='上海'),
                                     card('b', '新闻综合', 'http://a/2', region='内蒙古')])), 2)

    def test_reviewed_same_broadcast_joins_only_through_its_listed_address(self):
        cards = [card('guide', 'DW Arabic', 'https://x/hls/live/2015526/dwstream103/master.m3u8', epg='DW.de@Arabic', country='DE'),
                 card('split', 'DW Arabic', 'https://x/hls/live/2015526/dwstream103/index.m3u8', epg='DWArabic.de', country='DE'),
                 card('other', 'DW Arabic', 'https://x/other.m3u8', epg='Other.de', country='DE'),
                 card('radio', 'Radio 51 TV', 'http://a/canale51/canale51/playlist.m3u8', epg='Radio51TV.it', country='IT'),
                 card('radio2', 'Radio 51 TV', 'http://b/canale51/canale51/chunklist_w1.m3u8', country='IT')]
        group = {c['id']: '广播' if 'radio' in c['id'] else '国际 / 德国' for c in cards}
        result = merged(cards, group)
        self.assertEqual(set(result), {'guide', 'other', 'radio'})
        self.assertEqual({r['url'] for c in result.values() for r in c['routes']}, {r['url'] for c in cards for r in c['routes']})
        self.assertEqual(len(cards[0]['routes']), 1)  # the input is not edited
        self.assertEqual(set(merged(cards[:2], group, preferred={'split'})), {'split'})
        for context in ({'preferred': {'guide', 'split'}}, {'held': {'split'}}, {'protected': {'split'}},
                        {'categorized': {'guide', 'split'}}):
            self.assertEqual(len(merged(cards[:2], group, **context)), 2)

    def test_hong_kong_relays_that_name_the_station_join_its_guide_card(self):
        cards = [card('guide', 'TVB翡翠台', ['http://a/hls/92/index.m3u8', 'http://p/TVOD/iptv.php?id=fct'],
                      epg='TVB翡翠台', country='HK'),
                 card('fct', 'TVB翡翠台', 'http://cdn5.x/163189/fct', country='HK'),
                 card('jade', 'TVB翡翠台', 'https://cdn.y/163189/jade', country='HK'),
                 card('php', 'TVB翡翠台', 'https://cdn.y/163189.php?id=fct', country='HK'),
                 card('unknown', 'TVB翡翠台', 'http://z/other.m3u8', country='HK'),
                 card('phoenix', '凤凰香港', 'http://p/TVOD/iptv.php?id=fhhk', epg='凤凰香港', country='HK'),
                 card('phk', '凤凰香港', 'http://h/qctv.fengshows.cn/live/0701phk72.m3u8', country='HK'),
                 card('hr', '凤凰香港', 'https://hrtv.x/hr/5Yek5Yew6aaZ5riv.m3u8', country='HK')]
        result = merged(cards, '国际 / 香港')
        self.assertEqual(set(result), {'guide', 'unknown', 'phoenix'})
        self.assertEqual(len(result['guide']['routes']), 5)
        self.assertEqual(len(result['phoenix']['routes']), 3)

    def test_regional_editions_and_4k_stay_separate(self):
        result = merged([card('main', 'CCTV-4', 'http://a/1', epg='CCTV-4'),
            card('us', 'CCTV-4', 'http://a/2', epg='CCTV4America.cn@SD'),
            card('eu', 'CCTV-4', 'http://a/3', epg='CCTV4Europe.cn@SD'),
            card('mislabelled', 'CCTV-4', 'http://a/live/cctv4k.m3u8'), card('blank', 'CCTV-4', 'http://a/4')])
        self.assertEqual(set(result), {'main', 'us', 'eu', 'mislabelled'})
        self.assertEqual([result[i]['name'] for i in ('main', 'us', 'eu')], ['CCTV-4', 'CCTV-4 美洲', 'CCTV-4 欧洲'])
        four_k = merged([card('a', 'CCTV4K', ['http://a/live/cctv4k.m3u8', 'http://a/2'], epg='cctv4k'),
                         card('b', 'CCTV-4K HD (1080p)', 'http://b/live/cctv4k.m3u8', epg='CCTV4K.cn@HD')])
        self.assertEqual(len(four_k), 1)

    def test_a_mislabelled_address_never_joins_but_does_not_block_its_station(self):
        self.assertTrue(endpoint_contradicts('cetv1', 'http://a/720p/cetv4.m3u8'))
        self.assertTrue(endpoint_contradicts('cctv5', 'http://a/live/cctv5p.m3u8'))
        self.assertFalse(endpoint_contradicts('cctv5+', 'http://a/live/cctv5p.m3u8'))
        self.assertFalse(endpoint_contradicts('cctv14', 'http://a/hls/15/live.m3u8'))
        self.assertFalse(endpoint_contradicts('cctv4', 'http://a/G_CCTV-4-HQ/1.m3u8'))
        result = merged([card('main', 'CCTV-9', ['http://a/cctv10.m3u8', 'http://a/1'], epg='CCTV9.cn@SD'),
                         card('split', 'CCTV-9', 'http://a/cctv9')])
        self.assertEqual(set(result), {'main'})

    def test_an_address_naming_one_other_channel_joins_that_channel(self):
        cards = [card('four', 'CETV-4', 'http://a/1', epg='CETV-4'), card('one', 'CETV1', 'http://a/2', epg='CETV-1'),
                 card('wrong', 'CETV1', 'http://a/720p/cetv4.m3u8')]
        result = merged(cards)
        self.assertEqual({i: len(c['routes']) for i, c in result.items()}, {'four': 2, 'one': 1})
        self.assertEqual(set(merged(cards[1:])), {'one', 'wrong'})

    def test_regions_countries_rooms_and_manual_choices_stay_separate(self):
        self.assertEqual(len(merged([card('a', '新闻综合', 'http://a/1', region='上海'),
                                     card('b', '新闻综合', 'http://a/2', region='内蒙古')])), 2)
        self.assertEqual(len(merged([card('a', 'One', 'http://a/1', country='US'),
                                     card('b', 'One', 'http://a/2', country='GB')], '国际 / x')), 2)
        self.assertEqual(len(merged([card('a', 'One', 'http://a/1', country='US', epg='One.us'),
                                     card('b', 'One', 'http://a/2', country='US')], '国际 / x')), 2)
        self.assertEqual(set(merged([card('a', 'CCTV-4', 'http://a/1'), card('b', 'CCTV-4', 'http://a/2')],
                                    protected={'b'})), {'b'})
        self.assertEqual(len(merged([card('a', '老故事', 'http://a/1'), card('b', '老故事', 'http://a/2')],
                                    protected={'b'})), 2)
        self.assertEqual(len(merged([card('a', '周星驰', 'http://a/1'), card('b', '周星驰', 'http://a/2')], '轮播')), 2)

    def test_mapped_and_held_cards_survive(self):
        cards = [card('mapped', 'CCTV-6', 'http://a/1', epg='48'),
                 card('wide', 'CCTV-6', ['http://a/2', 'http://a/3'], epg='CCTV-6')]
        self.assertEqual(set(merged(cards, preferred={'mapped'})), {'mapped'})
        self.assertEqual(set(merged(cards, held={'mapped'})), {'mapped'})
        self.assertEqual(len(merged(cards, preferred={'mapped'}, held={'wide'})), 2)

    def test_a_chosen_category_survives_and_conflicting_choices_stay_apart(self):
        cards = [card('chosen', '风云足球', 'http://a/1', epg='风云足球'),
                 card('wide', '风云足球', ['http://a/2', 'http://a/3'])]
        self.assertEqual(set(merged(cards, categorized={'chosen'})), {'chosen'})
        self.assertEqual(set(merged(cards, categorized={'wide'})), {'wide'})
        self.assertEqual(len(merged(cards, categorized={'chosen', 'wide'})), 2)
        self.assertEqual(len(merged(cards, categorized={'chosen'}, preferred={'wide'})), 2)
        satellite = [card('a', '海峡卫视', 'http://a/1'), card('b', '海峡卫视', 'http://a/2')]
        self.assertEqual(len(merged(satellite, categorized={'a', 'b'})), 1)
        self.assertEqual(len(merged(satellite, {'a': '中国 / 福建', 'b': '中国 / 央视'}, categorized={'a', 'b'})), 2)

    def test_identity_stays_stable_between_publications(self):
        cards = [card('published', 'CCTV-4', 'http://a/1'),
                 card('fresh', 'CCTV-4', ['http://a/2', 'http://a/3'], epg='CCTV-4')]
        self.assertEqual(set(merged(cards, published={'published'})), {'published'})

    def test_limit_defers_only_unpublished_cards(self):
        cards = {i: card(i, i, 'http://a/' + i) for i in ('a', 'b', 'c')}
        self.assertEqual(set(within_limit(cards, {'a', 'b'}, 2)), {'a', 'b'})
        self.assertIs(within_limit(cards, {'a'}, 3), cards)


class LivenessTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.data = Path(self.temp.name)
        self.digest = hashlib.sha256(b'http://a/1').hexdigest()
        with database(self.data) as conn:
            conn.execute("INSERT INTO routes(digest,name,url,group_name,source,received,success_at) VALUES(?,'A','http://a/1','x','s',1,1)",
                         (self.digest,))
        self.now = 1_800_000_000

    def check(self, outcome, after):
        return route_liveness.run(self.data, checker=lambda _: outcome, now=self.now + after)

    def failed(self, after):
        with database(self.data) as conn:
            return route_liveness.unavailable(conn, self.now + after)

    def test_only_repeated_definitive_failures_count_and_success_restores(self):
        for after in (0, 1800):
            self.check('gone', after)
            self.assertEqual(self.failed(after), {})
        self.check('gone', 3600)
        self.assertEqual(self.failed(3600), {self.digest: 3600})
        self.check('ok', 7200)
        self.assertEqual(self.failed(7200), {})

    def test_regional_or_temporary_errors_never_withhold(self):
        for after in range(0, 10 * 21600, 21600):
            self.check('inconclusive', after)
        self.assertEqual(self.failed(10 * 21600), {})

    def test_a_silent_route_goes_after_a_day_and_an_unreachable_one_after_three(self):
        hour = 3600
        for outcome, last_kept, first_gone in (('no_signal', 18 * hour, 24 * hour), ('unreachable', 66 * hour, 72 * hour)):
            with database(self.data) as conn:
                route_liveness.schema(conn)
                conn.execute('DELETE FROM route_liveness')
                conn.execute('UPDATE routes SET success_at=1')
            for after in range(0, first_gone + 1, 6 * hour):
                self.check(outcome, after)
                if after <= last_kept:
                    self.assertEqual(self.failed(after), {}, (outcome, after))
            self.assertIn(self.digest, self.failed(first_gone))
            # A refusal neither counts nor clears; one working check restores the route.
            self.check('denied', first_gone + 6 * hour)
            self.assertEqual(self.failed(first_gone + 6 * hour), {})
            self.check('ok', first_gone + 12 * hour)
            self.assertEqual(self.failed(first_gone + 12 * hour), {})

    def test_the_last_route_waits_a_week_when_only_unreachable(self):
        one = card('one', 'A', 'http://a/1')
        for after in range(0, 7 * 86400 + 1, 21600):
            self.check('unreachable', after)
            if after in (3 * 86400, 6 * 86400):
                self.assertIn('one', route_liveness.withhold({'one': one}, self.failed(after))[0])
        self.assertNotIn('one', route_liveness.withhold({'one': one}, self.failed(7 * 86400))[0])

    def test_widespread_silence_is_this_servers_problem(self):
        self.add_routes('quiet', 60)
        with database(self.data) as conn:
            conn.execute("INSERT INTO route_liveness SELECT digest,?,'unreachable',20,? FROM routes WHERE url LIKE '%quiet%'",
                         (self.now, self.now - 5 * 86400))
            conn.execute("INSERT INTO route_liveness VALUES(?,?,'gone',9,?)", (self.digest, self.now, self.now - 86400))
        self.assertEqual(set(self.failed(0)), {self.digest})

    def test_a_full_check_counts_as_catalogue_verification(self):
        self.check('ok', 0)
        with database(self.data) as conn:
            self.assertEqual(tuple(conn.execute('SELECT checked_at,success_at,failures FROM routes').fetchone()), (self.now, self.now, 0))

    def test_outcomes_of_one_address(self):
        import io
        import urllib.error

        class Opener:
            def __init__(self, result): self.result = result
            def open(self, request, timeout):
                if isinstance(self.result, Exception): raise self.result
                return io.BytesIO(self.result)
        http = lambda code: urllib.error.HTTPError('http://a', code, '', {}, io.BytesIO())
        with mock.patch('process_channel_inventory._public_target'):
            def outcome(result, signal=True):
                return route_liveness.inspect('http://a.example/1', Opener(result), signal=lambda _: signal)
            self.assertEqual([outcome(b'#EXTM3U'), outcome(b'#EXTM3U', False), outcome(http(404)), outcome(http(403)), outcome(http(503)),
                              outcome(TimeoutError()), outcome(urllib.error.URLError(ConnectionRefusedError())), outcome(ValueError())],
                             ['ok', 'no_signal', 'gone', 'denied', 'unreachable', 'unreachable', 'unreachable', 'inconclusive'])
            # One server hanging up in the middle of a reply must not end the whole batch.
            cut = mock.Mock(side_effect=HTTPException())
            with mock.patch.object(route_liveness, '_walk', side_effect=IncompleteRead(b'')):
                self.assertEqual(route_liveness.inspect('http://a.example/1', Opener(b'#EXTM3U'), signal=cut), 'unreachable')

    def test_a_viewer_who_played_the_route_outweighs_the_server(self):
        for after in (0, 1800, 3600):
            self.check('gone', after)
        with database(self.data) as conn:
            conn.execute('UPDATE routes SET playable_at=?', (self.now,))
        self.assertEqual(self.failed(3600), {})

    def test_last_route_is_kept_for_a_day(self):
        one, two = card('one', 'A', 'http://a/1'), card('two', 'B', ['http://a/1', 'http://a/2'])
        hidden, removed = route_liveness.withhold({'one': one, 'two': two}, {self.digest: 3600})
        self.assertEqual((len(hidden['one']['routes']), len(hidden['two']['routes']), removed), (1, 1, 1))
        day = {self.digest: route_liveness.CHANNEL_SPAN}
        self.assertNotIn('one', route_liveness.withhold({'one': one}, day)[0])
        self.assertIn('one', route_liveness.withhold({'one': one}, day, keep={'one'})[0])

    def test_interrupted_pass_keeps_finished_batches(self):
        with route_liveness.database(self.data) as conn:
            total = conn.execute('SELECT count(*) FROM routes').fetchone()[0]
            row = conn.execute('SELECT * FROM routes').fetchone()
            names = row.keys()
            for number in range(2):
                values = {**dict(row), 'digest': f'{number:064x}', 'url': f'https://example.com/{number}'}
                conn.execute(f"INSERT INTO routes({','.join(names)}) VALUES({','.join('?' * len(names))})",
                             [values[name] for name in names])
        calls = []

        def checker(_):
            calls.append(1)
            if len(calls) > 2:
                raise KeyboardInterrupt
            return 'ok'
        with mock.patch.object(route_liveness, 'BATCH', 1), self.assertRaises(KeyboardInterrupt):
            route_liveness.run(self.data, checker=checker, now=self.now, workers=1)
        with route_liveness.database(self.data) as conn:
            self.assertEqual(conn.execute('SELECT count(*) FROM route_liveness').fetchone()[0], 2)
        self.assertGreaterEqual(total, 1)

    def test_a_refusal_further_down_the_playlist_is_not_a_silent_route(self):
        import io
        import urllib.error
        master, media, key, clip = (f'http://a.example/{n}' for n in ('m.m3u8', 'v.m3u8', 'k', '1.ts'))
        good = {master: b'#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=1\nv.m3u8',
                media: b'#EXTM3U\n#EXT-X-KEY:METHOD=AES-128,URI="k"\n#EXTINF:4,\n0.ts\n#EXTINF:4,\n1.ts', key: b'k' * 16, clip: b'<html>'}

        class Opener:
            def __init__(self, answers): self.answers = answers
            def open(self, request, timeout):
                answer = self.answers[request.full_url]
                if isinstance(answer, int): raise urllib.error.HTTPError(request.full_url, answer, '', {}, io.BytesIO())
                if isinstance(answer, Exception): raise answer
                return io.BytesIO(answer)
        with mock.patch('process_channel_inventory._public_target'):
            outcome = lambda **changed: route_liveness.inspect(
                master, Opener({**good, **{parts[k]: v for k, v in changed.items()}}), signal=lambda _: False)
            parts = {'media': media, 'key': key, 'clip': clip}
            self.assertEqual(outcome(), 'no_signal')
            for part in parts:
                for code in (401, 403, 451):
                    self.assertEqual(outcome(**{part: code}), 'denied', (part, code))
                self.assertEqual(outcome(**{part: 503}), 'unreachable', part)
                self.assertEqual(outcome(**{part: urllib.error.URLError(TimeoutError())}), 'unreachable', part)
                self.assertEqual(outcome(**{part: 404}), 'no_signal', part)

    def test_sessions_the_player_renews_are_never_withheld(self):
        url = ('https://comedy-rakuten-tv-uk.fast.rakuten.tv/v1/manifest/abc/'
               'production-LiveChannel-6181/session/4.m3u8')
        self.assertEqual(route_liveness.inspect(url), 'inconclusive')
        self.assertFalse(route_liveness.renewed_by_client('https://abc.mediatailor.eu-west-1.amazonaws.com/v1/master/x/production-LiveChannel-6181/master.m3u8'))
        with database(self.data) as conn:
            conn.execute('UPDATE routes SET url=?', (url,))
        for after in (0, 1800, 3600):
            self.check('gone', after)
        self.assertEqual(self.failed(3600), {})

    def test_a_stored_master_address_is_judged(self):
        self.assertFalse(route_liveness.renewed_by_client(
            'https://drama-rakuten-tv-uk.fast.rakuten.tv/v1/master/abc/production-hls-aes128-rtv-6093-playout/master.m3u8'))

    def add_routes(self, prefix, count, failures=0):
        with database(self.data) as conn:
            route_liveness.schema(conn)
            for number in range(count):
                url = f'https://{prefix}.example/{number}'
                digest = hashlib.sha256(url.encode()).hexdigest()
                conn.execute("INSERT INTO routes(digest,name,url,group_name,source,received,success_at) VALUES(?,'A',?,'x','s',1,1)",
                             (digest, url))
                if failures:
                    conn.execute("INSERT INTO route_liveness VALUES(?,?,'gone',?,?)",
                                 (digest, self.now - 7200, failures, self.now - 10000))

    def test_many_known_failures_do_not_stop_a_pass(self):
        self.add_routes('dead', 120, failures=3)
        self.add_routes('live', 60)
        with mock.patch.object(route_liveness, 'BATCH', 60):
            result = route_liveness.run(self.data, checker=lambda u: 'gone' if 'dead' in u else 'ok', now=self.now)
        self.assertEqual((result['state'], result['checked'], result['gone']), ('checked', 181, 120))

    def test_a_dead_network_still_records_nothing(self):
        self.add_routes('live', 120)
        result = route_liveness.run(self.data, checker=lambda _: 'gone', now=self.now)
        self.assertEqual((result['state'], result['checked']), ('no_successful_check', 0))

    def test_confirmed_failures_are_rechecked_less_often(self):
        for after in range(0, 90001, 1800):
            self.check('gone', after)
        self.assertEqual(self.check('gone', 90000 + 1800)['checked'], 0)
        self.assertEqual(self.check('gone', 90000 + 21600)['checked'], 1)

    def test_one_https_opener_is_shared(self):
        self.assertIs(route_liveness._opener(), route_liveness._opener())

    def test_an_offline_resolver_records_nothing(self):
        with mock.patch.object(route_liveness, 'resolver_works', return_value=False):
            self.assertEqual(route_liveness.run(self.data)['state'], 'resolver_unavailable')
        with database(self.data) as conn:
            self.assertIsNone(conn.execute("SELECT 1 FROM sqlite_master WHERE name='route_liveness'").fetchone())


if __name__ == '__main__':
    unittest.main()
