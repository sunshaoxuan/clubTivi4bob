import hashlib
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

WEBSITE = Path(__file__).resolve().parents[2] / 'website'
sys.path[:0] = [str(Path(__file__).parent), *([str(WEBSITE)] if WEBSITE.is_dir() else [])]

from catalog_inventory import database
import process_channel_inventory
from replace_route_addresses import run

BASE = 'https://drama-rakuten-tv-uk.fast.rakuten.tv/v1/'
KEY = '0' * 40
OLD = f'{BASE}manifest/{KEY}/production-LiveChannel-6093/session/4.m3u8'
NEW = f'{BASE}master/{KEY}/production-hls-aes128-rtv-6093-playout/master.m3u8'
sha = lambda url: hashlib.sha256(url.encode()).hexdigest()


class ReplaceTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.data = Path(temp.name)
        with database(self.data) as conn:
            conn.execute('CREATE TABLE IF NOT EXISTS catalog_channel_routes (digest TEXT PRIMARY KEY, channel_id TEXT, state TEXT NOT NULL, reason TEXT NOT NULL, signature TEXT NOT NULL)')
            conn.execute("INSERT INTO routes(digest,name,url,group_name,source,received,success_at,failure_votes) VALUES(?,'Drama',?,'g','s',1,1,4)", (sha(OLD), OLD))
            conn.execute("INSERT INTO catalog_channel_routes VALUES(?,'c','assigned','existing-assignment','sig')", (sha(OLD),))

    def item(self, **changes):
        return {'channelId': 'c', 'old': OLD, 'new': NEW, 'source': 'reviewed', **changes}

    def rows(self):
        with database(self.data) as conn:
            return {row['url']: dict(row) for row in conn.execute('SELECT r.*,m.channel_id FROM routes r JOIN catalog_channel_routes m USING(digest)')}

    def test_old_record_is_blocked_and_the_channel_is_kept(self):
        accept = lambda _: True
        self.assertFalse(run([self.item()], self.data, verifier=accept)['applied'])
        self.assertEqual(set(self.rows()), {OLD})
        self.assertEqual(run([self.item()], self.data, apply=True, verifier=accept)['results'], {'c': 'replaced'})
        rows = self.rows()
        self.assertEqual((rows[OLD]['blocked'], rows[OLD]['deleted']), (1, 0))
        self.assertEqual((rows[NEW]['blocked'], rows[NEW]['channel_id'], rows[NEW]['failure_votes']), (0, 'c', 0))
        self.assertEqual(run([self.item()], self.data, apply=True, verifier=accept)['results'], {'c': 'already_replaced'})

    def test_unplayable_or_different_services_change_nothing(self):
        for item, verifier in ((self.item(), lambda _: False),
                               (self.item(new=NEW.replace('6093', '6194')), lambda _: True),
                               (self.item(new=NEW.replace('drama-', 'romance-')), lambda _: True),
                               (self.item(channelId='other'), lambda _: True)):
            with self.assertRaises(ValueError):
                run([item], self.data, apply=True, verifier=verifier)
            self.assertEqual({url: row['blocked'] for url, row in self.rows().items()}, {OLD: 0})


class _Response:
    def __init__(self, url, body):
        self.url, self.body = url, body

    def read(self, size=-1):
        return self.body[:size] if size >= 0 else self.body

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False


class EncryptedProbeTests(unittest.TestCase):
    def probe(self, *, key=b'k' * 16, clip=b'\xd7' * 1024, method='AES-128'):
        pages = {'https://a.example/live.m3u8': (f'#EXTM3U\n#EXT-X-KEY:METHOD={method},URI="https://a.example/key"\n'
                                                '#EXTINF:6,\nclip.ts\n').encode(),
                 'https://a.example/key': key, 'https://a.example/clip.ts': clip}
        opener = mock.Mock()
        opener.open = lambda request, timeout: _Response(request.full_url, pages[request.full_url])
        with mock.patch.object(process_channel_inventory, '_public_target'), \
                mock.patch.object(process_channel_inventory.urllib.request, 'build_opener', return_value=opener):
            return process_channel_inventory.probe('https://a.example/live.m3u8')

    def test_encrypted_clips_need_a_served_key_and_whole_blocks(self):
        self.assertTrue(self.probe())
        self.assertFalse(self.probe(key=b'<html>missing</html>'))
        self.assertFalse(self.probe(clip=b'\xd7' * 1023))
        self.assertFalse(self.probe(clip=b'<' * 1024))
        self.assertFalse(self.probe(method='SAMPLE-AES'))
        self.assertTrue(self.probe(method='NONE', clip=b'G' * 1024))
        self.assertFalse(self.probe(method='NONE'))


if __name__ == '__main__':
    unittest.main()
