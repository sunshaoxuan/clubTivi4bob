import hashlib
import json
import tempfile
import time
import unittest
from unittest.mock import patch

from client_clock import RESOURCE_TIMELINE_FEATURE, _RESOURCE_EXPORTS
import test_client_clock as clock_fixture


class ClientResourceTests(unittest.TestCase):
    def hub(self, directory):
        hub = clock_fixture.ClientClockTests().hub(directory)
        hub.programme.update(catalogChannelId='synthetic-public-channel',
                             programmeSourceId='synthetic-reviewed-source',
                             startUtc=int(time.time())-60)
        hub.resource_identity = dict(hub.programme, title='Film', year=2011, imdbId='tt1416801',
                                     identityEvidence='official_movie_record')
        hub.resource_identity_programme = hub.programme['key']
        hub.candidates[0]['provenance'] = dict(en=dict(provider='SubDL', imdbId='tt1416801',
                                                      clientDeliveryAllowed=True))
        class ApprovedTestCache:
            @staticmethod
            def client_delivery_allowed(identity, candidate, language):
                return candidate.get('provenance', {}).get(language, {}).get('clientDeliveryAllowed') is True
        hub.cache = ApprovedTestCache()
        return hub

    def create(self, hub):
        return hub.create(hub.source, None, 'en', ['clientClockV1', RESOURCE_TIMELINE_FEATURE])

    def test_strict_delivery_never_uses_acoustic_windows(self):
        with tempfile.TemporaryDirectory() as directory:
            hub = self.hub(directory)
            with self.assertRaisesRegex(ValueError, 'resource_timeline_required'):
                hub.create(hub.source, None, 'en', ['clientClockV1', 'localAlignmentOnlyV1'])
            self.assertFalse(hub.sessions)
            token = hub.create(hub.source, None, 'en',
                               ['clientClockV1', RESOURCE_TIMELINE_FEATURE, 'localAlignmentOnlyV1'])
            with patch.object(hub, 'visible_windows', side_effect=AssertionError), \
                 patch.object(hub, 'drafting_clock', side_effect=AssertionError):
                response = hub.response(token)
                self.assertEqual(response['windows'], [])
                self.assertTrue(response['resourceManifest']['resources'])
                self.assertEqual(response['subtitleStatus']['phase'], 'available')

    def test_approved_original_cues_available_without_server_alignment(self):
        with tempfile.TemporaryDirectory() as directory:
            hub = self.hub(directory)
            token = self.create(hub)
            with patch('client_clock.align', side_effect=AssertionError('server alignment forbidden')):
                response = hub.response(token)
                self.assertEqual(response['windows'], [])
                manifest = response['resourceManifest']
                self.assertEqual(manifest['state'], 'available')
                item = manifest['resources'][0]
                body = hub.resource(token, item['id'], item['version'])
            self.assertEqual(hashlib.sha256(body).hexdigest(), item['version'])
            data = json.loads(body)
            self.assertEqual(data['programmeKey'], hub.programme['key'])
            self.assertEqual(data['tracks'][0]['cues'], hub.candidates[0]['tracks']['en'])
            self.assertIsNone(hub.sessions[token]['reference'])
            self.assertEqual(hub.sessions[token]['windows'], [])
            self.assertNotIn('source', data)
            self.assertNotIn('page', data)

    def test_cached_resource_selection_retains_authorized_reference_without_get(self):
        with tempfile.TemporaryDirectory() as directory:
            hub = self.hub(directory); token = self.create(hub)
            self.assertIsNone(hub.sessions[token].get('resourceReference'))
            seen = []
            with patch.object(hub, 'ensure_translation', side_effect=lambda session: seen.append(session.get('resourceReference'))):
                hub.response(token)
            self.assertIs(seen[0], hub.candidates[0])
            self.assertIsNone(hub.sessions[token]['reference'])
            hub.set_language(token, 'ja')
            with patch.object(hub, 'ensure_translation', side_effect=lambda session: seen.append(session.get('resourceReference'))):
                hub.response(token)
            self.assertIs(seen[-1], hub.candidates[0])
            hub.candidates[0]['provenance']['en']['clientDeliveryAllowed'] = False
            hub.response(token)
            self.assertIsNone(hub.sessions[token].get('resourceReference'))

    def test_player_hint_can_seed_search_but_cannot_authorize_full_file(self):
        import hashlib
        from programme_guide import ProgrammeGuide
        with tempfile.TemporaryDirectory() as directory:
            hub=self.hub(directory); guide=ProgrammeGuide()
            start=int(time.time())-30; stop=start+3600
            material=json.dumps(['synthetic-public-channel','Film',start,stop],
                                ensure_ascii=False,separators=(',',':'))
            context=dict(contextKind='player-epg-v1',catalogChannelId='synthetic-public-channel',
                         title='Film',startUtc=start,stopUtc=stop,
                         key='player-epg:'+hashlib.sha256(material.encode()).hexdigest(),
                         programmeSourceId='synthetic-reviewed-source',
                         identityEvidence='official_movie_record',imdbId='tt1416801')
            with patch.object(guide,'channel',return_value=dict(id='synthetic-public-channel')):
                _,(_,hub.programme)=guide.resolve(hub.source,context)
            with patch('programme_guide.film_alias',return_value=dict(
                    title='Film',year=2011,imdbId='tt1416801',
                    identityEvidence='reviewed_localized_title_pending_audio_verification')):
                hub.resource_identity=guide.player_search_identity(hub.programme)
            self.assertTrue(hub.resource_identity['searchable'])
            self.assertNotIn('programmeSourceId',hub.resource_identity)
            hub.resource_identity_programme=hub.programme['key']
            token=hub.create(hub.source,context,'en',['clientClockV1',RESOURCE_TIMELINE_FEATURE])
            self.assertEqual(hub.response(token)['resourceManifest']['resources'],[])
            with self.assertRaises(KeyError):hub.resource(token,'a'*64,'b'*64)

    def test_export_requires_current_server_programme_provenance(self):
        for fault in ('missing_source','missing_channel','missing_start','future_start',
                      'different_source','different_channel','different_start','different_stop',
                      'identity_key','unknown_context','player_context'):
            with self.subTest(fault=fault), tempfile.TemporaryDirectory() as directory:
                hub=self.hub(directory); token=self.create(hub)
                item=hub.response(token)['resourceManifest']['resources'][0]
                self.assertIsNotNone(hub.sessions[token].get('resourceReference'))
                if fault=='missing_source':hub.programme.pop('programmeSourceId')
                elif fault=='missing_channel':hub.programme.pop('catalogChannelId')
                elif fault=='missing_start':hub.programme.pop('startUtc')
                elif fault=='future_start':
                    hub.programme['startUtc']=hub.resource_identity['startUtc']=int(time.time())+60
                elif fault=='identity_key':hub.resource_identity['key']='other'
                elif fault=='unknown_context':hub.resource_identity['contextKind']='unknown'
                elif fault=='player_context':hub.programme['contextKind']='player-epg-v1'
                else:
                    field={'different_source':'programmeSourceId','different_channel':'catalogChannelId',
                           'different_start':'startUtc','different_stop':'stopUtc'}[fault]
                    value=hub.resource_identity[field]
                    hub.resource_identity[field]=value+1 if isinstance(value,(int,float)) else 'other'
                self.assertEqual(hub.response(token)['resourceManifest']['resources'],[])
                self.assertIsNone(hub.sessions[token].get('resourceReference'))
                with self.assertRaises(KeyError):hub.resource(token,item['id'],item['version'])

    def test_server_guide_title_resolution_is_independent_of_acoustic_lock(self):
        with tempfile.TemporaryDirectory() as directory:
            hub=self.hub(directory); token=self.create(hub)
            hub.resource_identity['identityEvidence']='exact_unique_title_metadata_pending_audio_verification'
            self.assertEqual(len(hub.response(token)['resourceManifest']['resources']),1)
            self.assertEqual(hub.sessions[token]['windows'],[])
            self.assertIsNone(hub.sessions[token]['intercept'])

    def multilingual_candidates(self, hub):
        english = hub.candidates[0]
        japanese = [dict(cue, text='合成字幕 '+str(cue['index'])) for cue in english['tracks']['en']]
        richer = {**english, 'page': 'synthetic-second-provider',
            'tracks': {**english['tracks'], 'ja': japanese},
            'provenance': {**english['provenance'], 'ja': dict(
                provider='SubDL', imdbId='tt1416801', clientDeliveryAllowed=True)}}
        hub.candidates = [english, richer]
        return richer

    def test_same_reference_prefers_authorized_requested_language(self):
        with tempfile.TemporaryDirectory() as directory:
            hub = self.hub(directory); self.multilingual_candidates(hub)
            token = hub.create(hub.source, None, 'ja', ['clientClockV1', RESOURCE_TIMELINE_FEATURE])
            response = hub.response(token); items = response['resourceManifest']['resources']
            self.assertEqual(len(items), 1)
            self.assertIn('ja', items[0]['languages'])
            data = json.loads(hub.resource(token, items[0]['id'], items[0]['version']))
            self.assertEqual({track['language'] for track in data['tracks']}, {'en', 'ja'})

    def test_alternate_chinese_script_preserves_per_track_permissions_and_edition(self):
        for requested, alternate in [('zh-CN', 'zh-TW'), ('zh-TW', 'zh-CN')]:
            for fault in ('none', 'denied', 'different_edition'):
                with self.subTest(requested=requested, fault=fault), tempfile.TemporaryDirectory() as directory:
                    hub = self.hub(directory)
                    original = hub.candidates[0]
                    translated = [dict(c, text='合成中文字幕 '+str(c['index'])) for c in original['tracks']['en']]
                    other = {**original, 'page':'synthetic-chinese-provider',
                        'tracks':{**original['tracks'], alternate: translated},
                        'provenance':{**original['provenance'], alternate:dict(
                            provider='SyntheticChinese', clientDeliveryAllowed=fault != 'denied')}}
                    if fault == 'different_edition':
                        other['tracks']['en'] = [dict(c, start=c['start']+20, end=c['end']+20) for c in original['tracks']['en']]
                    hub.candidates = [original, other]
                    token = hub.create(hub.source, None, requested, ['clientClockV1', RESOURCE_TIMELINE_FEATURE])
                    items = hub.response(token)['resourceManifest']['resources']
                    from subtitle_edition import track_fingerprint
                    original_hash = track_fingerprint(original['tracks']['en'])
                    item = next(row for row in items if row['referenceVersion'] == original_hash)
                    self.assertEqual(alternate in item['languages'], fault == 'none')
                    self.assertIn('en', item['languages'])
                    body = json.loads(hub.resource(token, item['id'], item['version']))
                    self.assertLessEqual(len(body['tracks']), 3)
                    self.assertEqual(alternate in {t['language'] for t in body['tracks']}, fault == 'none')

    def test_pin_exports_its_actual_language_independently_of_preference(self):
        with tempfile.TemporaryDirectory() as directory:
            hub = self.hub(directory); richer = self.multilingual_candidates(hub)
            token = self.create(hub)
            variant = hub.variant_catalog().track(richer, 'ja')['id']
            hub.set_language(token, 'en', variant=variant)
            response = hub.response(token); items = response['resourceManifest']['resources']
            self.assertEqual(response['subtitleStatus']['activeVariantId'], variant)
            self.assertIn(variant, items[0]['variantIds'])
            data = json.loads(hub.resource(token, items[0]['id'], items[0]['version']))
            self.assertIn('ja', {track['language'] for track in data['tracks']})

    def test_acoustic_language_can_request_only_an_independently_permitted_track(self):
        with tempfile.TemporaryDirectory() as directory:
            hub=self.hub(directory); richer=self.multilingual_candidates(hub)
            token=self.create(hub)
            hub.set_audio_language(token, 'ja')
            item=hub.response(token)['resourceManifest']['resources'][0]
            self.assertIn('ja', item['languages'])
            self.assertEqual(hub.sessions[token]['language'], 'en')
            self.assertIsNone(hub.sessions[token]['intercept'])
            richer['provenance']['ja']['clientDeliveryAllowed']=False
            items=hub.response(token)['resourceManifest']['resources']
            self.assertTrue(all('ja' not in item['languages'] for item in items))
            with self.assertRaises(ValueError):hub.set_audio_language(token, 'private-unknown')
            legacy=hub.create(hub.source,None,'en',['clientClockV1'])
            with self.assertRaises(ValueError):hub.set_audio_language(legacy, 'ja')

    def test_shared_reference_preserves_acoustic_and_preferred_tracks(self):
        with tempfile.TemporaryDirectory() as directory:
            hub=self.hub(directory); japanese=self.multilingual_candidates(hub)
            base=hub.candidates[0]
            chinese={**base,'page':'synthetic-chinese',
                'tracks':{**base['tracks'],'zh-CN':[dict(c,text='合成中文') for c in base['tracks']['en']]},
                'provenance':{**base['provenance'],'zh-CN':dict(provider='SyntheticChinese',clientDeliveryAllowed=True)}}
            hub.candidates=[chinese,japanese]
            token=hub.create(hub.source,None,'zh-CN',['clientClockV1',RESOURCE_TIMELINE_FEATURE])
            hub.set_audio_language(token,'ja')
            items=hub.response(token)['resourceManifest']['resources']
            self.assertEqual(len(items),1)
            self.assertEqual(set(items[0]['languages']),{'en','ja','zh-CN'})
            japanese['provenance']={**japanese['provenance'],'en':{
                **japanese['provenance']['en'],'clientDeliveryAllowed':False}}
            # Only the separately licensed Japanese file is borrowed; the
            # English reference still comes from the approved first provider.
            self.assertEqual(set(hub.response(token)['resourceManifest']['resources'][0]['languages']),{'en','ja','zh-CN'})
            japanese['provenance']['ja']['clientDeliveryAllowed']=False
            self.assertTrue(all('ja' not in r['languages'] for r in hub.response(token)['resourceManifest']['resources']))
            japanese['provenance']['en']['clientDeliveryAllowed']=True
            japanese['provenance']['ja']['clientDeliveryAllowed']=True
            japanese['tracks']={tag:[dict(c,start=c['start']+2,end=c['end']+2) for c in cues]
                                for tag,cues in japanese['tracks'].items()}
            split=hub.response(token)['resourceManifest']['resources']
            self.assertEqual(len(split),2)
            self.assertTrue(all(not {'ja','zh-CN'} <= set(r['languages']) for r in split))

    def test_export_cache_does_not_reuse_generated_acoustic_flags(self):
        for first_generated in (False,True):
            with self.subTest(first_generated=first_generated), tempfile.TemporaryDirectory() as directory:
                hub=self.hub(directory); richer=self.multilingual_candidates(hub)
                hub.candidates=[richer]
                token=hub.create(hub.source,None,'ja',['clientClockV1',RESOURCE_TIMELINE_FEATURE])
                versions=[]
                for generated in (first_generated,not first_generated):
                    hub.candidates=[{**richer,'provenance':{**richer['provenance'],
                        'ja':{**richer['provenance']['ja'],'generated':generated}}}]
                    item=hub.response(token)['resourceManifest']['resources'][0]
                    data=json.loads(hub.resource(token,item['id'],item['version']))
                    self.assertEqual(next(t for t in data['tracks'] if t['language']=='ja')['generated'],generated)
                    versions.append(item['version'])
                self.assertNotEqual(*versions)

    def test_pinned_generated_display_retains_original_acoustic_track(self):
        from subtitle_edition import track_fingerprint
        with tempfile.TemporaryDirectory() as directory:
            hub=self.hub(directory); original=self.multilingual_candidates(hub)
            generated={**original,'page':'synthetic-generated','provenance':{
                **original['provenance'],'ja':{**original['provenance']['ja'],'generated':True,
                'referenceFingerprint':track_fingerprint(original['tracks']['en'])}}}
            hub.candidates=[original,generated]
            token=self.create(hub); pin=hub.variant_catalog().track(generated,'ja')['id']
            hub.set_language(token,'en',variant=pin); hub.set_audio_language(token,'ja')
            item=hub.response(token)['resourceManifest']['resources'][0]
            raw=json.loads(hub.resource(token,item['id'],item['version']))
            self.assertEqual(len(raw['tracks']),3)
            self.assertEqual({(t['language'],t['generated']) for t in raw['tracks']},
                             {('en',False),('ja',False),('ja',True)})
            self.assertIn(pin,item['variantIds'])

    def test_legacy_session_does_not_gain_resource_download(self):
        with tempfile.TemporaryDirectory() as directory:
            hub = self.hub(directory)
            token = hub.create(hub.source, None, 'en', ['clientClockV1'])
            self.assertNotIn('resourceManifest', hub.response(token))
            with self.assertRaises(KeyError):
                hub.resource(token, 'a' * 64, 'b' * 64)

    def test_permission_identity_and_programme_gaps_fail_closed(self):
        for fault in ('no_permission', 'denied', 'wrong_imdb', 'identity_missing', 'stale_identity', 'stale_programme', 'guide_gap'):
            with self.subTest(fault=fault), tempfile.TemporaryDirectory() as directory:
                hub = self.hub(directory); token = self.create(hub)
                item = hub.response(token)['resourceManifest']['resources'][0]
                facts = hub.candidates[0]['provenance']['en']
                if fault == 'no_permission': facts.pop('clientDeliveryAllowed')
                elif fault == 'denied': facts['clientDeliveryAllowed'] = False
                elif fault == 'wrong_imdb': facts['imdbId'] = 'tt1234567'
                elif fault == 'identity_missing': hub.resource_identity = None
                elif fault == 'stale_identity': hub.resource_identity_programme = 'old'
                elif fault == 'stale_programme': hub.programme = {**hub.programme, 'key': 'new'}
                else: hub.gap = True
                self.assertEqual(hub.response(token)['resourceManifest']['resources'], [])
                with self.assertRaises(KeyError): hub.resource(token, item['id'], item['version'])

    def test_changed_cues_revoke_previous_version_and_never_reuse_offsets(self):
        with tempfile.TemporaryDirectory() as directory:
            hub = self.hub(directory); token = self.create(hub)
            before = hub.response(token)['resourceManifest']['resources'][0]
            hub.candidates = [{**hub.candidates[0], 'tracks': {'en': [
                {**cue, 'start': cue['start'] + 2, 'end': cue['end'] + 2}
                for cue in hub.candidates[0]['tracks']['en']]}}]
            after = hub.response(token)['resourceManifest']['resources'][0]
            self.assertNotEqual(before['version'], after['version'])
            with self.assertRaises(KeyError): hub.resource(token, before['id'], before['version'])
            self.assertIsNone(hub.sessions[token]['intercept'])

    def test_modern_session_never_runs_server_acoustic_alignment(self):
        with tempfile.TemporaryDirectory() as directory:
            helper = clock_fixture.ClientClockTests(); hub = self.hub(directory); token = self.create(hub)
            with patch('client_clock.align', side_effect=AssertionError('server alignment forbidden')):
                hub.ingest(token, helper.observation(hub))
                with self.assertRaisesRegex(ValueError, 'local_alignment_required'):
                    hub.ingest(token, helper.observation(hub, words=[dict(word='private dialogue')]))
            self.assertEqual(hub.sessions[token]['windows'], [])

    def test_bad_cue_data_and_overlong_resources_are_not_exported(self):
        for fault in ('nonfinite', 'unsorted', 'oversize', 'short'):
            with self.subTest(fault=fault), tempfile.TemporaryDirectory() as directory:
                hub = self.hub(directory); token = self.create(hub)
                cues = hub.candidates[0]['tracks']['en']
                if fault == 'nonfinite': cues[0]['start'] = float('nan')
                elif fault == 'unsorted': cues.reverse()
                elif fault == 'oversize': cues[0]['text'] = 'x' * 8193
                else: del cues[2:]
                if fault == 'nonfinite':
                    with self.assertRaises(ValueError): hub.response(token)
                else:
                    self.assertEqual(hub.response(token)['resourceManifest']['resources'], [])

    def test_export_cache_has_a_global_bound(self):
        with tempfile.TemporaryDirectory() as directory:
            hub = self.hub(directory)
            for number in range(20):
                hub.programme = {**hub.programme, 'key': 'p' + str(number)}
                hub.resource_identity_programme = hub.programme['key']
                hub.resource_identity['key'] = hub.programme['key']
                self.create(hub)
                hub.response(next(reversed(hub.sessions)))
            self.assertLessEqual(len(_RESOURCE_EXPORTS), 8)
            self.assertLessEqual(sum(len(row[1]) for row in _RESOURCE_EXPORTS.values()), 8 * 1024 * 1024)


