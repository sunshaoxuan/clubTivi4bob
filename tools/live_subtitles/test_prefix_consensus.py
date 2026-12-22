import tempfile
import unittest
from unittest.mock import patch
from live_engine import align

LINES=[
 ('we have to go before sunrise','we have to go toward the mountains'),
 ('it is time now to leave','it is time now for dinner'),
 ('you need to stay inside until dawn','you need to stay behind the gate'),
 ('the sun will rise behind these hills','the sun will rise above the lake'),
]
def sample(*,duplicate_scene=False):
 cues=[];words=[]
 for i,(a,b) in enumerate(LINES):
  at=[1,6,12,18][i]
  cues.append(dict(index=i,start=100+at,end=104+at,text=a))
  cues.append(dict(index=i+10,start=(400+at if duplicate_scene else 800+137*i),end=(404+at if duplicate_scene else 804+137*i),text=b))
  for j,w in enumerate(a.split()[:4]):words.append(dict(word=w,start=at+j*.25,end=at+j*.25+.2,probability=.95))
 return sorted(cues,key=lambda c:c['start']),words

class PrefixConsensusTests(unittest.TestCase):
    def test_repeated_prefixes_can_form_unique_timing_consensus(self):
        cues,words=sample();offset,anchors=align(words,cues,0)
        self.assertAlmostEqual(offset,100,delta=.1)
        self.assertEqual({a['cue'] for a in anchors},{0,1,2,3})
        self.assertTrue(all(a.get('sparseWords') for a in anchors))
        self.assertTrue(all('_prefix' not in a for a in anchors))

    def test_weak_or_competing_placements_are_refused(self):
        for kind in ['duplicate_scene','one_phrase','two_onsets','low_confidence','wrong_order','music']:
            with self.subTest(kind=kind):
                cues,words=sample(duplicate_scene=kind=='duplicate_scene')
                if kind=='one_phrase':
                    cues=[dict(index=i,start=101+5*i,end=105+5*i,text='we have to go elsewhere') for i in range(4)]
                    words=[dict(word=w,start=1+5*i+j*.25,end=1+5*i+j*.25+.2,probability=.95) for i in range(4) for j,w in enumerate('we have to go'.split())]
                elif kind=='two_onsets':words=words[:8]
                elif kind=='low_confidence':
                    for w in words:w['probability']=.3
                elif kind=='wrong_order':
                    for i in range(4):
                        for w in words[i*4:i*4+4]:w['start']+=i*i*7;w['end']+=i*i*7
                elif kind=='music':
                    for c in cues:c['text']='♪ '+c['text']
                self.assertIsNone(align(words,cues,0)[0])

    def test_clear_contradictory_continuation_cannot_be_ignored(self):
        cues,words=sample();expanded=[]
        for i in range(4):
            expanded.extend(words[i*4:i*4+4])
            at=words[i*4+3]['end']+.1
            expanded.append(dict(word='unrelated',start=at,end=at+.2,probability=.99))
        self.assertIsNone(align(expanded,cues,0)[0])

    def test_words_separated_by_long_silences_do_not_form_one_prefix(self):
        cues,words=sample()
        for i,w in enumerate(words):
            w['start']+=3*(i%4);w['end']+=3*(i%4)
        words.sort(key=lambda w:w['start'])
        self.assertIsNone(align(words,cues,0)[0])

    def test_interior_words_do_not_gain_invented_onsets(self):
        cues,words=sample()
        for i,(a,_) in enumerate(LINES):
            cues.append(dict(index=100+i,start=2500+i*30,end=2510+i*30,text='some preceding words '+a))
        self.assertIsNone(align(words,cues,0)[0])

    def test_real_viewer_entry_waits_for_new_evidence_and_emits_correct_times(self):
        from test_client_clock import ClientClockTests
        with tempfile.TemporaryDirectory() as directory:
            fixture=ClientClockTests();h=fixture.hub(directory);h.source='https://media.example.org/synthetic.m3u8'
            cues,words=sample();candidate=h.candidates[0];candidate['tracks']['en']=cues
            token=h.create(h.source,None,'en',['clientClockV1'])
            first=words[:12]
            h.ingest(token,fixture.observation(h,end=15,words=first))
            state=h.sessions[token];self.assertIsNone(state['reference'])
            self.assertAlmostEqual(state['sparseClockProposal']['intercept'],100)
            h.ingest(token,fixture.observation(h,serial=2,end=17,words=first))
            self.assertIsNone(state['reference'])
            h.ingest(token,fixture.observation(h,serial=3,end=22,words=words))
            self.assertIs(state['reference'],candidate);self.assertAlmostEqual(state['intercept'],100,delta=.1)
            en=next(t for t in h.response(token)['windows'][-1]['tracks'] if t['language']=='en')
            self.assertAlmostEqual(en['cues'][0]['start'],1,delta=.1)
            self.assertAlmostEqual(en['cues'][-1]['start'],18,delta=.1)

    def test_competing_subtitle_editions_do_not_select_first_provider(self):
        from test_client_clock import ClientClockTests
        with tempfile.TemporaryDirectory() as directory:
            fixture=ClientClockTests();h=fixture.hub(directory);cues,words=sample()
            h.candidates=[dict(page='one',tracks={'en':cues}),dict(page='two',tracks={'en':[{**c,'start':c['start']+30,'end':c['end']+30} for c in cues]})]
            token=h.create(h.source,None,'en',['clientClockV1'])
            h.ingest(token,fixture.observation(h,words=words,end=22))
            self.assertIsNone(h.sessions[token]['reference'])
            self.assertNotIn('sparseClockProposal',h.sessions[token])

    def test_unheard_fuzzy_prefixes_do_not_scan_reference_neighbors(self):
        cues=[dict(index=i,start=i*3,end=i*3+2,text=f'unrelated synthetic padding sequence item{i} here') for i in range(200)]
        words=[dict(word=w,start=i*.25,end=i*.25+.2,probability=.95) for i,w in enumerate('entirely different sample speech'.split())]
        with patch('live_engine.sum',side_effect=AssertionError('unheard fuzzy neighbors scanned'),create=True):
            self.assertIsNone(align(words,cues,0)[0])

    def test_placement_budget_refuses_before_clustering(self):
        from live_engine import prefix_clock_consensus,acoustic_norm
        cues=[];words=[]
        for i in range(3):
            text=LINES[i][0]
            cues.extend(dict(index=i*64+j,start=100+j*100+i*5,end=104+j*100+i*5,text=text) for j in range(64))
        for i in range(12):
            words.extend(dict(word=w,start=i*5+j*.25,end=i*5+j*.25+.2,probability=.95) for j,w in enumerate(LINES[i%3][0].split()[:4]))
        values={c['index']:acoustic_norm(c['text']) for c in cues};asr=[w['word'] for w in words]
        with patch('live_engine.consistent_sparse_group',side_effect=AssertionError('budget must reject before clustering')):
            self.assertEqual(prefix_clock_consensus(cues,values,asr,words,0,1),[])
