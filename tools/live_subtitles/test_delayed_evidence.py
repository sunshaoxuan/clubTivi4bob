import tempfile
import unittest

class DelayedEvidenceTests(unittest.TestCase):
    def exercise(self, with_clock=False):
        from test_client_clock import ClientClockTests
        phrases=['close the eastern window before the winter storm arrives','bring the heavy suitcase upstairs beside the wooden dresser','leave the broken bicycle outside behind the garden fence','take the narrow footpath across the bridge before sunrise','find the missing envelope underneath the dusty kitchen table','keep the old photographs inside the blue leather wallet','watch the silver airplane circle around the distant mountain','tell the visiting doctor about the strange recurring symptoms']
        directory=tempfile.TemporaryDirectory();self.addCleanup(directory.cleanup);d=directory.name
        f=ClientClockTests();h=f.hub(d)
        tags='lighthouse compass riverbed orchard turbine blanket telescope marigold cabinet kettle sunflower mountain glacier doorway windowpane bookcase seashore station lantern valley corridor backyard staircase rooftop'.split()
        cues=[dict(index=i,start=101+i*3,end=103+i*3,text=tags[i]+' '+phrases[i%8]) for i in range(24)]
        h.candidates[0]['tracks']['en']=cues
        t=h.create(h.source,None,'en',['clientClockV1']);candidates,h.candidates=h.candidates,None
        for i in range(6):
            words=[]
            for cue in cues[i*4:i*4+4]:
                for j,w in enumerate(cue['text'].split()[:8]):
                    at=cue['start']-100-i*12+j*.18
                    words.append(dict(word=w,start=at,end=at+.15,probability=.99))
            extra=dict(sourceClock=dict(epoch=7,audioRemoved=0,videoRemoved=0,updatedAt=i*12+11)) if with_clock else {}
            h.ingest(t,f.observation(h,serial=i+1,start=i*12,end=i*12+12,words=words,**extra))
        h.candidates=candidates
        for i in range(6):
            extra=dict(sourceClock=dict(epoch=7,audioRemoved=0,videoRemoved=0,updatedAt=91+i)) if with_clock else {}
            h.ingest(t,f.observation(h,serial=7+i,start=90+i,end=91+i,position=92+i,**extra))
            if i==0:self.assertIsNotNone(h.sessions[t]['reference'])
        state=h.sessions[t]
        self.assertTrue(state['rateVerified'])
        self.assertGreaterEqual(len(state['points']),8)
        self.assertGreater(state['windows'][-1]['end'],97)
        if not with_clock:self.assertFalse(state.get('earlySpeech'))
        return h,t,state
    def test_buffered_speech_still_refines_rate_after_initial_reference_match(self):
        self.exercise()

    def test_original_buffered_clock_projects_without_new_recognition(self):
        h,t,state=self.exercise(with_clock=True)
        self.assertIn('sourceModel',state)
        self.assertLess(state['sourceModel']['clock']['updatedAt'],80)
        from test_client_clock import ClientClockTests
        f=ClientClockTests()
        h.ingest(t,f.observation(h,serial=20,start=110,end=111,position=112,
            sourceClock=dict(epoch=7,audioRemoved=0,videoRemoved=0,updatedAt=111)))
        self.assertTrue(state.get('transportAt'))
        self.assertGreaterEqual(state['windows'][-1]['end'],124)

    def test_buffered_clock_cannot_project_across_transport_epoch(self):
        h,t,state=self.exercise(with_clock=True)
        from test_client_clock import ClientClockTests
        h.ingest(t,ClientClockTests().observation(h,serial=20,start=110,end=111,position=112,
            sourceClock=dict(epoch=8,audioRemoved=0,videoRemoved=0,updatedAt=111)))
        self.assertFalse(state.get('transportAt'))
        self.assertFalse(any(w['start']<=112<w['end'] for w in state['windows']))

    def test_buffered_original_clock_is_not_reused_after_advertisement(self):
        h,t,state=self.exercise(with_clock=True)
        from test_client_clock import ClientClockTests
        h.ingest(t,ClientClockTests().observation(h,serial=20,epoch=2,asset='advert',ad=True,start=110,end=111,position=112,
            sourceClock=dict(epoch=7,audioRemoved=0,videoRemoved=0,updatedAt=111)))
        self.assertFalse(state.get('earlySpeech'))
        self.assertFalse(state.get('transportAt'))
        self.assertEqual(state['windows'][-1]['state'],'SUSPENDED')