if __name__ == '__main__':
    unittest.main()

class ClientDeliveryPolicyTests(unittest.TestCase):
    def fixture(self, directory):
        import os
        from pathlib import Path
        from subtitle_cache import SubtitleCache
        from subtitle_edition import track_fingerprint
        root = Path(directory); root.chmod(0o700)
        policy = root / 'delivery.json'
        cache = SubtitleCache(root / 'cache', clock=lambda: 1000,
            delivery_policy_path=policy, delivery_policy_owner=os.getuid(),
            delivery_scope='internal-qa')
        cues = [dict(index=i, start=i*3., end=i*3.+2, text='Synthetic line '+str(i))
                for i in range(3)]
        candidate = dict(tracks=dict(en=cues), provenance=dict(en=dict(
            provider='Synthetic', imdbId='tt1416801', clientDeliveryAllowed=True)))
        identity = dict(imdbId='tt1416801')
        row = dict(imdbId='tt1416801', language='en', trackSha256=track_fingerprint(cues),
            provider='Synthetic', scope='internal-qa', approvalId='synthetic-test-only',
            expiresUtc=1100, allowDerivedTranslations=False)
        def save(rows):
            policy.write_text(json.dumps(dict(schemaVersion=1, resources=rows)))
            policy.chmod(0o600)
        return cache, candidate, identity, row, policy, save

    def test_provider_cannot_authorize_its_own_file(self):
        with tempfile.TemporaryDirectory() as directory:
            cache, candidate, identity, *_ = self.fixture(directory)
            self.assertFalse(cache.client_delivery_allowed(identity, candidate, 'en'))

    def test_permission_bound_to_exact_blob_film_provider_scope_and_expiry(self):
        for fault in ('none', 'hash', 'film', 'provider', 'scope', 'expired', 'extra'):
            with self.subTest(fault=fault), tempfile.TemporaryDirectory() as directory:
                cache, candidate, identity, row, policy, save = self.fixture(directory)
                if fault == 'hash': row['trackSha256'] = '0'*64
                elif fault == 'film': row['imdbId'] = 'tt1234567'
                elif fault == 'provider': row['provider'] = 'Other'
                elif fault == 'scope': row['scope'] = 'session-viewing'
                elif fault == 'expired': row['expiresUtc'] = 1000
                elif fault == 'extra': row['untrusted'] = True
                save([row])
                self.assertEqual(cache.client_delivery_allowed(identity, candidate, 'en'), fault == 'none')
                policy.unlink()
                self.assertFalse(cache.client_delivery_allowed(identity, candidate, 'en'))

    def test_untrusted_policy_objects_and_replacement_fail_closed(self):
        import os
        for fault in ('symlink', 'writable', 'parent', 'owner', 'malformed', 'hardlink'):
            with self.subTest(fault=fault), tempfile.TemporaryDirectory() as directory:
                cache, candidate, identity, row, policy, save = self.fixture(directory)
                save([row])
                self.assertTrue(cache.client_delivery_allowed(identity, candidate, 'en'))
                if fault == 'symlink':
                    other = policy.with_name('other'); policy.rename(other); policy.symlink_to(other)
                elif fault == 'writable': policy.chmod(0o666)
                elif fault == 'parent': policy.parent.chmod(0o777)
                elif fault == 'owner': cache.delivery_policy_owner = os.getuid()+1
                elif fault == 'malformed': policy.write_text('{bad-json')
                else: os.link(policy, policy.with_name('alias'))
                self.assertFalse(cache.client_delivery_allowed(identity, candidate, 'en'))

    def test_direct_permission_names_the_actual_target_provider(self):
        from subtitle_edition import track_fingerprint
        for provider, expected in [('OtherProvider', True), ('Synthetic', False)]:
            with self.subTest(provider=provider), tempfile.TemporaryDirectory() as directory:
                cache, candidate, identity, row, policy, save = self.fixture(directory)
                candidate['tracks']['ja']=[dict(c, text='合成字幕') for c in candidate['tracks']['en']]
                candidate['provenance']['ja']=dict(provider='OtherProvider')
                row.update(language='ja', provider=provider,
                    trackSha256=track_fingerprint(candidate['tracks']['ja']))
                save([row])
                self.assertEqual(cache.client_delivery_allowed(identity,candidate,'ja'), expected)
                candidate['provenance']['ja']['imdbId']='tt1234567'
                self.assertFalse(cache.client_delivery_allowed(identity,candidate,'ja'))

    def test_derived_permission_still_names_and_requires_the_source_provider(self):
        from subtitle_edition import track_fingerprint
        for provider, expected in [('Synthetic', True), ('OtherProvider', False)]:
            with self.subTest(provider=provider), tempfile.TemporaryDirectory() as directory:
                cache, candidate, identity, row, policy, save = self.fixture(directory)
                candidate['tracks']['ja']=[dict(c, text='合成翻译') for c in candidate['tracks']['en']]
                candidate['provenance']['ja']=dict(provider='SyntheticAI',generated=True,
                    translatedFrom='en',referenceFingerprint=track_fingerprint(candidate['tracks']['en']))
                row.update(provider=provider,allowDerivedTranslations=True)
                save([row])
                with patch.object(cache.ai,'permits_translation',return_value=True):
                    self.assertEqual(cache.client_delivery_allowed(identity,candidate,'ja'), expected)
                with patch.object(cache.ai,'permits_translation',return_value=False):
                    self.assertFalse(cache.client_delivery_allowed(identity,candidate,'ja'))

    def test_new_language_needs_separate_permission(self):
        with tempfile.TemporaryDirectory() as directory:
            cache, candidate, identity, row, policy, save = self.fixture(directory)
            save([row]); candidate['tracks']['ja'] = [dict(c, text='合成') for c in candidate['tracks']['en']]
            self.assertFalse(cache.client_delivery_allowed(identity, candidate, 'ja'))
            self.assertTrue(cache.client_delivery_allowed(identity, candidate, 'en'))


