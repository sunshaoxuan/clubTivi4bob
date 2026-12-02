import unittest

from subtitle_catalog import SubtitleRedirect, provider_url
from urllib.request import Request


class SubtitleRedirectTests(unittest.TestCase):
    def test_unreviewed_destination_is_rejected_before_redirect(self):
        reviewed = 'https://www.subtitlecat.com/subs/title.html'
        self.assertTrue(provider_url(reviewed))
        self.assertTrue(provider_url('https://www.subtitlecat.com:443/sub.srt'))
        for url in ('http://www.subtitlecat.com/sub.srt', 'https://unreviewed.example/sub.srt',
                    'https://someone@www.subtitlecat.com/sub.srt', 'https://www.subtitlecat.com:444/sub.srt'):
            with self.subTest(url=url):
                self.assertFalse(provider_url(url))
                with self.assertRaisesRegex(ValueError, 'unreviewed_subtitle_redirect'):
                    SubtitleRedirect().redirect_request(Request(reviewed), None, 302, '', {}, url)
