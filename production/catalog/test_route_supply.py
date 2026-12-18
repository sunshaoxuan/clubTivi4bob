import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
import urllib.error
from unittest import mock

WEBSITE = Path(__file__).resolve().parents[2] / 'website'
sys.path[:0] = [str(Path(__file__).parent), *([str(WEBSITE)] if WEBSITE.is_dir() else [])]

import route_lead_review as review
import route_supply as supply
from add_route_leads import needs_approval
from catalog_inventory import database
from process_channel_inventory import process
from public_source_catalog import SOURCES, refresh

OLD = 'https://one.example.org/live/index.m3u8'
PLATFORM = 'https://acme-kino-1-eu.rakuten.wurl.tv/playlist.m3u8'
UNLISTED = 'https://cdn.somewhere.example.com/kino/index.m3u8'
BARE = 'http://8.8.4.4:8080/kino/index.m3u8'
NEWCOMER = 'https://fresh-us.amagi.tv/playlist.m3u8'
sha = lambda url: hashlib.sha256(url.encode()).hexdigest()


def playlist(*rows):
    return '#EXTM3U\n' + ''.join(f'#EXTINF:-1 tvg-id="{epg}" group-title="Film",{name}\n{url}\n' for name, epg, url in rows)


class SupplyTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.data = Path(temp.name)
        with database(self.data) as conn:
            conn.execute("INSERT INTO routes(digest,name,url,group_name,source,epg_id,received,checked_at,success_at) VALUES(?,'Kino Prime',?,'Film','s','KinoPrime.us',1,1,1)",
                         (sha(OLD), OLD))
        process(self.data, limit=0)
        self.text = ''

    def github(self, path):
        if path.startswith('search/'):
            return {'items': [{'full_name': 'someone/lists'}]}
        return {'tree': [{'type': 'blob', 'path': 'a.m3u', 'size': 900}]}

    def run_supply(self, *rows, plays=lambda url: True, **options):
        self.text = playlist(*rows)
        return supply.run(self.data, github=self.github, document=lambda url: self.text, verifier=plays,
                          framer=lambda url, target: None, **options)

    def leads(self):
        with review.database(self.data) as conn:
            return {row['url']: dict(row) for row in conn.execute('SELECT * FROM leads')}

    def live(self):
        return {url: channel for url, (channel, _) in review.published_routes(self.data)['routes'].items()}

    def test_platform_addresses_go_online_and_the_rest_wait_for_approval(self):
        result = self.run_supply(('Kino Prime', 'KinoPrime.us', PLATFORM), ('Kino Prime', 'KinoPrime.us', UNLISTED),
                                 ('Fresh One', 'FreshOne.us', NEWCOMER), ('Unknown', '', 'https://x.amagi.tv/playlist.m3u8'))
        self.assertEqual((result['routesOnline'], result['channelsOnline'], result['toReview']), (1, 1, 1))
        self.assertEqual({u: l['status'] for u, l in self.leads().items()}, {UNLISTED: 'pending'})
        published = process(self.data, limit=0)
        self.assertEqual((published['changes']['routesAdded'], published['changes']['channelsAdded']), (2, 1))
        self.assertEqual(published['changes']['channelsAddedNames'], ['Fresh One'])
        if WEBSITE.is_dir():
            from maintenance_log import overview
            self.assertEqual(overview(self.data)['changes'][0]['channelsAddedNames'], ['Fresh One'])
        live = self.live()
        self.assertEqual(live[PLATFORM], live[OLD])
        self.assertNotIn(UNLISTED, live)

    def test_an_approved_new_channel_is_created_and_can_be_withdrawn_and_restored(self):
        self.run_supply(('Local News', 'LocalNews.us', BARE))
        lead = self.leads()[BARE]
        self.assertEqual((lead['channel_id'], lead['reason'], lead['status']), ('', 'bare_ip', 'pending'))
        for status, online in (('approved', True), ('rejected', False), ('approved', True)):
            review.decide([lead['id']], status, 'boss@example.com', self.data)
            review.apply(self.data)
            process(self.data, limit=0)
            self.assertEqual(BARE in self.live(), online, status)

    def test_dead_known_adult_and_credentialed_addresses_are_left_out(self):
        rows = (('Kino Prime', 'KinoPrime.us', PLATFORM), ('XXX Night', 'Night.us', NEWCOMER),
                ('Kino Prime', 'KinoPrime.us', 'http://host.example.com/live/user/pass/1.m3u8'),
                ('Kino Prime', 'KinoPrime.us', 'http://10.0.0.5/1.m3u8'), ('Kino Prime', 'KinoPrime.us', OLD))
        result = self.run_supply(*rows, plays=lambda url: False)
        self.assertEqual((result['tested'], result['playing'], result['routesOnline'], self.leads()), (1, 0, 0, {}))
        with supply.memory(self.data) as conn:
            conn.execute('DELETE FROM repositories')
        self.assertEqual(self.run_supply(*rows)['tested'], 0)  # not tested again within a week

    def test_new_channels_keep_their_share_of_a_busy_run(self):
        thin = [('Kino Prime', 'KinoPrime.us', f'https://kino{n}-us.amagi.tv/playlist.m3u8') for n in range(9)]
        with mock.patch.multiple(supply, TESTS=4, NEW_CHANNELS=2, PER_CHANNEL=9):
            result = self.run_supply(*thin, ('Fresh One (Backup 2)', 'FreshOne.us', NEWCOMER), ('Local News', 'LocalNews.us', BARE))
        self.assertEqual((result['tested'], result['routesOnline'], result['channelsOnline'], result['toReview']), (4, 2, 1, 1))
        self.assertEqual(process(self.data, limit=0)['changes']['channelsAddedNames'], ['Fresh One'])

    def test_addresses_are_cleaned_and_damaged_ones_refused(self):
        for tail in ('?zzhed', '?', '?%E5%85%B3%E6%B3%A8', ''):
            self.assertEqual(supply.clean(OLD + tail), OLD)
        self.assertEqual(supply.clean(OLD + '?id=7'), OLD + '?id=7')
        for damaged in (OLD + ';' + PLATFORM, OLD + '&quot;', OLD + '\\r\\n', OLD + ' x'):
            self.assertIsNone(supply.candidate('Kino', '', damaged, None, 's'), damaged)

    def test_a_used_up_github_allowance_keeps_the_repository_for_the_next_run(self):
        def refused(path):
            if path.startswith('search/'):
                return self.github(path)
            raise urllib.error.HTTPError(path, 403, 'rate limit exceeded', {}, None)
        self.assertEqual(supply.from_repositories(self.data, 10 ** 9, refused, lambda url: '')[1:], (0, 1))
        self.assertEqual(supply.from_repositories(self.data, 10 ** 9, self.github, lambda url: '')[1:], (1, 0))

    def test_a_full_review_queue_pauses_but_loses_nothing(self):
        with mock.patch.object(supply, 'REVIEW_QUEUE', 0):
            self.assertEqual(self.run_supply(('Kino Prime', 'KinoPrime.us', UNLISTED))['toReview'], 0)
        with supply.memory(self.data) as conn:
            conn.execute('DELETE FROM repositories')
        self.assertEqual(self.run_supply(('Kino Prime', 'KinoPrime.us', UNLISTED))['toReview'], 1)

    def test_new_bare_ip_addresses_of_public_sources_wait_for_approval(self):
        text = playlist(('Kino Prime', 'KinoPrime.us', BARE), ('Kino Prime', 'KinoPrime.us', UNLISTED))
        with mock.patch.dict(SOURCES, {'free-tv': SOURCES['free-tv']}, clear=True):
            result = refresh(self.data, fetcher=lambda url: text.encode(), force=True)
            self.assertEqual(result['sources'][0]['new'], 1)
            with database(self.data) as conn:
                self.assertEqual({r[0] for r in conn.execute('SELECT url FROM routes')}, {OLD, UNLISTED})
            self.assertEqual(self.run_supply()['toReview'], 1)
            self.assertIn(BARE, self.leads())
            # Already in the inventory: a bare IP that is online today stays online.
            with database(self.data) as conn:
                conn.execute("INSERT INTO routes(digest,name,url,group_name,source,received) VALUES(?,'Kino Prime',?,'Film','s',1)", (sha(BARE), BARE))
            refresh(self.data, fetcher=lambda url: text.encode(), force=True)
            with database(self.data) as conn:
                self.assertGreater(conn.execute('SELECT received FROM routes WHERE digest=?', (sha(BARE),)).fetchone()[0], 1)

    def test_which_addresses_need_approval(self):
        self.assertTrue(needs_approval(BARE))
        self.assertTrue(needs_approval('http://cdnua06.hls.tv/476/hls/061df9d47a31d5ffeeee40bbf3333deb/280/stream.m3u8'))
        self.assertFalse(needs_approval('https://www.cbsnews.com/a-long-readable-channel-slug/master.m3u8'))
        self.assertFalse(needs_approval('https://amg01076-lightning.amagi.tv/playlist/amg01076-lightningintern-hollywood/playlist.m3u8'))

    def test_text_lists_and_player_options(self):
        text = '央视,#genre#\nCCTV-1,http://a.example.com/1.m3u8#http://b.example.com/1.m3u8\n#EXTINF:-1,X\n#EXTVLCOPT:http-referrer=x\nhttps://c.example.com/x'
        self.assertEqual([e[:3] for e in supply.entries(text)], [('CCTV-1', '央视', 'http://a.example.com/1.m3u8'), ('CCTV-1', '央视', 'http://b.example.com/1.m3u8')])


if __name__ == '__main__':
    unittest.main()