class AnonymousResourceTranslationTests(unittest.TestCase):
    def hub(self, directory, *, derived=False):
        import threading
        from subtitle_ai import SubtitleAI
        cache,candidate,_,row,_,save=ClientDeliveryPolicyTests().fixture(directory)
        cache.delivery_scope='session-viewing'
        row.update(scope='session-viewing',allowDerivedTranslations=derived)
        save([row]);candidate['page']='synthetic-approved-original'
        hub=ClientResourceTests().hub(directory)
        hub.cache=cache;hub.candidates=[candidate];hub.discovery_generation=0
        hub.stop_event=threading.Event();hub.resource_identity['searchable']=True
        def forbidden(*args,**kwargs):raise AssertionError('paid transport forbidden in resource mode')
        cache.ai=SubtitleAI(cache.root/'.ai',forbidden)
        token=hub.create(hub.source,None,'ja',['clientClockV1',RESOURCE_TIMELINE_FEATURE])
        return hub,token,row,save

    def test_source_grant_or_derived_grant_never_creates_anonymous_paid_job(self):
        import threading
        for derived in (False,True):
            with self.subTest(derived=derived), tempfile.TemporaryDirectory() as directory:
                hub,token,_,_=self.hub(directory,derived=derived)
                with patch('client_clock.TRANSLATION_SLOTS',threading.BoundedSemaphore(2)), \
                     patch('client_clock.threading.Thread',side_effect=AssertionError('no paid worker')), \
                     patch.object(hub.cache,'with_ai_translation',side_effect=AssertionError('no paid job')):
                    response=hub.response(token)
                    self.assertEqual(len(response['resourceManifest']['resources']),1)
                    self.assertIsNone(response['subtitleStatus'].get('translation'))
                    self.assertFalse(getattr(hub,'translation_jobs',{}))
                    self.assertEqual(hub.sessions[token]['windows'],[])
                    self.assertIsNone(hub.sessions[token]['reference'])

    def test_poll_retries_and_client_claims_cannot_acquire_paid_authority(self):
        from concurrent.futures import ThreadPoolExecutor
        with tempfile.TemporaryDirectory() as directory:
            hub,token,_,_=self.hub(directory,derived=True)
            observation=clock_fixture.ClientClockTests().observation(hub,
                playbackVerified=True,callerQuota=100,alignmentLocked=True)
            hub.ingest(token,observation)
            with patch.object(hub.cache,'with_ai_translation',return_value=hub.candidates) as paid:
                with ThreadPoolExecutor(max_workers=8) as pool:
                    responses=list(pool.map(lambda _:hub.response(token),range(32)))
                for language in ('zh-CN','ko','ja','zh-TW','ja'):
                    hub.set_language(token,language);hub.response(token)
                self.assertTrue(all(len(r['resourceManifest']['resources'])==1 for r in responses))
                self.assertFalse(getattr(hub,'translation_jobs',{}))
                paid.assert_not_called()
            self.assertIsNone(hub.sessions[token]['reference'])

    def test_existing_permitted_translation_can_render_without_scheduling(self):
        from subtitle_edition import track_fingerprint
        for derived in (False,True):
            with self.subTest(derived=derived), tempfile.TemporaryDirectory() as directory:
                hub,token,_,_=self.hub(directory,derived=derived)
                candidate=hub.candidates[0];english=candidate['tracks']['en']
                candidate['tracks']['ja']=[dict(c,text='私たちは駅に向かいます。') for c in english]
                candidate['provenance']['ja']=dict(provider='SyntheticAI',generated=True,
                    translatedFrom='en',referenceFingerprint=track_fingerprint(english))
                with patch.object(hub.cache,'with_ai_translation',side_effect=AssertionError('no new translation')):
                    item=hub.response(token)['resourceManifest']['resources'][0]
                    body=json.loads(hub.resource(token,item['id'],item['version']))
                    self.assertEqual('ja' in {track['language'] for track in body['tracks']},derived)
                    self.assertFalse(getattr(hub,'translation_jobs',{}))

    def test_legacy_verified_playback_keeps_existing_translation_path(self):
        from subtitle_ai import SubtitleAI
        with tempfile.TemporaryDirectory() as directory:
            hub,_,_,_=self.hub(directory)
            helper=clock_fixture.ClientClockTests();candidate=helper.hub(directory).candidates[0]
            candidate['provenance']=dict(en=dict(provider='SubDL',imdbId='tt1416801'))
            hub.candidates=[candidate]
            calls=[]
            def transport(instruction,data):
                calls.append(instruction)
                return {'rows':[dict(id=c['id'],text='私たちは駅に向かいます。') for c in data['cues']]}
            hub.cache.ai=SubtitleAI(hub.cache.root/'.ai',transport)
            token=hub.create(hub.source,None,'ja',['clientClockV1'])
            words=[dict(word=cue['text'],start=i*3,end=i*3+1,probability=.99)
                   for i,cue in enumerate(candidate['tracks']['en'][:3],1)]
            hub.ingest(token,helper.observation(hub,words=words))
            self.assertIs(hub.sessions[token]['reference'],candidate)
            self.assertEqual(hub.sessions[token]['intercept'],100.)
            hub.response(token)
            deadline=time.monotonic()+4
            while time.monotonic()<deadline and not ('ja' in hub.candidates[0]['tracks']
                    and all(not row['running'] for row in getattr(hub,'translation_jobs',{}).values())):
                time.sleep(.01)
            self.assertIn('ja',hub.candidates[0]['tracks'])
            self.assertEqual(len(calls),2)
            hub.response(token)
            self.assertIsNone(hub.ensure_translation(hub.sessions[token]))
            self.assertEqual(len(calls),2)


