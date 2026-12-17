import hashlib
from pathlib import Path
import sys
import tempfile
import unittest

WEBSITE = Path(__file__).resolve().parents[2] / 'website'
sys.path[:0] = [str(Path(__file__).parent), *([str(WEBSITE)] if WEBSITE.is_dir() else [])]

from catalog_inventory import database
from add_route_leads import origin_allowed, run

OLD = 'https://dead.example.org/live/index.m3u8'
NEW = 'https://acme-movies-1-eu.rakuten.wurl.tv/playlist.m3u8'
sha = lambda url: hashlib.sha256(url.encode()).hexdigest()


class LeadTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.data = Path(temp.name)
        with database(self.data) as conn:
            conn.execute('CREATE TABLE IF NOT EXISTS catalog_channel_routes (digest TEXT PRIMARY KEY, channel_id TEXT, state TEXT NOT NULL, reason TEXT NOT NULL, signature TEXT NOT NULL)')
            conn.execute("INSERT INTO routes(digest,name,url,group_name,source,epg_id,received,failure_votes) VALUES(?,'Movies',?,'g','s','m.uk',1,4)", (sha(OLD), OLD))
            conn.execute("INSERT INTO catalog_channel_routes VALUES(?,'c','assigned','existing-assignment','sig')", (sha(OLD),))

    def rows(self):
        with database(self.data) as conn:
            return {row['url']: dict(row) for row in conn.execute('SELECT r.*,m.channel_id,m.reason FROM routes r JOIN catalog_channel_routes m USING(digest)')}

    def test_playable_public_address_joins_the_channel_and_keeps_the_old_route(self):
        item = {'channelId': 'c', 'url': NEW, 'source': 'lead'}
        self.assertEqual(run([item], self.data, verifier=lambda _: True)['results'][0]['outcome'], 'added')
        self.assertEqual(set(self.rows()), {OLD})
        run([item], self.data, apply=True, verifier=lambda _: True)
        rows = self.rows()
        self.assertEqual((rows[NEW]['channel_id'], rows[NEW]['name'], rows[NEW]['epg_id'], rows[NEW]['failure_votes'], rows[NEW]['reason']),
                         ('c', 'Movies', 'm.uk', 0, 'reviewed-lead-addition'))
        self.assertEqual((rows[OLD]['blocked'], rows[OLD]['deleted']), (0, 0))
        self.assertEqual(run([item], self.data, apply=True, verifier=lambda _: True)['results'][0]['outcome'], 'already_known')

    def test_unplayable_unknown_or_credentialed_addresses_change_nothing(self):
        items = [{'channelId': 'c', 'url': NEW, 'source': 'lead'},
                 {'channelId': 'c', 'url': 'http://203.0.113.9:8080/HBO/index.m3u8', 'source': 'lead'},
                 {'channelId': 'c', 'url': 'http://reseller.xyz/iptv/RNBUC63FFUYGWE/559/index.m3u8', 'source': 'lead'},
                 {'channelId': 'missing', 'url': NEW.replace('acme', 'other'), 'source': 'lead'}]
        verdict = {NEW: False}
        outcomes = [r['outcome'] for r in run(items, self.data, apply=True, verifier=lambda url: verdict.get(url, True))['results']]
        self.assertEqual(outcomes, ['not_playing', 'refused_origin', 'refused_origin', 'channel_missing'])
        self.assertEqual(set(self.rows()), {OLD})

    def test_origin_policy(self):
        self.assertTrue(origin_allowed('https://amg01076-lightningintern-actionhollywood-samsungau-rs69y.amagi.tv/playlist/amg01076-lightningintern-actionhollywood-samsungau/playlist.m3u8'))
        self.assertTrue(origin_allowed('https://cdn.ntv.ru/th_serial/tracks-v1a1/playlist.m3u8'))
        self.assertFalse(origin_allowed('http://cdnua06.hls.tv/476/hls/061df9d47a31d5ffeeee40bbf3333deb/280/stream.m3u8'))
        self.assertFalse(origin_allowed('https://evilntv.ru/x.m3u8'))
        self.assertFalse(origin_allowed('https://cdn.ntv.ru/live/x.m3u8?token=abc'))


if __name__ == '__main__':
    unittest.main()
