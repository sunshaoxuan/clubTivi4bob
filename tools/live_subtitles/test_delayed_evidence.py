import tempfile
import unittest

class DelayedEvidenceTests(unittest.TestCase):
    def test_buffered_speech_still_refines_rate_after_initial_reference_match(self):
        from test_client_clock import ClientClockTests
        phrases=['close the eastern window before the winter storm arrives','bring the heavy suitcase upstairs beside the wooden dresser','leave the broken bicycle outside behind the garden fence','take the narrow footpath across the bridge before sunrise','find the missing envelope underneath the dusty kitchen table','keep the old photographs inside the blue leather wallet','watch the silver airplane circle around the distant mountain','tell the visiting doctor about the strange recurring symptoms']
        with tempfile.TemporaryDirectory() as d:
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
                h.ingest(t,f.observation(h,serial=i+1,start=i*12,end=i*12+12,words=words))
            h.candidates=candidates
            for i in range(6):
                h.ingest(t,f.observation(h,serial=7+i,start=90+i,end=91+i,position=92+i))
                if i==0:self.assertIsNotNone(h.sessions[t]['reference'])
            state=h.sessions[t]
            self.assertTrue(state['rateVerified'])
            self.assertGreaterEqual(len(state['points']),8)
            self.assertGreater(state['windows'][-1]['end'],97)
            self.assertFalse(state.get('earlySpeech'))