class ResourceHttpTests(unittest.TestCase):
    def test_anonymous_session_and_language_http_entry_cannot_schedule_paid_work(self):
        import threading
        import urllib.request
        import service
        with tempfile.TemporaryDirectory() as directory:
            hub,_,row,save=AnonymousResourceTranslationTests().hub(directory)
            ready=threading.Event();servers=[];original=service.BoundedHTTPServer
            def factory(*args,**kwargs):
                server=original(*args,**kwargs);servers.append(server);ready.set();return server
            with patch.object(service,'BoundedHTTPServer',side_effect=factory), \
                 patch.object(hub.cache,'with_ai_translation',side_effect=AssertionError('no paid work')):
                thread=threading.Thread(target=service.serve,args=(hub,'127.0.0.1',0),daemon=True)
                thread.start();self.assertTrue(ready.wait(3));server=servers[0]
                base='http://127.0.0.1:%s'%server.server_address[1]
                try:
                    body=json.dumps(dict(source=hub.source,language='ja',
                        features=['clientClockV1',RESOURCE_TIMELINE_FEATURE])).encode()
                    request=urllib.request.Request(base+'/sessions',data=body,
                        headers={'Content-Type':'application/json'})
                    with urllib.request.urlopen(request,timeout=2) as response:
                        created=json.load(response);self.assertEqual(response.status,200)
                    token=created['session'];self.assertEqual(len(created['resourceManifest']['resources']),1)
                    self.assertIsNone(created['subtitleStatus']['translation'])
                    for derived,expiry,expected in [(False,1100,1),(True,1100,1),(True,999,0),(True,1200,1)]:
                        row.update(allowDerivedTranslations=derived,expiresUtc=expiry);save([row])
                        with urllib.request.urlopen(base+'/sessions/'+token+'?language=zh-CN',timeout=2) as response:
                            data=json.load(response)
                        self.assertEqual(len(data['resourceManifest']['resources']),expected)
                        self.assertIsNone(data['subtitleStatus']['translation'])
                        self.assertFalse(getattr(hub,'translation_jobs',{}))
                finally:
                    server.shutdown();server.server_close();thread.join(3)

    def test_real_get_route_preserves_exact_content_and_refuses_revoked_version(self):
        import threading
        import urllib.request
        import urllib.error
        import service
        with tempfile.TemporaryDirectory() as directory:
            hub = ClientResourceTests().hub(directory)
            token = ClientResourceTests().create(hub)
            item = hub.response(token)['resourceManifest']['resources'][0]
            ready = threading.Event(); servers = []
            original = service.BoundedHTTPServer
            def factory(*args, **kwargs):
                server = original(*args, **kwargs); servers.append(server); ready.set(); return server
            with patch.object(service, 'BoundedHTTPServer', side_effect=factory):
                thread = threading.Thread(target=service.serve, args=(hub, '127.0.0.1', 0), daemon=True)
                thread.start(); self.assertTrue(ready.wait(3))
                server = servers[0]
                url = 'http://127.0.0.1:%s/sessions/%s/resources/%s/%s' % (
                    server.server_address[1], token, item['id'], item['version'])
                try:
                    with urllib.request.urlopen(url, timeout=2) as response:
                        raw = response.read(); self.assertEqual(response.status, 200)
                        self.assertEqual(response.headers['Cache-Control'], 'no-store')
                    self.assertEqual(hashlib.sha256(raw).hexdigest(), item['version'])
                    ClientResourceTests().multilingual_candidates(hub)
                    metadata = 'http://127.0.0.1:%s/sessions/%s?language=en&audioLanguage=ja' % (server.server_address[1], token)
                    with urllib.request.urlopen(metadata, timeout=2) as response:
                        adapted = json.load(response)
                    self.assertEqual(hub.sessions[token]['resourceAudioLanguage'], 'ja')
                    self.assertIn('ja', adapted['resourceManifest']['resources'][0]['languages'])
                    self.assertEqual(adapted['windows'], [])
                    hub.candidates[0]['provenance']['en']['clientDeliveryAllowed'] = False
                    with self.assertRaises(urllib.error.HTTPError) as error:
                        urllib.request.urlopen(url, timeout=2)
                    self.assertEqual(error.exception.code, 404)
                    self.assertEqual(error.exception.read(), b'{"error":"subtitle_resource_unavailable"}')
                finally:
                    server.shutdown(); server.server_close(); thread.join(3)


