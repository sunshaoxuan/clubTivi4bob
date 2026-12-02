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

    def test_concurrent_first_reads_share_only_a_verified_context(self):
        from concurrent.futures import ThreadPoolExecutor
        from io import BytesIO
        import ssl
        from threading import Barrier
        from unittest.mock import patch

        import subtitle_catalog as catalog

        start = Barrier(8, timeout=5)
        active = Barrier(8, timeout=5)
        contexts = []

        class Response(BytesIO):
            def geturl(self):
                return 'https://www.subtitlecat.com/subs/title.html'

        def build(redirect, handler):
            self.assertIsInstance(redirect, SubtitleRedirect)
            contexts.append(handler._context)

            class Opener:
                def open(inner, request, timeout):
                    self.assertFalse(request.has_header('Authorization'))
                    self.assertFalse(request.has_header('Cookie'))
                    active.wait()
                    return Response(b'fixture')

            return Opener()

        def read(_):
            start.wait()
            return catalog.read('https://www.subtitlecat.com/subs/title.html')

        with patch.object(catalog, '_tls_context', None), \
                patch.object(catalog.ssl, 'create_default_context', wraps=ssl.create_default_context) as create, \
                patch.object(catalog, 'build_opener', side_effect=build), ThreadPoolExecutor(8) as pool:
            self.assertEqual(list(pool.map(read, range(8))), [b'fixture'] * 8)
        create.assert_called_once_with()
        self.assertEqual(len(contexts), 8)
        self.assertTrue(all(context is contexts[0] for context in contexts))
        self.assertTrue(contexts[0].check_hostname)
        self.assertEqual(contexts[0].verify_mode, ssl.CERT_REQUIRED)
