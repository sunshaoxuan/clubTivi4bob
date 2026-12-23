import tempfile
import unittest
from unittest.mock import patch


class VerifiedClockJumpTests(unittest.TestCase):
    def seeded_clock(self):
        from test_client_clock import ClientClockTests
        fixture = ClientClockTests()
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        hub = fixture.hub(directory.name)
        token = hub.create(hub.source, None, 'en', ['clientClockV1'])
        words = [dict(word='we have number', start=1, end=2, probability=.99)]
        for serial, start in enumerate((0, 20, 40, 60), 1):
            anchors = self.anchors(serial * 10, start, 100.)
            with patch('client_clock.align', return_value=(100., anchors)):
                hub.ingest(token, fixture.observation(hub, serial=serial,
                    start=start, end=start+20, words=words))
        self.assertTrue(hub.sessions[token]['rateVerified'])
        return fixture, hub, token, words

    @staticmethod
    def anchors(first, start, offset):
        return [dict(cue=first+i, asrStart=start+1+i*3,
            subtitleStart=start+1+i*3+offset, offset=offset, words=9)
            for i in range(4)]

    def shifted(self, fixture, hub, token, words, serial, start, offset=101.3):
        with patch('client_clock.align', return_value=(offset,
                self.anchors(serial*10, start, offset))):
            hub.ingest(token, fixture.observation(hub, serial=serial,
                start=start, end=start+20, words=words))

    def test_two_short_shifted_windows_cannot_replace_proven_clock(self):
        f,h,t,w=self.seeded_clock()
        for serial,start in ((5,80),(6,90)):
            self.shifted(f,h,t,w,serial,start)
        self.assertAlmostEqual(h.sessions[t]['intercept'],100.)
        self.assertTrue(h.sessions[t]['rateVerified'])
        self.assertIsNone(h.sessions[t]['reference'])

    def test_fresh_long_span_proof_can_confirm_real_edit(self):
        f,h,t,w=self.seeded_clock()
        for serial,start in ((5,80),(6,90),(7,110),(8,130)):
            self.shifted(f,h,t,w,serial,start)
        self.assertAlmostEqual(h.sessions[t]['intercept'],101.3)
        self.assertTrue(h.sessions[t]['rateVerified'])
        self.assertIsNotNone(h.sessions[t]['reference'])

    def test_returning_consistent_words_restore_original_clock(self):
        f,h,t,w=self.seeded_clock()
        self.shifted(f,h,t,w,5,80)
        self.shifted(f,h,t,w,6,100,100.)
        self.assertAlmostEqual(h.sessions[t]['intercept'],100.)
        self.assertTrue(h.sessions[t]['rateVerified'])
        self.assertIsNotNone(h.sessions[t]['reference'])

    def test_old_shifted_evidence_expires_instead_of_completing_new_jump(self):
        f,h,t,w=self.seeded_clock()
        self.shifted(f,h,t,w,5,80)
        self.shifted(f,h,t,w,6,90)
        self.shifted(f,h,t,w,7,260)
        self.assertAlmostEqual(h.sessions[t]['intercept'],100.)
        self.assertEqual(len(h.sessions[t]['clockJump']),1)

    def test_repeated_same_window_cannot_supply_long_span_proof(self):
        f,h,t,w=self.seeded_clock()
        for serial in range(5,15):
            self.shifted(f,h,t,w,serial,80)
        self.assertAlmostEqual(h.sessions[t]['intercept'],100.)
        self.assertLessEqual(len(h.sessions[t]['clockJump']),8)

    def test_advertisement_discards_pending_jump_evidence(self):
        f,h,t,w=self.seeded_clock()
        self.shifted(f,h,t,w,5,80)
        self.assertIn('clockJump',h.sessions[t])
        h.ingest(t,f.observation(h,serial=6,epoch=2,asset='advert',
            ad=True,start=100,end=106))
        self.assertNotIn('clockJump',h.sessions[t])
        self.assertIsNone(h.sessions[t]['reference'])

    def test_historical_prefix_points_cannot_confirm_a_new_clock_jump(self):
        f,h,t,w=self.seeded_clock()
        old_anchors=[dict(cue=500+i,asrStart=1+i*7,
            subtitleStart=102.3+i*7,offset=101.3,words=9) for i in range(8)]
        for serial,start in ((5,80),(6,90)):
            with patch('client_clock.align',return_value=(101.3,old_anchors)):
                h.ingest(t,f.observation(h,serial=serial,start=start,end=start+20,words=w))
        self.assertAlmostEqual(h.sessions[t]['intercept'],100.)