class ResourceNegotiationCompatibilityTests(unittest.TestCase):
    def fixture(self, directory):
        cache, _, _, row, policy, save = ClientDeliveryPolicyTests().fixture(directory)
        hub = ClientResourceTests().hub(directory)
        hub.cache = cache
        return hub, cache, row, policy, save

    def test_original_picker_omits_subtitle_cat_and_recovers_stale_pin(self):
        with tempfile.TemporaryDirectory() as directory:
            hub, _, _, _, _ = self.fixture(directory)
            row = hub.candidates[0]
            row['provenance']['en'] = dict(provider='OpenSubtitles via Stremio', sha256='1'*64,
                imdbId='tt1416801', identityLookup='https://opensubtitles-v3.strem.io/subtitles/movie/tt1416801.json',
                url='https://subs5.strem.io/en/download/subencoding-stremio-utf8/src-api/file/1')
            row['tracks']['zh-CN'] = [dict(c, text='字幕'+str(c['index'])) for c in row['tracks']['en']]
            row['provenance']['zh-CN'] = dict(provider='Subtitle Cat')
            hub.candidates = [row]
            pin = hub.variant_catalog().track(row, 'zh-CN')['id']
            token = hub.create(hub.source, None, 'zh-CN', ['clientClockV1', RESOURCE_TIMELINE_FEATURE,
                               'localAlignmentOnlyV1', 'originalSrtV1', 'originalDisplayV1'])
            hub.set_language(token, 'zh-CN', variant=pin)
            response = hub.response(token)
            status = response['subtitleStatus']
            self.assertEqual([v['language'] for v in status['variantCandidates']], ['en'])
            self.assertIsNone(status['selectedVariantId'])
            self.assertEqual(status['resourceLanguages'], ['en'])
            self.assertEqual(response['resourceManifest']['resources'][0]['languages'], ['en'])

    def test_subtitle_cat_direct_pair_requires_capability_and_film_binding(self):
        with tempfile.TemporaryDirectory() as directory:
            hub, _, _, _, _ = self.fixture(directory)
            row = hub.candidates[0]
            label = 'Film.2011.720p-[TEST].ENG'
            row['tracks']['zh-CN'] = [dict(c, text='字幕'+str(c['index'])) for c in row['tracks']['en']]
            for tag, number in [('en', '1'), ('zh-CN', '2')]:
                row['provenance'][tag] = dict(provider='Subtitle Cat', language=tag, label=label,
                    sha256=number*64, url=f'https://www.subtitlecat.com/subs/{number}/{label}-{tag}.srt')
            hub.candidates = [row]
            features = ['clientClockV1', RESOURCE_TIMELINE_FEATURE, 'localAlignmentOnlyV1',
                        'originalSrtV1', 'originalDisplayV1']
            legacy = hub.create(hub.source, None, 'zh-CN', features)
            token = hub.create(hub.source, None, 'zh-CN', features+['subtitleCatSrtV1'])
            def resources(t=token):
                return hub.response(t)['resourceManifest']['resources']
            self.assertEqual(resources(legacy), [])
            paired, = resources()
            self.assertEqual(paired['languages'], ['en', 'zh-CN'])
            self.assertEqual(paired['displaySrt']['originalSrt']['fileId'], f'cat:2/{label}-zh-CN.srt')
            self.assertNotIn('https:', json.dumps(paired))
            hub.set_language(token, 'zh-CN', variant=paired['variantIds'][-1])
            self.assertEqual(resources(), [paired])
            with patch.dict(row['provenance']['zh-CN'], url='https://other.example/subs/2/'+label+'-zh-CN.srt'):
                self.assertEqual(resources()[0]['languages'], ['en'])
            with patch.dict(hub.resource_identity, year=2012):
                self.assertEqual(resources(), [])

    def test_late_display_file_keeps_original_clock_and_requires_bound_timing(self):
        with tempfile.TemporaryDirectory() as directory:
            hub, _, _, _, save = self.fixture(directory)
            row = hub.candidates[0]
            def facts(n):
                return dict(provider='OpenSubtitles via Stremio', sha256=str(n)*64,
                            imdbId='tt1416801',
                            identityLookup='https://opensubtitles-v3.strem.io/subtitles/movie/tt1416801.json',
                            url='https://subs5.strem.io/en/download/subencoding-stremio-utf8/src-api/file/'+str(n))
            row['provenance']['en'] = facts(1)
            features = ['clientClockV1', RESOURCE_TIMELINE_FEATURE, 'localAlignmentOnlyV1', 'originalSrtV1']
            legacy = hub.create(hub.source, None, 'zh-CN', features)
            token = hub.create(hub.source, None, 'zh-CN', features+['originalDisplayV1'])
            def resource(t=token):
                return hub.response(t)['resourceManifest']['resources'][0]
            en = resource()
            row['tracks']['zh-CN'] = [dict(c, text='字幕'+str(c['index'])) for c in row['tracks']['en']]
            row['provenance']['zh-CN'] = facts(2)
            hub.candidates = [row]
            self.assertEqual(resource(legacy), en)
            self.assertEqual(hub.response(legacy)['subtitleStatus']['resourceLanguages'], ['en'])
            self.assertIn('zh-CN', hub.response(token)['subtitleStatus']['resourceLanguages'])
            paired = resource()
            self.assertEqual(paired['version'], en['version'])
            self.assertEqual(paired['languages'], ['en','zh-CN'])
            self.assertEqual(paired['displaySrt']['originalSrt']['fileId'], '2')
            self.assertNotIn('https:', json.dumps(paired))
            fixed = hub.create(hub.source, None, 'en', features+['originalDisplayV1'])
            hub.set_language(fixed,'en',variant=en['variantIds'][0])
            hub.set_audio_language(fixed,'zh-CN')
            self.assertEqual(resource(fixed), en)
            hub.set_language(fixed,'zh-CN',variant=paired['variantIds'][-1])
            self.assertEqual(resource(fixed), paired)
            for key, value in [('imdbId','tt7654321'),('clientDeliveryAllowed',False),
                               ('generated',True), ('sha256','broken'),('partial',True)]:
                with patch.dict(row['provenance']['zh-CN'], {key:value}):
                    self.assertEqual(resource(),en)
            with patch.dict(row['tracks']['zh-CN'][0], {'start':0}):
                self.assertEqual(resource(),en)
            save([])
            self.assertEqual(hub.response(token)['resourceManifest']['resources'], [])

    def test_warm_unusable_original_recovers_on_first_poll_once_across_viewers(self):
        with tempfile.TemporaryDirectory() as directory:
            hub, _, _, _, _ = self.fixture(directory)
            features = ['clientClockV1', RESOURCE_TIMELINE_FEATURE, 'localAlignmentOnlyV1', 'originalSrtV1']
            tokens = [hub.create(hub.source,None,'en',features) for _ in range(2)]
            hub.candidates[0]['cacheHit'] = True
            hub.discovery_busy = False
            with patch.object(hub, 'fetch_subtitles') as fetch:
                for token in tokens * 2:
                    self.assertFalse(hub.response(token)['resourceManifest']['resources'])
                fetch.assert_called_once_with('en', recover_original=True)

    def test_unusable_cached_language_does_not_suppress_original_recovery(self):
        import threading
        with tempfile.TemporaryDirectory() as directory:
            hub, cache, _, policy, save = self.fixture(directory)
            hub.stop_event = threading.Event()
            hub.guide = lambda: (hub.source, hub.programme)
            hub.discovery_busy = False
            hub.last_discovery = 0
            features = ['clientClockV1', RESOURCE_TIMELINE_FEATURE, 'localAlignmentOnlyV1', 'originalSrtV1']
            tokens = [hub.create(hub.source, None, 'en', features) for _ in range(2)]
            def tick():
                hub.next_guide = 0
                hub.maintain_once()
            with patch.object(hub, 'fetch_subtitles') as fetch, patch('client_clock.time.monotonic', return_value=61):
                for token in tokens:
                    body = hub.response(token)
                    self.assertGreater(body['subtitleStatus']['candidateCount'], 0)
                    self.assertEqual(body['resourceManifest']['resources'], [])
                tick()
                fetch.assert_called_once_with('en', recover_original=True)
                fetch.reset_mock()
                hub.last_discovery = 60
                tick()
                fetch.assert_not_called()
                hub.last_discovery = 0
                info = hub.candidates[0]['provenance']['en']
                info.update(provider='OpenSubtitles via Stremio',sha256='f'*64,
                            identityLookup='https://opensubtitles-v3.strem.io/subtitles/movie/tt1416801.json',
                            url='https://subs5.strem.io/en/download/subencoding-stremio-utf8/src-api/file/123')
                self.assertTrue(hub.response(tokens[0])['resourceManifest']['resources'])
                tick()
                fetch.assert_not_called()
                save([])
                self.assertFalse(hub.response(tokens[0])['resourceManifest']['resources'])
                tick()
                fetch.assert_not_called()

    def test_public_original_is_a_pinned_locator_not_a_server_download(self):
        with tempfile.TemporaryDirectory() as directory:
            hub, _, _, policy, save = self.fixture(directory)
            info = hub.candidates[0]['provenance']['en']
            info.update(provider='OpenSubtitles via Stremio', sha256='f'*64,
                        identityLookup='https://opensubtitles-v3.strem.io/subtitles/movie/tt1416801.json',
                        url='https://subs5.strem.io/en/download/subencoding-stremio-utf8/src-api/file/123')
            features = ['clientClockV1', RESOURCE_TIMELINE_FEATURE, 'localAlignmentOnlyV1']
            old = hub.create(hub.source, None, 'en', features)
            token = hub.create(hub.source, None, 'en', features + ['originalSrtV1'])
            def manifest(t=token):
                return hub.response(t)['resourceManifest']['resources']
            self.assertEqual(manifest(old), [])
            item, = manifest()
            self.assertEqual(item['originalSrt']['fileId'], '123')
            self.assertNotIn('https:', json.dumps(item))
            self.assertFalse(item['deliveryAllowed'])
            with self.assertRaises(KeyError):
                hub.resource(token, item['id'], item['version'])
            for key, bad in [('url', info['url']+'?key=bad'), ('provider', 'other'),
                             ('sha256', 'bad'), ('imdbId', 'tt9999999'), ('identityLookup', ''),
                             ('generated', True), ('clientDeliveryAllowed', False)]:
                with self.subTest(key=key), patch.dict(info, {key:bad}):
                    self.assertEqual(manifest(), [])
            save([])
            self.assertEqual(manifest(), [])
            denied = hub.create(hub.source, None, 'en', features + ['originalSrtV1'])
            policy.unlink()
            self.assertEqual(manifest(denied), [])

    def test_local_only_never_falls_back_to_clock_when_policy_missing(self):
        with tempfile.TemporaryDirectory() as directory:
            hub, cache, _, _, _ = self.fixture(directory)
            self.assertFalse(cache.client_delivery_configured())
            token = hub.create(hub.source, None, 'en',
                               ['clientClockV1', RESOURCE_TIMELINE_FEATURE, 'localAlignmentOnlyV1'])
            helper = clock_fixture.ClientClockTests()
            with self.assertRaisesRegex(ValueError, 'local_alignment_required'):
                hub.ingest(token, helper.observation(hub, words=[dict(word='hello',start=0,end=1,probability=.99)]))
            with self.assertRaisesRegex(ValueError, 'local_alignment_required'):
                hub.ingest(token, helper.observation(hub, words=[]))
            self.assertEqual(hub.response(token)['windows'], [])
            self.assertEqual(hub.response(token)['resourceManifest']['resources'], [])
            self.assertIsNone(hub.sessions[token]['reference'])

    def test_missing_trusted_policy_preserves_legacy_windows_without_raw_export(self):
        with tempfile.TemporaryDirectory() as directory:
            hub, cache, _, _, _ = self.fixture(directory)
            self.assertFalse(cache.client_delivery_configured())
            token = ClientResourceTests().create(hub)
            response = hub.response(token)
            self.assertFalse(response['resourceTimelineV1'])
            self.assertEqual(response['resourceTimelineStatus'], 'not_configured')
            self.assertEqual(response['subtitleStatus']['candidateCount'], 1)
            helper = clock_fixture.ClientClockTests()
            words = [dict(word=cue['text'], start=i*3, end=i*3+1, probability=.99)
                     for i, cue in enumerate(hub.candidates[0]['tracks']['en'][:3], 1)]
            hub.ingest(token, helper.observation(hub, words=words))
            self.assertTrue(hub.response(token)['windows'])
            self.assertNotIn('resourceManifest', hub.response(token))
            with self.assertRaises(KeyError):
                hub.resource(token, 'a'*64, 'b'*64)

    def test_existing_denied_invalid_or_unknown_policy_never_downgrades(self):
        for fault in ('denied', 'expired', 'malformed', 'symlink', 'owner', 'parent', 'missing_parent'):
            with self.subTest(fault=fault), tempfile.TemporaryDirectory() as directory:
                hub, cache, row, policy, save = self.fixture(directory)
                save([] if fault == 'denied' else [dict(row, expiresUtc=1000)])
                if fault == 'malformed': policy.write_text('{invalid')
                elif fault == 'symlink':
                    actual = policy.with_name('actual'); policy.rename(actual); policy.symlink_to(actual)
                elif fault == 'owner': cache.delivery_policy_owner += 1
                elif fault == 'parent': policy.parent.chmod(0o777)
                elif fault == 'missing_parent': cache.delivery_policy_path = policy.parent/'absent'/'policy.json'
                self.assertTrue(cache.client_delivery_configured())
                token = ClientResourceTests().create(hub)
                response = hub.response(token)
                self.assertTrue(response['resourceTimelineV1'])
                self.assertEqual(response['resourceManifest']['resources'], [])
                self.assertEqual(response['windows'], [])

    def test_policy_removal_does_not_downgrade_existing_raw_session(self):
        with tempfile.TemporaryDirectory() as directory:
            hub, cache, _, policy, save = self.fixture(directory)
            save([])
            token = ClientResourceTests().create(hub)
            policy.unlink()
            self.assertFalse(cache.client_delivery_configured())
            response = hub.response(token)
            self.assertTrue(response['resourceTimelineV1'])
            self.assertEqual(response['resourceManifest']['resources'], [])
            self.assertEqual(response['windows'], [])

    def test_unconfigured_feature_does_not_grant_paid_work(self):
        with tempfile.TemporaryDirectory() as directory:
            hub, token, _, _ = AnonymousResourceTranslationTests().hub(directory)
            hub.cache.delivery_policy_path.unlink()
            token = hub.create(hub.source, None, 'ja', ['clientClockV1', RESOURCE_TIMELINE_FEATURE])
            session = hub.sessions[token]
            session.update(reference=hub.candidates[0], intercept=100.)
            self.assertFalse(session['localResources'])
            self.assertTrue(session['resourceTimelineRequested'])
            with patch('client_clock.threading.Thread', side_effect=AssertionError('paid worker forbidden')), \
                 patch.object(hub.cache, 'with_ai_translation', side_effect=AssertionError('paid job forbidden')):
                for _ in range(5):
                    self.assertIsNone(hub.ensure_translation(session))
                    self.assertIsNone(hub.response(token)['subtitleStatus']['translation'])
            self.assertFalse(getattr(hub, 'translation_jobs', {}))


