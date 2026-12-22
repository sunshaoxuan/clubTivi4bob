import tempfile
import unittest
from unittest.mock import patch
from live_engine import align as _align

def align(*args,**kwargs):
    kwargs.setdefault("prefix_fragments",[])
    return _align(*args,**kwargs)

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

    def streamed(self,directory):
        from test_client_clock import ClientClockTests
        fixture=ClientClockTests();h=fixture.hub(directory);cues,words=sample()
        h.candidates[0]['tracks']['en']=cues;token=h.create(h.source,None,'en',['clientClockV1'])
        def hear(i,epoch=1):
            origin=[0,5,11,17][i]
            current=[dict(w,start=w['start']-origin,end=w['end']-origin) for w in words[i*4:i*4+4]]
            h.ingest(token,fixture.observation(h,serial=i+1,epoch=epoch,start=origin,end=origin+5,words=current))
        return h,token,cues,hear

    def test_one_partial_phrase_per_window_accumulates_and_confirms(self):
        with tempfile.TemporaryDirectory() as d:
            h,t,_,hear=self.streamed(d)
            for i in range(3):hear(i);self.assertIsNone(h.sessions[t]['reference'])
            self.assertIn('sparseClockProposal',h.sessions[t])
            hear(3)
            self.assertAlmostEqual(h.sessions[t]['intercept'],100)
            self.assertIsNotNone(h.sessions[t]['reference'])
            for history in h.sessions[t]['prefixClocks'].values():
                self.assertTrue(all(all(isinstance(v,(int,float,bool)) for v in a.values()) for a in history.values()))

    def test_epoch_change_discards_partial_phrase_history(self):
        with tempfile.TemporaryDirectory() as d:
            h,t,_,hear=self.streamed(d)
            for i in range(3):hear(i)
            hear(3,epoch=2)
            self.assertIsNone(h.sessions[t]['reference'])
            self.assertNotIn('sparseClockProposal',h.sessions[t])

    def test_same_page_replacement_does_not_inherit_old_prefix_clock(self):
        with tempfile.TemporaryDirectory() as d:
            h,t,cues,hear=self.streamed(d)
            for i in range(3):hear(i)
            for c in cues:
                if c['index']<3:c['start']+=300;c['end']+=300
            hear(3)
            self.assertIsNone(h.sessions[t]['reference'])
            self.assertEqual(len(h.sessions[t]['prefixClocks']),1)
            stored=next(iter(h.sessions[t]['prefixClocks'].values()))
            self.assertEqual({a['cue'] for a in stored.values()},{3,13})

    def test_numeric_history_overflow_blocks_until_evidence_expires(self):
        from client_clock import accumulate_prefixes
        cues,_=sample();candidate={'page':'only'};session={'lastWindow':{'end':30}}
        many=[dict(cue=i,asrStart=1.,subtitleStart=101.,offset=100.,words=4,sparseWords=True,prefixConsensus=True,prefixGroup=i) for i in range(257)]
        self.assertIsNone(accumulate_prefixes(session,candidate,cues,many,30,[1.]))
        fresh=[dict(many[i],asrStart=1+i*6,subtitleStart=101+i*6) for i in range(3)]
        self.assertIsNone(accumulate_prefixes(session,candidate,cues,fresh,31,[1.]))
        self.assertIn('overflowUntil',next(iter(session['prefixClocks'].values())))

    def test_streamed_competing_scene_remains_ambiguous(self):
        with tempfile.TemporaryDirectory() as d:
            h,t,_,hear=self.streamed(d)
            h.candidates[0]['tracks']['en']=sample(duplicate_scene=True)[0]
            for i in range(4):hear(i)
            self.assertIsNone(h.sessions[t]['reference'])
            self.assertNotIn('sparseClockProposal',h.sessions[t])

    def test_streamed_standard_fps_is_considered_without_relaxing_proof(self):
        with tempfile.TemporaryDirectory() as d:
            h,t,cues,hear=self.streamed(d)
            for c in cues:
                c['start']=100+(c['start']-100)*.96
                c['end']=100+(c['end']-100)*.96
            for i in range(4):hear(i)
            self.assertIsNotNone(h.sessions[t]['reference'])
            self.assertAlmostEqual(h.sessions[t]['rate'],.96)
            self.assertAlmostEqual(h.sessions[t]['intercept'],100)

    def test_expired_numeric_evidence_does_not_complete_new_clock(self):
        from client_clock import accumulate_prefixes
        cues,_=sample();candidate={'page':'only'};session={'lastWindow':{'end':30}}
        old=[dict(cue=i,asrStart=1+i*6,subtitleStart=101+i*6,offset=100,words=4,sparseWords=True,prefixConsensus=True,prefixGroup=i) for i in range(3)]
        self.assertIsNotNone(accumulate_prefixes(session,candidate,cues,old,30,[1.]))
        session['lastWindow']['end']=330
        new=[dict(old[0],cue=3,asrStart=318,subtitleStart=118,prefixGroup=3)]
        self.assertIsNone(accumulate_prefixes(session,candidate,cues,new,330,[1.]))
        self.assertEqual(len(next(iter(session['prefixClocks'].values()))),1)

    def test_excess_candidate_editions_do_not_use_partial_history(self):
        from test_client_clock import ClientClockTests
        with tempfile.TemporaryDirectory() as d:
            f=ClientClockTests();h=f.hub(d);cues,words=sample()
            h.candidates=[dict(page=str(i),tracks={'en':cues}) for i in range(17)]
            t=h.create(h.source,None,'en',['clientClockV1'])
            h.ingest(t,f.observation(h,words=words,end=22))
            self.assertIsNone(h.sessions[t]['reference'])
            self.assertNotIn('prefixClocks',h.sessions[t])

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

    def test_competing_clocks_at_different_frame_rates_are_refused(self):
        from test_client_clock import ClientClockTests
        with tempfile.TemporaryDirectory() as d:
            f=ClientClockTests();h=f.hub(d);cues=[]
            for i,(a,b) in enumerate(LINES):
                at=1+20*i
                cues.extend([dict(index=i,start=100+at,end=104+at,text=a),
                             dict(index=10+i,start=400+.96*at,end=404+.96*at,text=b)])
            h.candidates[0]['tracks']['en']=sorted(cues,key=lambda c:c['start'])
            t=h.create(h.source,None,'en',['clientClockV1'])
            for i,(a,_) in enumerate(LINES):
                words=[dict(word=w,start=1+j*.25,end=1+j*.25+.2,probability=.95) for j,w in enumerate(a.split()[:4])]
                h.ingest(t,f.observation(h,serial=i+1,start=20*i,end=20*i+5,words=words))
            self.assertIsNone(h.sessions[t]['reference'])
            self.assertNotIn('sparseClockProposal',h.sessions[t])

    def test_later_contradictions_invalidate_retained_prefixes_and_proposal(self):
        from test_client_clock import ClientClockTests
        with tempfile.TemporaryDirectory() as d:
            f=ClientClockTests();h=f.hub(d);cues,words=sample()
            h.candidates[0]['tracks']['en']=cues;t=h.create(h.source,None,'en',['clientClockV1'])
            h.ingest(t,f.observation(h,words=words[:12],end=15))
            self.assertIn('sparseClockProposal',h.sessions[t])
            expanded=[]
            for i in range(3):
                expanded.extend(words[i*4:i*4+4]);at=words[i*4+3]['end']+.1
                expanded.append(dict(word='unrelated',start=at,end=at+.2,probability=.99))
            expanded.extend(words[12:])
            h.ingest(t,f.observation(h,serial=2,words=expanded,end=22))
            self.assertIsNone(h.sessions[t]['reference'])
            self.assertNotIn('sparseClockProposal',h.sessions[t])

    def test_rejected_onsets_cannot_return_as_shorter_observations(self):
        from client_clock import accumulate_prefixes
        cues,_=sample();candidate={'page':'only'};session={'lastWindow':{'end':30}}
        old=[dict(cue=i,asrStart=1+i*6,subtitleStart=101+i*6,offset=100,words=4,sparseWords=True,prefixConsensus=True,prefixGroup=i) for i in range(3)]
        self.assertIsNotNone(accumulate_prefixes(session,candidate,cues,old,30,[1.]))
        rejected=[dict(cue=a['cue'],asrStart=a['asrStart'],rejected=True) for a in old]
        self.assertIsNone(accumulate_prefixes(session,candidate,cues,rejected,31,[1.]))
        self.assertIsNone(accumulate_prefixes(session,candidate,cues,old,32,[1.]))

    def test_retained_competing_edition_counts_without_fresh_words(self):
        from test_client_clock import ClientClockTests
        with tempfile.TemporaryDirectory() as d:
            f=ClientClockTests();h=f.hub(d)
            texts_a=[a for a,_ in LINES]+['please bring the old map tonight']
            texts_b=['she left with her friends yesterday','take this letter to the captain','my father told me everything yesterday','there was someone at the station','he will never come back again']
            times_a=[1,6,12,45,55];times_b=[20,24,28,32,36]
            def track(texts,times,offset):
                return sorted([dict(index=i+shift,start=(offset+at if shift==0 else 2000+113*i),end=(offset+at+4 if shift==0 else 2004+113*i),text=text) for i,(text,at) in enumerate(zip(texts,times)) for shift in (0,10)],key=lambda c:c['start'])
            def speech(text,at):
                return [dict(word=w,start=at+j*.25,end=at+j*.25+.2,probability=.95) for j,w in enumerate(text.split()[:4])]
            h.candidates=[dict(page='a',tracks={'en':track(texts_a,times_a,100)}),dict(page='b',tracks={'en':track(texts_b,times_b,400)})]
            t=h.create(h.source,None,'en',['clientClockV1'])
            first=sum([speech(text,at) for text,at in zip(texts_a[:3],times_a[:3])]+[speech(text,at) for text,at in zip(texts_b,times_b)],[])
            first.sort(key=lambda w:w['start'])
            h.ingest(t,f.observation(h,words=first,end=40))
            for i in (3,4):
                h.ingest(t,f.observation(h,serial=i,start=times_a[i]-1,end=times_a[i]+4,words=speech(texts_a[i],1)))
            self.assertIsNone(h.sessions[t]['reference'])
            self.assertNotIn('sparseClockProposal',h.sessions[t])

    def test_legacy_align_does_not_enable_unconfirmed_fallback(self):
        from live_engine import align as legacy_align
        cues,words=sample()
        self.assertIsNone(legacy_align(words,cues,0)[0])

    def test_internally_ambiguous_edition_remains_a_competitor(self):
        from test_client_clock import ClientClockTests
        with tempfile.TemporaryDirectory() as d:
            f=ClientClockTests();h=f.hub(d);cues,words=sample()
            other=[dict(c,start=c['start']+30,end=c['end']+30) for c in sample(duplicate_scene=True)[0]]
            h.candidates=[dict(page='a',tracks={'en':cues}),dict(page='b',tracks={'en':other})]
            t=h.create(h.source,None,'en',['clientClockV1'])
            h.ingest(t,f.observation(h,words=words[:12],end=15))
            h.ingest(t,f.observation(h,serial=2,words=words,end=22))
            self.assertIsNone(h.sessions[t]['reference'])
            self.assertNotIn('sparseClockProposal',h.sessions[t])

    def test_overflowed_competing_edition_remains_a_veto(self):
        from test_client_clock import ClientClockTests
        with tempfile.TemporaryDirectory() as d:
            f=ClientClockTests();h=f.hub(d);cues,words=sample()
            texts=['she left with her friends yesterday','take this letter to the captain','my father told me everything yesterday','there was someone at the station','he will never come back again']
            other=[dict(index=i*64+j,start=400+20+i*4+j*1000,end=404+20+i*4+j*1000,text=text) for i,text in enumerate(texts) for j in range(64)]
            h.candidates=[dict(page='a',tracks={'en':cues}),dict(page='b',tracks={'en':sorted(other,key=lambda c:c['start'])})]
            t=h.create(h.source,None,'en',['clientClockV1'])
            first=words[:12]+[dict(word=w,start=20+i*4+j*.25,end=20+i*4+j*.25+.2,probability=.95) for i,text in enumerate(texts) for j,w in enumerate(text.split()[:4])]
            h.ingest(t,f.observation(h,words=first,end=40))
            self.assertIn('overflowUntil',next(v for k,v in h.sessions[t]['prefixClocks'].items() if k[0]=='b'))
            h.ingest(t,f.observation(h,serial=2,words=words,end=40))
            self.assertIsNone(h.sessions[t]['reference'])
            self.assertNotIn('sparseClockProposal',h.sessions[t])

    def test_all_bounded_out_histories_veto_instead_of_disappearing(self):
        from client_clock import accumulate_prefixes,track_fingerprint
        cues,_=sample();candidate={'page':'new'}
        a=dict(cue=1,asrStart=1.,subtitleStart=101.,offset=100.,words=4,sparseWords=True,prefixConsensus=True,prefixGroup=1)
        session={'lastWindow':{'end':30},'prefixClocks':{('old'+str(i),'fingerprint'):{(1,1.):a} for i in range(16)}}
        veto=accumulate_prefixes(session,candidate,cues,[a],30,[1.],require_fresh=False)
        self.assertTrue(veto[1][0]['ambiguousEvidence'])
        session={'lastWindow':{'end':30},'prefixClocks':{('new',track_fingerprint(cues)):{'overflowUntil':150}}}
        for fragments in ([],[a]):
            veto=accumulate_prefixes(session,candidate,cues,fragments,31,[1.],require_fresh=False)
            self.assertTrue(veto[1][0]['ambiguousEvidence'])
            self.assertFalse(veto[1][0]['freshEvidence'])

    def test_reference_and_observation_budgets_report_ambiguity(self):
        from live_engine import prefix_clock_consensus,acoustic_norm
        for references,observations in ((65,3),(64,12)):
            with self.subTest(references=references):
                cues=[dict(index=i*references+j,start=100+j*100+i*5,end=104+j*100+i*5,text=LINES[i][0]) for i in range(3) for j in range(references)]
                words=[dict(word=w,start=i*5+j*.25,end=i*5+j*.25+.2,probability=.95) for i in range(observations) for j,w in enumerate(LINES[i%3][0].split()[:4])]
                fragments=[]
                self.assertEqual(prefix_clock_consensus(cues,{c['index']:acoustic_norm(c['text']) for c in cues},[w['word'] for w in words],words,0,1,fragments),[])
                self.assertEqual(fragments,[{'blocked':True}])