class ResourceDownloadBudgetTests(unittest.TestCase):
    def test_same_immutable_file_allows_one_retry_then_rejects_replay(self):
        with tempfile.TemporaryDirectory() as directory:
            hub=ClientResourceTests().hub(directory); token=ClientResourceTests().create(hub)
            item=hub.response(token)['resourceManifest']['resources'][0]
            first=hub.resource(token,item['id'],item['version'])
            self.assertEqual(hub.resource(token,item['id'],item['version']),first)
            with self.assertRaises(BlockingIOError):hub.resource(token,item['id'],item['version'])
            self.assertEqual(hub.response(token)['subtitleStatus']['candidateCount'],1)
            another=ClientResourceTests().create(hub)
            self.assertEqual(hub.resource(another,item['id'],item['version']),first)

    def test_parallel_same_file_never_exceeds_two_downloads(self):
        import concurrent.futures
        with tempfile.TemporaryDirectory() as directory:
            hub=ClientResourceTests().hub(directory);token=ClientResourceTests().create(hub)
            item=hub.response(token)['resourceManifest']['resources'][0]
            def fetch(_):
                try:hub.resource(token,item['id'],item['version']);return True
                except BlockingIOError:return False
            with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
                self.assertEqual(sum(pool.map(fetch,range(16))),2)

    def test_global_budget_rejection_does_not_spend_the_viewers_retry(self):
        with tempfile.TemporaryDirectory() as directory:
            hub=ClientResourceTests().hub(directory);token=ClientResourceTests().create(hub)
            item=hub.response(token)['resourceManifest']['resources'][0]
            with self.assertRaises(BlockingIOError):
                hub.resource(token,item['id'],item['version'],admit=lambda size:False)
            for _ in range(2):
                self.assertTrue(hub.resource(token,item['id'],item['version'],admit=lambda size:True))

    def test_global_byte_budget_is_bounded_and_refills_without_an_ip_table(self):
        from service import BoundedHTTPServer
        from http.server import BaseHTTPRequestHandler
        server=BoundedHTTPServer(('127.0.0.1',0),BaseHTTPRequestHandler)
        try:
            start=server.resource_budget_at
            self.assertTrue(server.claim_resource_bytes(8*1024*1024,now=start))
            self.assertFalse(server.claim_resource_bytes(1,now=start))
            self.assertTrue(server.claim_resource_bytes(2*1024*1024,now=start+4))
            self.assertFalse(server.claim_resource_bytes(9*1024*1024,now=start+600))
            self.assertTrue(server.claim_resource_bytes(8*1024*1024,now=start+601))
            self.assertFalse(hasattr(server,'client_ips'))
        finally:server.server_close()

    def test_resource_slots_preserve_general_health_capacity(self):
        from service import BoundedHTTPServer
        from http.server import BaseHTTPRequestHandler
        server=BoundedHTTPServer(('127.0.0.1',0),BaseHTTPRequestHandler,max_requests=8)
        try:
            acquired=0
            while server.resource_slots.acquire(blocking=False):acquired+=1
            self.assertGreater(acquired,0)
            self.assertLess(acquired,8)
            self.assertTrue(server.request_slots.acquire(blocking=False))
            server.request_slots.release()
            for _ in range(acquired):server.resource_slots.release()
        finally:server.server_close()


    def test_real_http_held_file_writes_leave_health_and_metadata_available(self):
        import concurrent.futures
        import threading
        import urllib.request
        import urllib.error
        import service
        with tempfile.TemporaryDirectory() as directory:
            hub=ClientResourceTests().hub(directory)
            first=ClientResourceTests().create(hub);second=ClientResourceTests().create(hub)
            item=hub.response(first)['resourceManifest']['resources'][0]
            ready=threading.Event();release=threading.Event();entered=threading.Condition()
            held=[];servers=[];original=service.BoundedHTTPServer
            def factory(address,handler):
                send=handler.send
                def held_send(self,data,*args,**kwargs):
                    if '/resources/' in self.path and kwargs.get('status',200)==200:
                        with entered:held.append(True);entered.notify_all()
                        if not release.wait(5):raise AssertionError('fixture release timeout')
                    return send(self,data,*args,**kwargs)
                handler.send=held_send
                server=original(address,handler,max_requests=8)
                servers.append(server);ready.set();return server
            with patch.object(service,'BoundedHTTPServer',side_effect=factory):
                thread=threading.Thread(target=service.serve,args=(hub,'127.0.0.1',0),daemon=True)
                thread.start();self.assertTrue(ready.wait(3));server=servers[0]
                base='http://127.0.0.1:%s'%server.server_address[1]
                def fetch(token):
                    url=base+'/sessions/'+token+'/resources/'+item['id']+'/'+item['version']
                    with urllib.request.urlopen(url,timeout=4) as response:return response.read()
                try:
                    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
                        jobs=[pool.submit(fetch,token) for token in (first,second)]
                        try:
                            with entered:self.assertTrue(entered.wait_for(lambda:len(held)==2,timeout=3))
                            with urllib.request.urlopen(base+'/health',timeout=1) as response:
                                self.assertEqual(response.status,200)
                            with urllib.request.urlopen(base+'/sessions/'+first,timeout=1) as response:
                                self.assertEqual(json.load(response)['subtitleStatus']['candidateCount'],1)
                            with self.assertRaises(urllib.error.HTTPError) as error:fetch(second)
                            self.assertEqual(error.exception.code,429)
                            self.assertEqual(error.exception.headers['Retry-After'],'5')
                            self.assertEqual(error.exception.read(),b'{"error":"subtitle_download_limit"}')
                        finally:release.set()
                        for job in jobs:self.assertEqual(hashlib.sha256(job.result(3)).hexdigest(),item['version'])
                    # A concurrency rejection did not spend the normal retry.
                    self.assertEqual(hashlib.sha256(fetch(first)).hexdigest(),item['version'])
                    with self.assertRaises(urllib.error.HTTPError) as error:fetch(first)
                    self.assertEqual(error.exception.code,429)
                finally:
                    release.set();server.shutdown();server.server_close();thread.join(3)
