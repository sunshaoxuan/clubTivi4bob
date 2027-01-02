"""Subtitle-only sessions. No media collector, audio download, or ASR model.

All observations are scoped to one viewer clock. The shared film cache contains
subtitle resources only. A new asset/epoch always needs fresh acoustic evidence.
"""
from concurrent.futures import CancelledError, TimeoutError
from collections import OrderedDict
import hashlib
import json
import math
import re
from pathlib import Path
import statistics
import sys
from urllib.parse import urlsplit
import threading
import time
import uuid
from live_engine import consistent_sparse_group, align, fit_clock_rate, clock_rate_confident, short_cue_clock_evidence, short_cue_clock_cluster
from subtitle_cache import CachedCues, RETRY_TTL
from resource_limits import DISCOVERY, DiscoveryDeferred, clock_event, workspace
from subtitle_ai import CHINESE, TARGET_NAMES
from subtitle_edition import (track_fingerprint, translation_fingerprint, rebase_translation,
                              source_language, source_track, source_facts, timing_evidence)
from subtitle_catalog import discover, LANGUAGES, SOURCE_LANGUAGES, matches_movie_title
from subtitle_variants import SubtitleVariants, UNCHANGED
from service import reviewed_pilot_source
from transport_clock import clock as source_clock, project as project_clock
from semantic_dialogue import SemanticDialogue


def finite(value, low, high):
    if isinstance(value,bool) or not isinstance(value,(int,float)) or not math.isfinite(value) or not low<=value<=high:
        raise ValueError('invalid_clock_observation')
    return float(value)


TRANSLATION_SLOTS = threading.BoundedSemaphore(2)
DISCOVERY_BACKPRESSURE_SECONDS = 5
FILM_PROGRESS = .81
RESOURCE_TIMELINE_FEATURE = 'resourceTimelineV1'
RESOURCE_EXPORT_LIMIT = 2 * 1024 * 1024
_RESOURCE_EXPORTS = OrderedDict()
_RESOURCE_EXPORT_LOCK = threading.RLock()


def original_locator(programme_key, identity, candidate, catalog, *, track=None, subtitle_cat=False):
    """Return an opaque media ID and integrity metadata only, never a URL or file."""
    imdb = identity.get('imdbId')
    language = track or source_language(candidate)
    facts = candidate.get('provenance', {}).get(language, {})
    cues = candidate['tracks'].get(language)
    if (not identity.get('identityEvidence') or not isinstance(imdb, str)
            or not re.fullmatch(r'tt[0-9]{7,10}', imdb)
            or facts.get('generated') or facts.get('partial')
            or facts.get('clientDeliveryAllowed', True) is not True
            or not isinstance(facts.get('url'), str) or language not in SOURCE_LANGUAGES
            or not cues or not 3 <= len(cues) <= 20000):
        return None
    if subtitle_cat and facts.get('provider') == 'Subtitle Cat':
        # Only known provider paths bound to this guide film. Never send a
        # server-selected host, arbitrary URL, query or redirect to the client.
        match = re.fullmatch(r'https://www[.]subtitlecat[.]com/subs/([1-9][0-9]{0,7})/([A-Za-z0-9][A-Za-z0-9._()\[\]-]{0,199})-'
                             + re.escape(language) + r'[.]srt', facts['url'])
        if (not match or facts.get('imdbId') not in (None, imdb)
                or facts.get('language') != language or facts.get('label') != match[2]
                or not isinstance(identity.get('title'), str)
                or not matches_movie_title(match[2], identity['title'], identity.get('subtitleYear') or identity.get('year'))):
            return None
        file_id = f'cat:{match[1]}/{match[2]}-{language}.srt'
    else:
        if (facts.get('imdbId') != imdb or facts.get('provider') != 'OpenSubtitles via Stremio'
                or facts.get('identityLookup') != f'https://opensubtitles-v3.strem.io/subtitles/movie/{imdb}.json'):
            return None
        match = re.fullmatch(r'https://subs5[.]strem[.]io/en/download/subencoding-stremio-utf8/src-api/file/([1-9][0-9]{0,14})', facts['url'])
        if not match:
            return None
        file_id = match[1]
    digest = facts.get('sha256')
    if not isinstance(digest, str) or not re.fullmatch('[a-f0-9]{64}', digest):
        return None
    if isinstance(cues, CachedCues) and cues.digest != digest:
        return None
    reference = track_fingerprint(cues)
    choice = catalog.track(candidate, language)
    variant = choice['id'] if choice else None
    resource = hashlib.sha256(json.dumps([programme_key, imdb, language, reference]).encode()).hexdigest()
    return dict(id=resource, version=digest, referenceVersion=reference,
                sourceLanguage=language, languages=[language], variantIds=[variant] if variant else [],
                identityVerified=True, deliveryAllowed=False,
                originalSrt=dict(fileId=file_id, imdbId=imdb, cueCount=len(cues)))


def export_resource(programme_key, identity, candidate, languages, catalog, permitted,
                    *, related=(), acoustic_language=None, pinned=None):
    """Export an explicitly delivery-approved file, never a playback clock.

    The permission belongs to the admitted resource, not its public URL or a
    successful acoustic match. No provider, origin URL or account data is sent.
    """
    spoken = source_language(candidate)
    original = source_track(candidate)
    facts = candidate.get('provenance', {}).get(spoken, {})
    imdb = identity.get('imdbId') if isinstance(identity, dict) else None
    if (not original or not re.fullmatch(r'tt[0-9]{7,10}', imdb or '')
            or not identity.get('identityEvidence')
            or not permitted(identity, candidate, spoken)
            or facts.get('generated') or facts.get('imdbId') not in (None, imdb)):
        return None
    reference = track_fingerprint(original)
    selected = [(spoken, original, candidate)]
    pool = related or (candidate,)
    def choose(language, acoustic=False):
        options = []
        for owner in pool:
            base = source_track(owner)
            source = owner.get('provenance', {}).get(spoken, {})
            cues = owner.get('tracks', {}).get(language)
            policy = owner.get('provenance', {}).get(language, {})
            if (source_language(owner) != spoken or not base or source.get('generated')
                    or source.get('imdbId') not in (None, imdb)
                    or track_fingerprint(base) != reference or not cues
                    or policy.get('imdbId') not in (None, imdb)
                    or acoustic and policy.get('generated')
                    or not permitted(identity, owner, language)
                    or language != spoken and not timing_evidence(base, cues, source, policy)):
                continue
            choice = catalog.track(owner, language)
            options.append((bool(pinned and choice and choice['id'] == pinned),
                            not bool(policy.get('generated')), cues, owner))
        if not options:
            return
        _, _, cues, owner = max(options, key=lambda row: row[:2])
        generated = bool(owner.get('provenance', {}).get(language, {}).get('generated'))
        if any(tag == language and bool(row.get('provenance', {}).get(tag, {}).get('generated')) == generated
               for tag, _, row in selected):
            return
        if len(selected) < 3:
            selected.append((language, cues, owner))
    if acoustic_language:
        choose(acoustic_language, acoustic=True)
    for language in languages:
        choose(language)
    metadata = []
    for language, cues, owner in selected:
        choice = catalog.track(owner, language)
        metadata.append((language, track_fingerprint(cues), choice['id'] if choice else None,
                         bool(owner.get('provenance', {}).get(language, {}).get('generated'))))
    resource_id = hashlib.sha256(json.dumps([programme_key, imdb, spoken, reference]).encode()).hexdigest()
    cache_key = (resource_id, tuple(metadata))
    with _RESOURCE_EXPORT_LOCK:
        existing = _RESOURCE_EXPORTS.get(cache_key)
        if existing is not None:
            _RESOURCE_EXPORTS.move_to_end(cache_key)
            return existing
    tracks = []
    for (language, cues, owner), (_, fingerprint, variant, generated) in zip(selected, metadata):
        if not 3 <= len(cues) <= 20000:
            return None
        rows = []
        previous = -1
        for cue in cues:
            start, end, text = cue['start'], cue['end'], cue['text']
            if (not isinstance(text, str) or not 0 < len(text) <= 8192
                    or any(ord(c) < 32 and c not in '\n\t' for c in text)
                    or isinstance(start, bool) or isinstance(end, bool)
                    or not isinstance(start, (int, float)) or not isinstance(end, (int, float))
                    or not math.isfinite(start) or not math.isfinite(end)
                    or not 0 <= start < end <= 43200 or start < previous):
                return None
            previous = start
            rows.append(dict(index=cue['index'], start=start, end=end, text=text))
        tracks.append(dict(language=language, variantId=variant,
            version=fingerprint, alignmentReference=owner is candidate and language == spoken and len(tracks) == 0,
            generated=generated, cues=rows))
    body = json.dumps(dict(schemaVersion=1, programmeKey=programme_key, imdbId=imdb,
        id=resource_id, sourceLanguage=spoken, referenceVersion=reference, tracks=tracks),
        ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode()
    if len(body) > RESOURCE_EXPORT_LIMIT:
        return None
    descriptor = dict(id=resource_id, version=hashlib.sha256(body).hexdigest(),
        sourceLanguage=spoken, referenceVersion=reference, bytes=len(body),
        variantIds=[track['variantId'] for track in tracks if track['variantId']],
        languages=list(dict.fromkeys(tag for tag, _, _ in selected)), identityVerified=True, deliveryAllowed=True)
    result = (descriptor, body)
    with _RESOURCE_EXPORT_LOCK:
        _RESOURCE_EXPORTS[cache_key] = result
        while len(_RESOURCE_EXPORTS) > 8 or sum(len(value[1]) for value in _RESOURCE_EXPORTS.values()) > 8 * 1024 * 1024:
            _RESOURCE_EXPORTS.popitem(last=False)
    return result


def accumulate_fragments(session, candidate, cues, fragments, end, rate):
    """Keep only bounded numeric evidence, never transcript or raw audio."""
    key = (candidate['page'], track_fingerprint(cues))
    histories = session.setdefault('fragmentClocks', {})
    if key not in histories and len(histories) >= 16:
        histories.pop(next(iter(histories)))
    cutoff = max(end, session['lastWindow']['end']) - 120
    history = {k: a for k, a in histories.get(key, {}).items() if a['asrStart'] >= cutoff}
    fresh = set()
    for anchor in fragments:
        cue = anchor['cue']
        if anchor['asrStart'] < cutoff or cue in history:
            continue
        history[cue] = anchor
        fresh.add(cue)
    history = dict(sorted(history.items(),
                          key=lambda pair: pair[1]['asrStart'])[-128:])
    histories[key] = history
    if not fresh or len(history) < 3:
        return []
    cluster = consistent_sparse_group([
        dict(a, offset=a['subtitleStart'] - rate * a['asrStart']) for a in history.values()])
    if not any(a['cue'] in fresh for a in cluster):
        return []
    # One-word votes require strong collective confidence and tighter timing.
    singles = [a for a in cluster if a['words'] == 1]
    if singles:
        center = statistics.median(a['offset'] for a in cluster)
        if (statistics.median(a['confidence'] for a in singles) < .8
                or any(abs(a['offset'] - center) > .35 for a in cluster)):
            return []
    return cluster


def accumulate_prefixes(session, candidate, cues, fragments, end, rates, *, require_fresh=True):
    """Retain all bounded numeric placements, never one guessed placement."""
    veto=(candidate,[dict(prefixConsensus=True,ambiguousEvidence=True,freshEvidence=False)],rates[0]) if not require_fresh else None
    key=(candidate['page'],track_fingerprint(cues))
    histories=session.setdefault('prefixClocks',{})
    # A replacement edition cannot inherit the previous edition's observations.
    for old in list(histories):
        if old[0]==candidate['page'] and old!=key:histories.pop(old)
    latest=max(end,session['lastWindow']['end'])
    cutoff=latest-120
    for old,stored in list(histories.items()):
        expired=(stored['overflowUntil']<=latest if 'overflowUntil' in stored else
                 not any(a['asrStart']>=cutoff for a in stored.values()))
        if expired:histories.pop(old)
    if key not in histories and len(histories)>=16:return veto
    stored=histories.get(key,{})
    if 'overflowUntil' in stored:return veto
    if any(a.get('blocked') for a in fragments):
        histories[key]={'overflowUntil':latest+120}
        session.pop('sparseClockProposal',None)
        return veto
    history={k:a for k,a in stored.items() if a['asrStart']>=cutoff}
    rejected=[a for a in fragments if a.get('rejected')]
    invalid=[k for k,a in history.items() if any(
        a['cue']==r['cue'] and abs(a['asrStart']-r['asrStart'])<=.55 for r in rejected)]
    for k in invalid:history.pop(k)
    for r in rejected:
        if r['asrStart']>=cutoff:history[(r['cue'],round(r['asrStart'],3))]=r
    if invalid:
        session.pop('sparseClockProposal',None)
    fresh=set()
    for a in fragments:
        if a.get('rejected'):continue
        placement=(a['cue'],round(a['asrStart'],3))
        contradicted=any(r.get('rejected') and r['cue']==a['cue'] and
                         abs(r['asrStart']-a['asrStart'])<=.55 for r in history.values())
        if a['asrStart']>=cutoff and placement not in history and not contradicted:
            history[placement]=a;fresh.add(placement)
    if len(history)>256:
        histories[key]={'overflowUntil':latest+120}
        session.pop('sparseClockProposal',None)
        return veto  # No truncation that could conceal a competing clock.
    histories[key]=history
    if require_fresh and not fresh:return None
    proposals=[];ambiguous=False
    for rate in rates:
        competitors=[]
        group=consistent_sparse_group([dict(a,offset=a['subtitleStart']-rate*a['asrStart']) for a in history.values() if not a.get('rejected')],ambiguity=competitors)
        ambiguous=ambiguous or any(len({a['prefixGroup'] for a in g})>=3 for g in competitors)
        if len({a['prefixGroup'] for a in group})<3:continue
        if require_fresh and not any((a['cue'],round(a['asrStart'],3)) in fresh for a in group):continue
        center=statistics.median(a['offset'] for a in group)
        error=statistics.median(abs(a['offset']-center) for a in group)
        proposals.append((len(group),-error,group,rate))
    if ambiguous and not require_fresh:
        return candidate,[dict(prefixConsensus=True,ambiguousEvidence=True,freshEvidence=False)],rates[0]
    if not proposals:return None
    count,_,group,rate=max(proposals,key=lambda p:(p[0],p[1]))
    center=statistics.median(a['offset'] for a in group)
    # Compare clocks at both ends of observed speech. Similar rates describing
    # the same scene may agree; different scenes must never win by tie order.
    edges=[min(a['asrStart'] for a in group),max(a['asrStart'] for a in group)]
    for other_count,_,other,other_rate in proposals:
        other_center=statistics.median(a['offset'] for a in other)
        overlap=[max(edges[0],min(a['asrStart'] for a in other)),
                 min(edges[1],max(a['asrStart'] for a in other))]
        if overlap[0]<=overlap[1] and other_count>=count-1 and any(abs(
                (rate-other_rate)*at+center-other_center)>=.9 for at in overlap):
            session.pop('sparseClockProposal',None)
            if not require_fresh:
                return candidate,[dict(prefixConsensus=True,ambiguousEvidence=True,freshEvidence=False)],rates[0]
            return None
    return candidate,[dict(a,freshEvidence=(a['cue'],round(a['asrStart'],3)) in fresh) for a in group],rate


class TextHub:
    client_only=True
    prewarm=False
    engine=None
    def __init__(self,root,cache,guide,*,traffic=None,source_validator=None,auto_maintain=True,
                 discovery_identity=None):
        self.root=Path(root);self.root.mkdir(parents=True,exist_ok=True)
        self.traffic=traffic if traffic is not None else dict(receivedJsonBytes=0,sentJsonBytes=0,outboundRequests=0,outboundMediaRequests=0,outboundHosts={})
        def audit(event,args):
            if event=='urllib.Request':
                uri=urlsplit(args[0]);host=uri.hostname or ''
                self.traffic['outboundRequests']+=1
                self.traffic['outboundHosts'][host]=self.traffic['outboundHosts'].get(host,0)+1
                if uri.path.endswith(('.m3u8','.ts','.mp4','.m4s')):self.traffic['outboundMediaRequests']+=1
        if traffic is None:sys.addaudithook(audit)
        self.cache,self.guide=cache,guide
        self.discovery_identity=discovery_identity
        self.source_validator=source_validator;self.stop_event=threading.Event()
        self.requested_languages=set()
        self.manual_searches=set()
        self.original_retries=set()
        self.searching_language=None
        self.lock=threading.RLock();self.sessions={};self.candidates=None;self.discovery_error=False
        self.source,self.programme=self.guide();self.last_guide_success=time.time();self.gap=False
        self.discovery_thread=None
        self.discovery_generation=0;self.last_discovery=0;self.discovery_busy=False
        self.fetch_subtitles()
        self.next_guide=time.monotonic()+25
        if auto_maintain:threading.Thread(target=self.maintain,daemon=True).start()
    def event(self,kind,**facts):
        clock_event(self.root, kind, facts)
    def retry_search(self, token, data):
        with self.lock:
            session = self.sessions[token]
            language = data.get('language')
            if (language not in LANGUAGES or session['source'] != data.get('source')
                    or data.get('programmeKey') != self.programme['key']
                    or not self.valid_context(session['source'], data.get('programme'))
                    or not self.programme.get('searchable', True)):
                raise ValueError('current_programme_required')
            session.pop('semanticState',None)
            self.fetch_subtitles(language, refresh=True)

    def fetch_subtitles(self,language='en',*,refresh=False,recover_original=False):
        with self.lock:
            if getattr(self,'stop_event',None) and self.stop_event.is_set():return
            if refresh:
                self.manual_searches.add(language)
            if recover_original:
                self.original_retries.add(language)
            self.requested_languages.add(language)
            if self.discovery_busy or time.monotonic() < getattr(self, 'deferred_until', 0):
                return
            self.discovery_busy=True
        def work():
            while True:
                with self.lock:
                    if (getattr(self,'stop_event',None) and self.stop_event.is_set()) or not self.requested_languages:
                        self.searching_language=None
                        self.discovery_busy=False;self.last_discovery=time.monotonic();return
                    manual = getattr(self, 'manual_searches', set())
                    language = next(iter(manual), None) or next(iter(self.requested_languages))
                    self.requested_languages.remove(language)
                    refresh = language in manual
                    manual.discard(language)
                    retries = getattr(self, 'original_retries', set())
                    recovering = language in retries and not refresh
                    retries.discard(language)
                    self.searching_language = language
                    generation = self.discovery_generation
                    programme = dict(self.programme)
                try:
                    options = dict(requested_language=language)
                    if refresh:
                        options['refresh'] = True
                    elif recovering:
                        options['recover_original'] = True
                    identity = getattr(self, 'discovery_identity', None)
                    lookup = identity(programme) if identity is not None else programme
                    resolver=getattr(self.cache,'resolve_programme',None)
                    if lookup and resolver is not None:lookup=resolver(lookup)
                    candidates = []
                    if lookup and lookup.get('searchable', True):
                        isolated = getattr(self.cache, 'discover_for_service', None)
                        if isolated:
                            candidates = isolated(lookup, **options)
                        else:
                            with workspace(self.root / 'discovery-workspaces') as download_root:
                                candidates = self.cache.get_or_discover(lookup, download_root, discover, **options)
                    with self.lock:
                        if generation==self.discovery_generation:
                            candidates=self.preserve_generated(self.candidates,candidates)
                            self.candidates=candidates
                            self.resource_identity=dict(lookup) if lookup else None
                            self.resource_identity_programme=programme['key']
                            self.variants=SubtitleVariants(candidates)
                            self.discovery_error=False
                    self.event('subtitle_resources_ready',programmeKey=programme['key'],language=language,candidates=len(candidates),manual=refresh)
                except DiscoveryDeferred as error:
                    with self.lock:
                        self.requested_languages.add(language)
                        if refresh:
                            self.manual_searches.add(language)
                        if recovering:
                            self.original_retries.add(language)
                        self.searching_language = None
                        self.discovery_busy = False
                        self.last_discovery = time.monotonic()
                        self.deferred_until = self.last_discovery + DISCOVERY_BACKPRESSURE_SECONDS
                    self.event('subtitle_discovery_deferred', language=language, reason=str(error))
                    return
                except Exception as e:
                    with self.lock:
                        if generation==self.discovery_generation:self.discovery_error=not bool(self.candidates)
                    self.event('subtitle_discovery_error',language=language,errorType=type(e).__name__)
        try:
            self.discovery_thread = DISCOVERY.submit(work)
        except DiscoveryDeferred as error:
            with self.lock:
                self.discovery_busy = False
                self.last_discovery = time.monotonic()
                self.deferred_until = self.last_discovery + DISCOVERY_BACKPRESSURE_SECONDS
            self.event('subtitle_discovery_deferred', language=language, reason=str(error))
    def ensure_translation(self, session):
        """Keep paid work behind the existing server-verified playback path."""
        # Resource viewing/derived-output rights do not authorize spending. This
        # anonymous protocol has no trusted caller quota or server playback proof.
        # Existing, separately permitted translated files still export normally.
        if session.get('resourceTimelineRequested', session.get('localResources')):
            return None
        cache=getattr(self,'cache',None);ai=getattr(cache,'ai',None)
        language=session.get('language');reference=session.get('reference')
        identity=getattr(self,'resource_identity',None)
        if (not ai or not ai.enabled or language not in TARGET_NAMES or not reference or
                reference['tracks'].get(language) and not reference.get('provenance',{}).get(language,{}).get('partial')
                or session.get('variantId') and not self.ai_track(reference,language) or session.get('ad')
                or not source_track(reference) or source_language(reference)==language or not identity or
                getattr(self,'resource_identity_programme',None)!=self.programme['key']
                or not hasattr(cache,'with_ai_translation')):
            return None
        candidates=list(self.candidates or [])
        if not any(c['page']==reference['page'] and source_track(c)==source_track(reference) for c in candidates):
            candidates.append(reference)
        source,aliases=cache.translation_source(reference,candidates,language)
        english=source_track(source);fingerprint=translation_fingerprint(english)
        key=(self.programme['key'],language,fingerprint)
        jobs=getattr(self,'translation_jobs',None)
        if jobs is None:self.translation_jobs=jobs={}
        job=jobs.get(key)
        if job and (job['running'] or time.monotonic()-job['finished']<30):
            return dict(language=language,**ai.translation_status(english,language))
        if sum(row['running'] for row in jobs.values())>=2:return dict(language=language,phase='queued')
        for old in list(jobs):
            if not jobs[old]['running'] and old[0]!=self.programme['key']:jobs.pop(old)
        if not TRANSLATION_SLOTS.acquire(blocking=False):return dict(language=language,phase='queued')
        generation=self.discovery_generation
        programme=dict(identity)
        jobs[key]=dict(running=True,finished=0)
        def needs_translation(viewer):
            if (viewer.get('resourceTimelineRequested', viewer.get('localResources'))
                    or viewer.get('language')!=language or viewer.get('programmeKey')!=key[0]
                    or viewer.get('lastAccess',0)<=time.time()-120):return False
            current=viewer.get('reference') or viewer.get('lastMatchedReference')
            if not current or translation_fingerprint(source_track(current) or [])!=fingerprint:return False
            return not any(source_track(row)==source_track(current)
                and row['tracks'].get(language) and not self.ai_track(row,language)
                for row in [current,*(self.candidates or [])])
        def cancelled():
            return (getattr(self,'stop_event',threading.Event()).is_set() or
                    self.discovery_generation!=generation or self.programme['key']!=key[0] or
                    not any(needs_translation(s) for s in self.sessions.copy().values()))
        last_priority=[session.get('rate',1)*(session.get('lastWindow') or {}).get('end',0)+(session.get('intercept') or 0)]
        def priority():
            latest=next((viewer for viewer in self.sessions.copy().values()
                         if not viewer.get('resourceTimelineRequested', viewer.get('localResources'))
                         and viewer.get('language')==language and not viewer.get('ad')
                         and viewer.get('reference') and translation_fingerprint(source_track(viewer['reference']) or [])==fingerprint
                         and viewer.get('intercept') is not None),None)
            if latest is not None:
                at=latest.get('rate',1)*(latest.get('lastWindow') or {}).get('end',0)+latest['intercept']
                current=source_track(latest['reference'])
                index=next((i for i in range(len(current)-1,-1,-1) if current[i]['start']<=at),0)
                last_priority[0]=at if current==english else english[index]['start']
            return last_priority[0]
        def publish(result):
            generated=next((c for c in result if c['page']==reference['page']
                and self.ai_track(c,language)),None)
            with self.lock:
                if cancelled() or not generated:return
                merged=[]
                for candidate in self.candidates or []:
                    if (translation_fingerprint(source_track(candidate) or [])==fingerprint
                            and (not candidate['tracks'].get(language) or self.ai_track(candidate,language))):
                        if len(candidate['tracks'].get(language,[]))>len(generated['tracks'][language]):
                            merged.append(candidate);continue
                        facts={**generated['provenance'][language],
                            'referenceFingerprint':track_fingerprint(source_track(candidate))}
                        candidate={**candidate,'tracks':{**candidate['tracks'],language:rebase_translation(
                            source_track(generated),generated['tracks'][language],source_track(candidate))},
                            'provenance':{**candidate.get('provenance',{}),language:facts}}
                    merged.append(candidate)
                if not any(c['page']==reference['page'] and source_track(c)==source_track(reference) for c in merged):
                    merged.append(generated)
                self.candidates=merged;self.variants=SubtitleVariants(merged)
                self.event('subtitle_translation_progress' if generated['provenance'][language].get('partial')
                           else 'subtitle_translation_ready',programmeKey=key[0],language=language,
                           cues=len(generated['tracks'][language]))
        def work():
            self.event('subtitle_translation_started',programmeKey=key[0],language=language)
            try:
                result=cache.with_ai_translation(programme,candidates,language,
                    reference_page=reference['page'],cancelled=cancelled,
                    priority_time=priority,on_progress=publish)
                publish(result)
            except Exception as error:
                self.event('subtitle_translation_retry',programmeKey=key[0],language=language,errorType=type(error).__name__)
            finally:
                with self.lock:jobs[key].update(running=False,finished=time.monotonic())
                TRANSLATION_SLOTS.release()
        threading.Thread(target=work,name='subtitle-translation',daemon=True).start()
        return dict(language=language,phase='queued')

    def clock_cues(self, candidate, speech):
        """Dialogue that can prove this edition's clock against the spoken language."""
        cues=candidate['tracks'].get(speech)
        if cues is not None and not self.ai_track(candidate,speech):return cues
        if speech!='en' or source_language(candidate)=='en':return None
        return getattr(self,'clock_drafts',{}).get(track_fingerprint(source_track(candidate)))

    @staticmethod
    def recent_speech(session, words, start, end):
        """Join this epoch's last two minutes, without repeating overlapping windows.

        Recovered dialogue arrives after the viewer started speaking to us, so
        earlier speech must still be comparable when it does.
        """
        history=session.setdefault('speechHistory',[])
        history[:]=[w for w in history if w['end']>=end-120 and w['start']!=start]+[dict(start=start,end=end,words=words)]
        history.sort(key=lambda w:w['start'])
        begin=history[0]['start'];joined=[];latest=-1
        for window in history:
            previous=latest
            for word in window['words']:
                onset=window['start']+word['start']
                if onset<=previous+.05:continue
                latest=max(latest,onset)
                joined.append({**word,'start':onset-begin,'end':window['start']+word['end']-begin})
        return joined,begin

    def ensure_clock_draft(self):
        """Give English speech something to match when only foreign files exist.

        The recovered English is never offered as a subtitle. It only proposes
        matches, which must pass the same acoustic proof as a real file.
        """
        ai=getattr(getattr(self,'cache',None),'ai',None);identity=getattr(self,'resource_identity',None)
        sources=[c for c in self.candidates or [] if source_language(c)!='en' and source_track(c)]
        if (not sources or len(sources)!=len(self.candidates) or not ai or not ai.enabled or not identity or
                not hasattr(ai,'clock_draft') or
                getattr(self,'resource_identity_programme',None)!=self.programme['key']):return
        job=getattr(self,'clock_draft_job',None)
        prints=frozenset(track_fingerprint(source_track(c)) for c in sources)
        if job and (job['running'] or job['key']==self.programme['key'] and job['sources']==prints and
                    (job['complete'] or time.monotonic()-job['finished']<30)):return
        if not TRANSLATION_SLOTS.acquire(blocking=False):return
        if not job or job['key']!=self.programme['key']:self.clock_drafts={}
        generation=self.discovery_generation;title=identity['title']
        job=self.clock_draft_job=dict(key=self.programme['key'],sources=prints,running=True,complete=False,finished=0)
        def viewers():
            return [s for s in self.sessions.copy().values() if s.get('programmeKey')==job['key']
                    and s.get('lastAccess',0)>time.time()-120]
        def cancelled():
            return (getattr(self,'stop_event',threading.Event()).is_set() or
                    self.discovery_generation!=generation or self.programme['key']!=job['key'] or not viewers()
                    or not any(source_language(c)!='en' for c in self.candidates or []))
        def matched():
            return next((s for s in viewers() if s.get('lastMatchedReference')),None)
        def distance(start,end):
            session=matched()
            if session and session.get('intercept') is not None:
                at=session.get('rate',1)*(session.get('lastWindow') or {}).get('end',0)+session['intercept']
                return (end<at-35,start)
            # Adverts delay a film to about 75-87% of its scheduled time, so
            # search outwards from the middle of that range.
            at=max(0,time.time()-self.programme.get('startUtc',time.time()))*FILM_PROGRESS
            return (False,max(start-at,at-end,0))
        def work():
            complete=True
            def draft(candidate,limit):
                cues=source_track(candidate);fingerprint=track_fingerprint(cues);fresh=[0]
                def other_matched():
                    known=matched()
                    return known and track_fingerprint(source_track(known['lastMatchedReference']) or [])!=fingerprint
                def publish(rows):
                    self.clock_drafts[fingerprint]=rows;fresh[0]+=1
                def enough():
                    return cancelled() or other_matched() or limit and fresh[0]>limit and not matched()
                if other_matched():return
                self.event('subtitle_clock_draft_started',programmeKey=job['key'],language=source_language(candidate))
                ai.clock_draft(title,cues,source_language(candidate),cancelled=enough,
                               distance=distance,on_progress=publish,
                               parallel=lambda:1 if matched() else 3)
            try:
                # Sample the likely current scene of each file first. A file of
                # another cut must not delay a usable one by a whole film.
                for limit in ((8,None) if len(sources)>1 else (None,)):
                    for candidate in sources:
                        if cancelled():break
                        draft(candidate,limit)
                complete=not cancelled()
                self.event('subtitle_clock_draft_finished',programmeKey=job['key'],complete=complete)
            except Exception as error:
                complete=False
                self.event('subtitle_clock_draft_retry',programmeKey=job['key'],errorType=type(error).__name__)
            finally:
                with self.lock:job.update(running=False,complete=complete,finished=time.monotonic())
                TRANSLATION_SLOTS.release()
        threading.Thread(target=work,name='subtitle-clock-draft',daemon=True).start()

    def drafting_clock(self, session):
        """Foreign-only films are still being prepared, not known to be unavailable."""
        job=getattr(self,'clock_draft_job',None)
        return bool(job and job['running'] and job['key']==self.programme['key']
                    and session.get('audioLanguage','en')=='en' and not session.get('reference'))

    @classmethod
    def preserve_generated(cls, previous, candidates):
        """Provider refreshes must not erase a completed translation every minute."""
        merged=[]
        for candidate in candidates:
            additions={};facts={}
            for old in previous or []:
                if (old['page']!=candidate['page'] or
                        source_track(old)!=source_track(candidate)):continue
                for language,cues in old['tracks'].items():
                    if cls.ai_track(old,language) and not candidate['tracks'].get(language):
                        additions[language]=cues;facts[language]=old['provenance'][language]
            merged.append({**candidate,'tracks':{**candidate['tracks'],**additions},
                'provenance':{**candidate.get('provenance',{}),**facts}} if additions else candidate)
        return merged

    def close(self):
        self.stop_event.set()
        thread=getattr(self,'discovery_thread',None)
        if thread and not thread.cancel():
            try:
                thread.result(timeout=45)
            except (CancelledError, TimeoutError):
                pass

    def valid_context(self,source,programme):
        return (self.source_validator(source) if getattr(self,'source_validator',None) else source==self.source or reviewed_pilot_source(source) and reviewed_pilot_source(self.source)) and not self.gap and time.time()<self.programme['stopUtc'] and time.time()-self.last_guide_success<=120 and (programme is None or isinstance(programme,dict) and programme.get('key')==self.programme['key'])
    def create(self,source,context,language,features=()):
        with self.lock:
            if 'clientClockV1' not in features or not self.valid_context(source,context) or language not in LANGUAGES:raise ValueError('client_clock_required')
            if len(self.sessions)>=32:raise RuntimeError('pilot_capacity')
            token=uuid.uuid4().hex
            requested=RESOURCE_TIMELINE_FEATURE in features
            configured=getattr(getattr(self,'cache',None),'client_delivery_configured',None)
            # Negotiate once. Explicit denial, revocation or a later missing
            # policy never downgrades an already-created raw-resource session.
            # New clients cannot negotiate remote alignment, even without a delivery policy.
            # resource_exports independently enforces identity, expiry and per-track rights.
            strict = 'localAlignmentOnlyV1' in features
            if strict and not requested:
                raise ValueError('resource_timeline_required')
            resources=requested and (strict or not callable(configured) or configured() is not False)
            self.sessions[token]=dict(source=source,lastAccess=time.time(),language=language,epoch=None,asset=None,reference=None,rate=1.,intercept=None,points={},windows=[],lastObservation=-1,programmeKey=self.programme['key'],ad=False,lastWindow=None,unmatchedWindows=0,exhausted=False,pendingAnchors={},localResources=resources,resourceTimelineRequested=requested,localAlignmentOnly=strict,
                                      subtitleCat='subtitleCatSrtV1' in features,
                                      originalDisplay='originalDisplayV1' in features,
                                      originalSrt=strict and 'originalSrtV1' in features
                                      and callable(configured) and configured() is False)
            if hasattr(self,'requested_languages'):self.fetch_subtitles(language)
            return token
    def _current_resource_identity(self, session, identity):
        # A public route and a resolved movie title do not prove what is airing.
        # Only the server guide's current record can authorize a full file.
        # Player EPG hints still seed discovery through their legacy path.
        authoritative = (isinstance(identity, dict)
            and self.programme.get('contextKind') is None
            and identity.get('contextKind') is None
            and not self.programme['key'].startswith('player-epg:')
            and identity.get('key') == self.programme['key']
            and all(isinstance(self.programme.get(field), str)
                    and 0 < len(self.programme[field]) <= 256
                    and identity.get(field) == self.programme[field]
                    for field in ('catalogChannelId', 'programmeSourceId'))
            and all(type(self.programme.get(field)) in (int, float)
                    and math.isfinite(self.programme[field])
                    and identity.get(field) == self.programme[field]
                    for field in ('startUtc', 'stopUtc'))
            and self.programme['startUtc'] <= time.time() < self.programme['stopUtc'])
        return (session.get('localResources') and session['programmeKey'] == self.programme['key']
                and authoritative and self.valid_context(session['source'], None)
                and getattr(self, 'resource_identity_programme', None) == self.programme['key'])

    def _may_retry_original(self, session):
        identity = getattr(self, 'resource_identity', None)
        return (session.get('originalSrt') and not session.get('variantId')
                and identity and identity.get('identityEvidence')
                and re.fullmatch(r'tt[0-9]{7,10}', identity.get('imdbId') or '')
                and self._current_resource_identity(session, identity)
                and self.cache.client_delivery_configured() is False)

    def _original_file(self, session, identity, candidate, catalog, languages, pinned):
        cat = session.get('subtitleCat', False)
        locator = original_locator(self.programme['key'], identity, candidate, catalog, subtitle_cat=cat)
        if locator and session.get('originalDisplay') and locator['sourceLanguage'] == 'en':
            # Keep English as the sole acoustic clock. A second verified
            # provider file is optional and is never served by this hub.
            for tag in languages:
                if not tag or tag == 'en':
                    continue
                display = original_locator(self.programme['key'], identity, candidate, catalog, track=tag, subtitle_cat=cat)
                if (not display or not display['variantIds']
                        or (pinned and display['variantIds'] != [pinned])
                        or display['version'] == locator['version']
                        or display['originalSrt']['fileId'] == locator['originalSrt']['fileId']
                        or not timing_evidence(source_track(candidate), candidate['tracks'][tag],
                                               source_facts(candidate), candidate['provenance'][tag])):
                    continue
                locator['displaySrt'] = display
                locator['languages'].append(tag)
                locator['variantIds'].extend(display['variantIds'])
                break
        if locator and (not pinned or pinned in locator['variantIds']):
            return locator

    def _original_choices(self, session, catalog):
        # Resolve each edition independently before deduplication and the
        # three-choice cap. A pin can expose files outside the automatic set.
        allowed = {}
        identity = getattr(self, 'resource_identity', None)
        if not self._current_resource_identity(session, identity):
            return allowed
        for candidate in self.candidates or ():
            for tag in candidate['tracks']:
                choice = catalog.track(candidate, tag)
                if choice and self._original_file(session, identity, candidate, catalog,
                                                  (tag,), choice['id']):
                    allowed[id(choice)] = choice['id']
        return allowed

    def resource_exports(self, session):
        identity = getattr(self, 'resource_identity', None)
        previous = session.pop('resourceReference', None)
        if not self._current_resource_identity(session, identity):
            return []
        result = []
        permitted = getattr(getattr(self, 'cache', None), 'client_delivery_allowed', None)
        if not callable(permitted):
            return []
        catalog = self.variant_catalog()
        direct = (session.get('originalSrt') and self.cache.client_delivery_configured() is False)
        for candidate in self.candidates or []:
            pinned = session.get('variantId')
            if pinned and not catalog.supports(candidate, pinned):
                continue
            alternate = {'zh-CN': 'zh-TW', 'zh-TW': 'zh-CN'}.get(session['language'])
            languages = tuple(language for language in LANGUAGES if
                (catalog.track(candidate, language) or {}).get('id') == pinned) if pinned else (
                    (session['language'],) + ((alternate,) if alternate else ()) + ('en',))
            hint = session.get('resourceAudioLanguage')
            languages = ((hint,) if hint else ()) + languages
            item = export_resource(self.programme['key'], identity, candidate,
                                   languages, catalog, permitted,
                                   related=self.candidates, acoustic_language=hint, pinned=pinned)
            if not item and direct:
                locator = self._original_file(session, identity, candidate, catalog,
                                              languages if pinned else (session['language'], alternate), pinned)
                if locator:
                    item = locator, None
            if not item:
                continue
            existing = next((i for i, row in enumerate(result) if row[0]['id'] == item[0]['id']), None)
            def rank(descriptor):
                return (bool(pinned and pinned in descriptor['variantIds']),
                        session['language'] in descriptor['languages'], len(descriptor['languages']))
            if existing is not None:
                # Identical source cues are one edition. Keep its richer,
                # separately permitted display tracks instead of first-wins.
                if rank(item[0]) > rank(result[existing][0]):
                    result[existing] = (*item, candidate)
            elif len(result) < 3:
                result.append((*item, candidate))
            elif direct and session.get('subtitleCat') and session['language'] in item[0]['languages']:
                for index in reversed(range(len(result))):
                    if session['language'] not in result[index][0]['languages']:
                        result[index] = (*item, candidate)
                        break
        if direct and session.get('subtitleCat'):
            result.sort(key=lambda row: session['language'] not in row[0]['languages'])
        authorized = [row[2] for row in result]
        if authorized:
            session['resourceReference'] = next((row for row in authorized if row is previous), authorized[0])
        else:
            session.pop('resourceReference', None)
        return result

    def set_audio_language(self, token, language):
        if language not in SOURCE_LANGUAGES:
            raise ValueError('unsupported_audio_language')
        with self.lock:
            session = self.sessions[token]
            if not session.get('localResources'):
                raise ValueError('resource_protocol_required')
            # A language hint changes requested metadata only. It never grants
            # identity, download/translation rights, or a playback clock.
            session['resourceAudioLanguage'] = language

    def resource(self, token, resource_id, version, *, admit=None):
        with self.lock:
            session = self.sessions[token]
            for descriptor, body, candidate in self.resource_exports(session):
                if body is not None and descriptor['id'] == resource_id and descriptor['version'] == version:
                    downloads = session.setdefault('resourceDownloads', {})
                    key = (resource_id, version)
                    # One normal fetch and one interrupted-transfer retry.
                    # Keep the whole viewer's immutable-version history bounded.
                    if downloads.get(key, 0) >= 2 or sum(downloads.values()) >= 8:
                        raise BlockingIOError('subtitle_download_limit')
                    if admit is not None and not admit(len(body)):
                        raise BlockingIOError('subtitle_download_limit')
                    downloads[key] = downloads.get(key, 0) + 1
                    session['lastAccess'] = time.time()
                    # Retain the authorized file identity. Neither downloading
                    # nor selecting it grants paid work or proves playback.
                    session['resourceReference'] = candidate
                    return body
            raise KeyError('subtitle_resource_unavailable')
    def variant_catalog(self):
        catalog = getattr(self, 'variants', None)
        if catalog is None or catalog.candidates is not self.candidates:
            catalog = self.variants = SubtitleVariants(self.candidates)
        return catalog

    def caption_tracks(self, candidate, start, end, rate, intercept):
        catalog = self.variant_catalog()
        tracks = []
        for language, cues in candidate['tracks'].items():
            if language not in LANGUAGES:continue
            generated = self.ai_track(candidate, language)
            if generated and candidate.get('provenance',{}).get(language,{}).get('partial'):
                required={c['index'] for c in source_track(candidate) or []
                          if c['end']>=rate*start+intercept and c['start']<=rate*end+intercept}
                if not required.issubset({c['index'] for c in cues}):continue
            emitted = [dict(index=cue['index'], start=(cue['start']-intercept)/rate,
                            end=(cue['end']-intercept)/rate,
                            text=cue['text'])
                       for cue in cues if cue['end'] >= rate*start+intercept
                       and cue['start'] <= rate*end+intercept]
            if emitted:
                track = dict(language=language, verified=True, cues=emitted)
                choice = catalog.track(candidate, language)
                if choice:
                    track['variantId'] = choice['id']
                tracks.append(track)
        return tracks

    @staticmethod
    def ai_track(candidate, language):
        return bool(candidate and candidate.get('provenance',{}).get(language,{}).get('generated'))

    @classmethod
    def preferred_track(cls, candidate, preferred):
        if not candidate:
            return None
        return next((tag for tag in (preferred, 'en') if tag in candidate['tracks']), None)

    def visible_windows(self, session):
        """Report a foreign film as still synchronizing until its translation is ready.

        Clients render only the preferred language, the other Chinese script or
        English. A proven window without any of them is not an absent subtitle.
        """
        reference=session.get('reference')
        if not reference or source_language(reference)=='en':return session['windows']
        language=session['language']
        shown={language,'en',*(CHINESE if language in CHINESE else ())}
        return [{**window,'state':'TRANSLATING'} if window['state']=='LOCKED' and not session.get('variantId')
                and not shown.intersection(track['language'] for track in window['tracks']) else window
                for window in session['windows']]

    def clock_window(self, session, candidate, start, end, rate, intercept):
        tracks = self.caption_tracks(candidate, start, end, rate, intercept)
        session['windows'] = [window for window in session['windows']
                              if window['end'] <= start and window['end'] > end-180]
        session['windows'].append(dict(start=start, end=end, state='LOCKED',
            # Generic guide entries have no provider movie id. The active
            # session already binds this programme key to the verified asset.
            program=self.programme.get('movieId') or self.programme['key'], asset=session['asset'],
            tracks=tracks, subtitleClock=dict(rate=rate, intercept=intercept)))

    def project_transport(self,session,clock,*,start,end,position,epoch,asset,token):
        model=session.get('sourceModel')
        evidence=project_clock(model,clock,asset=asset,programme=self.programme['key'],epoch=epoch,start=start,position=position,ad_start=session.get('adStart'),ad_clock_start=session.get('adClockStart'),now=time.time())
        if evidence is None:
            if model and epoch!=model['epoch'] and session.get('adStart') is not None and session.get('transportRejectedEpoch')!=epoch:
                session['transportRejectedEpoch']=epoch
                self.event('client_transport_clock_rejected',session=token,epoch=epoch,clockAvailable=clock is not None,adClockStart=session.get('adClockStart'),clockReturn=clock.get('updatedAt') if clock else None,adStart=session.get('adStart'),returnStart=start,modelAgeSeconds=round(time.time()-model['verifiedAt'],3))
            if session.get('transportAt') is not None:
                session.pop('transportAt',None)
                session['windows']=[w for w in session['windows'] if w['end']<=position]
            return False
        candidate=model['reference'];rate=evidence['rate'];intercept=evidence['intercept']
        if evidence['resumed']:
            # SSAI can edit content while preserving plausible AV timestamps.
            # A transport proposal is a search hint, never permission to show
            # movie captions until fresh dialogue confirms the content clock.
            if session.get('pendingTransport',{}).get('epoch')!=epoch:
                self.event('client_transport_clock_pending',session=token,epoch=epoch,start=start,end=end,rate=rate,intercept=intercept,sourceMovieAdvanceSeconds=evidence['sourceMovieAdvanceSeconds'])
            session['pendingTransport']=dict(epoch=epoch,**evidence)
            session.update(priorReference=candidate,priorRate=rate,priorRateVerified=True,reference=None,intercept=None)
            session.pop('transportAt',None)
            session['windows']=[w for w in session['windows'] if w['end']<=start]
            return False
        session.update(reference=candidate,lastMatchedReference=candidate,rate=rate,rateVerified=True,intercept=intercept,unmatchedWindows=0,exhausted=False,transportAt=time.time())
        session['acceptedClock']=dict(page=candidate['page'],rate=rate,intercept=intercept)
        self.clock_window(session,candidate,evidence['start'],max(end+12,position+12),rate,intercept)
        return True

    def ingest(self,token,data):
        with self.lock:
            session=self.sessions[token]
            if not self.valid_context(data.get('source'),data.get('programme')) or data.get('programmeKey')!=self.programme['key']:raise ValueError('stale_programme')
            if session.get('localResources'):
                if session.get('localAlignmentOnly') or data.get('words'):
                    raise ValueError('local_alignment_required')
                return
            epoch=data.get('epoch');asset=data.get('asset');ad=data.get('ad')
            if not isinstance(epoch,int) or isinstance(epoch,bool) or not 0<=epoch<1e9 or not isinstance(asset,str) or not 1<=len(asset)<=512 or not isinstance(ad,bool):raise ValueError('invalid_epoch')
            start=finite(data.get('start'),0,86400*14);end=finite(data.get('end'),start,start+40)
            position=finite(data.get('position',end),0,end+120)
            clock=source_clock(data.get('sourceClock'),end)
            serial=data.get('serial')
            seen=session.setdefault('seenObservations',set())
            if not isinstance(serial,int) or isinstance(serial,bool) or serial<1 or serial in seen or serial<=session['lastObservation']-128:raise ValueError('replayed_observation')
            raw=data.get('words',[])
            if not isinstance(raw,list) or len(raw)>512:raise ValueError('word_limit')
            words=[]
            for w in raw:
                if not isinstance(w,dict) or not isinstance(w.get('word'),str) or not 0<len(w['word'])<=200:raise ValueError('invalid_word')
                a=finite(w.get('start'),0,end-start+.5);b=finite(w.get('end'),a,end-start+.5)
                words.append(dict(word=w['word'],start=a,end=b,probability=finite(w.get('probability'),0,1)))
            language=data.get('language',session['language'])
            if language not in LANGUAGES:raise ValueError('unsupported_language')
            self.set_language(token,language)
            previous=session['lastWindow']
            if previous and epoch<session['epoch']:raise ValueError('stale_epoch')
            delayed=serial<session['lastObservation']
            if delayed and (epoch!=session['epoch'] or asset!=session['asset'] or ad!=session['ad']):raise ValueError('stale_epoch')
            highest=max(serial,session['lastObservation'])
            seen.add(serial);seen.intersection_update(s for s in seen if s>highest-128)
            # Heartbeats can overtake a larger speech request on another HTTP
            # connection. Keep unique speech in this asset epoch, without
            # rewinding the viewer's latest transport observation.
            if delayed and not words:return
            if words and not ad:
                speech=data.get('audioLanguage','en')
                if not isinstance(speech,str) or speech not in LANGUAGES:raise ValueError('unsupported_language')
                prior_speech=session.get('audioLanguage')
                if prior_speech is not None and speech!=prior_speech:
                    if delayed or epoch<session['audioLanguageEpoch']:return
                    # A noisy auto-detected window cannot replace a verified
                    # language in the same audio epoch. Before a lock, a later
                    # usable window may correct the initial language guess.
                    if epoch==session['audioLanguageEpoch'] and session.get('rateVerified',False):return
                if prior_speech!=speech and hasattr(self,'requested_languages'):
                    self.fetch_subtitles(speech)
            changed=(session['epoch']!=epoch or session['asset']!=asset or session['programmeKey']!=self.programme['key'])
            if changed:
                session.pop('semanticState',None)
                session.pop('semanticClockLimit',None)
                session.pop('pendingTransport',None)
                session.pop('speechHistory',None)
                session.pop('fragmentClocks',None)
                session.pop('prefixClocks',None)
                session.pop('clockJump',None);session.pop('acceptedClock',None);session.pop('editionSwitch',None)
                session.pop('sparseClockProposal',None)
                if session['programmeKey']!=self.programme['key']:
                    session.pop('variantId',None)
                    session.pop('priorReference',None);session.pop('priorRate',None);session.pop('priorAsset',None);session.pop('lastMatchedReference',None)
                    session.pop('sourceModel',None);session.pop('transportAt',None);session.pop('adStart',None);session.pop('adClockStart',None)
                elif session.get('reference') is not None or (session.get('lastMatchedReference') is not None and (ad or session.get('rateVerified',False))):
                    session['priorReference']=session['reference'] or session['lastMatchedReference'];session['priorRate']=session['rate'];session['priorRateVerified']=session.get('rateVerified',False);session['priorAsset']=session['asset']
                if not ad and session.get('priorAsset')!=asset:session['priorRateVerified']=False
                model=session.get('sourceModel')
                if not ad and model and model['asset']==asset and model['programme']==self.programme['key']:
                    session['priorReference']=model['reference'];session['priorRate']=model['rate'];session['priorRateVerified']=True
                session.update(epoch=epoch,asset=asset,reference=None,intercept=None,rate=session.get('priorRate',1.),points={},rateVerified=False,programmeKey=self.programme['key'],unmatchedWindows=0,exhausted=False,pendingAnchors={})
            window=previous if delayed and previous and previous['end']>end else dict(start=start,end=end)
            session.update(lastObservation=highest,lastAccess=time.time(),lastWindow=window,ad=ad)
            if changed or ad or (words and speech != 'en'):
                session.pop('earlySpeech', None)
            if ad or (words and speech != 'en'):
                session.pop('fragmentClocks', None)
                session.pop('prefixClocks', None)
            if ad:
                session.pop('sparseClockProposal', None)
                session.pop('semanticState',None)
                session.pop('semanticClockLimit',None)
                if changed or 'adStart' not in session:
                    session['adStart']=start
                    session['adClockStart']=clock['updatedAt'] if clock and abs(clock['updatedAt']-start)<=12 else None
                session.pop('transportAt',None)
                session['windows']=[w for w in session['windows'] if w['end']<=start]
                session['reference']=None;session['intercept']=None;session['points']={}
                session['windows'].append(dict(start=start,end=end,state='SUSPENDED',program=self.programme['movieId'],asset=asset,tracks=[]))
                self.event('advert_observation',session=token,epoch=epoch,start=start,end=end)
                return
            projected=self.project_transport(session,clock,start=start,end=end,position=position,epoch=epoch,asset=asset,token=token)
            # Discovery can outlast multiple ASR windows. Missing references
            # cannot count as acoustic failures. Keep a short in-memory queue
            # per playback epoch, never audio, and use original media times.
            early = session.get('earlySpeech', [])
            cutoff = max(position, window['end']) - 120
            early[:] = [item for item in early if item[0] >= cutoff]
            # A reference match alone does not establish its playback rate.
            # Keep queued timestamped speech until consumed, even after an
            # initial lock; it can establish the current clock without new ASR.
            if session.get('adStart') is not None:
                early.clear()
            if not self.candidates and session['reference'] is None:
                if words and speech == 'en' and self.candidates is None and session.get('adStart') is None:
                    early[:] = [item for item in early if item[0] != start]
                    if start >= cutoff:
                        early.append((start, end, words, clock))
                    session['earlySpeech'] = sorted(early, key=lambda item: item[0])[-8:]
                return
            buffered_clock_matches=True
            if not words:
                if not early or projected or session.get('audioLanguage') not in (None, 'en'):
                    return
                # Drain at most one validated window per normal heartbeat.
                # Preserve the speech window's original source clock. Never
                # substitute the current heartbeat's clock for old words.
                heartbeat_clock=clock
                start, end, words, clock = early.pop(0)
                buffered_clock_matches=(clock is None and heartbeat_clock is None or
                    clock is not None and heartbeat_clock is not None and
                    clock['epoch']==heartbeat_clock['epoch'] and
                    abs(clock['audioRemoved']-heartbeat_clock['audioRemoved'])<=.001 and
                    abs(clock['videoRemoved']-heartbeat_clock['videoRemoved'])<=.001)
                speech, prior_speech = 'en', session.get('audioLanguage')
            if speech=='en':self.ensure_clock_draft()
            prior=session.get('priorReference')
            known=session['reference'] or session.get('lastMatchedReference') or prior
            preferred=[c for c in self.candidates or [] if self.preferred_track(c,session['language']) not in (None,'en')]
            # Prove the requested language's edition first. An already matched
            # fallback remains available until a preferred edition is verified.
            trial=([known] if self.preferred_track(known,session['language']) not in (None,'en') else preferred[:])
            if known is not None and known not in trial:trial.append(known)
            if known is None or session['unmatchedWindows']>=3:
                trial += [c for c in self.candidates or [] if c not in trial]
            if pinned := session.get('variantId'):
                trial = self.variant_catalog().matching(pinned)
            selected=None
            fallback = []
            foreign=speech=='en' and any(source_language(c)!='en' for c in trial)
            heard=self.recent_speech(session,words,start,end) if foreign else None
            for candidate in trial:
                cues=self.clock_cues(candidate,speech)
                if cues is None:continue
                candidate_rate=session['rate'] if session.get('candidateKey')==candidate['page'] else session.get('priorRate',1.) if candidate is prior else 1.
                spoken,begin=heard if foreign and source_language(candidate)!='en' and session['reference'] is None else (words,start)
                fragments = [] if (speech == 'en' and source_language(candidate) == 'en'
                                   and session.get('adStart') is None) else None
                prefix_fragments = [] if fragments is not None and len(trial)<=16 else None
                offset,anchors=align(spoken,cues,begin,rate=candidate_rate,language=speech,
                                     fragments=fragments, prefix_fragments=prefix_fragments)
                # Accumulate distinct, exact cue-onset matches across overlapping
                # windows. Epoch/asset changes clear this evidence completely.
                fresh_ids={a['cue'] for a in anchors}
                pending_key=speech+':'+candidate['page']
                pending=session.setdefault('pendingAnchors',{}).setdefault(pending_key,{})
                for anchor in anchors:
                    if not anchor.get('prefixConsensus'):pending[anchor['cue']]=anchor
                pending={key:a for key,a in pending.items() if end-120 <= a['asrStart'] <= end and not a.get('prefixConsensus')}
                session['pendingAnchors'][pending_key]=pending
                accumulated=list({**pending,**{a['cue']:a for a in anchors if a.get('prefixConsensus')}}.values())
                known_rate=(session.get('candidateKey')==candidate['page'] and session.get('rateVerified',False) or candidate is prior and session.get('priorRateVerified',False))
                rates=[candidate_rate] if known_rate else [1.,24/25,(24000/1001)/25,25/24,25/(24000/1001)]
                identity=candidate.get('provenance',{}).get(source_language(candidate),{}).get('imdbId')
                bound=bool(isinstance(identity,str) and re.fullmatch(r'tt[0-9]{7,10}',identity) and
                           (self.programme.get('imdbId') is None or self.programme['imdbId']==identity))
                hypotheses=[]
                for trial_rate in rates:
                    projected=[{**a,'offset':a['subtitleStart']-trial_rate*a['asrStart']} for a in accumulated]
                    clusters=[[a for a in projected if abs(a['offset']-c['offset'])<.6] for c in projected]
                    cluster=max((group for group in clusters if any(a['cue'] in fresh_ids for a in group)),key=len,default=[])
                    if not cluster:continue
                    ordinary=[a for a in cluster if not (a.get('shortCuePrefix'))]
                    ordinary_span=(max(a['asrStart'] for a in ordinary)-min(a['asrStart'] for a in ordinary)) if ordinary else 0
                    ordinary_proof=(len(ordinary)>=3 and ordinary_span>=4 or
                        (candidate is prior or bound) and len(ordinary)>=2 and ordinary_span>=2 and all(a['words']>=8 for a in ordinary) or
                        candidate is prior and session.get('priorRateVerified',False) and len(ordinary)>=2 and ordinary_span>=2 and all(a['words']>=4 for a in ordinary))
                    if any(a.get('shortCuePrefix') for a in cluster):
                        if ordinary_proof:cluster=ordinary
                        else:
                            cluster=short_cue_clock_cluster(projected,fresh_ids)
                            if not cluster:continue
                    count=len({a['cue'] for a in cluster})
                    span=max(a['asrStart'] for a in cluster)-min(a['asrStart'] for a in cluster)
                    long_pair=(candidate is prior or bound) and count>=2 and span>=2 and all(a['words']>=8 for a in cluster)
                    warm_pair=(candidate is prior and session.get('priorRateVerified',False) and
                               count>=2 and span>=2 and all(a['words']>=4 for a in cluster))
                    if not ((count>=3 and span>=4) or long_pair or warm_pair):continue
                    intercept=statistics.median(a['offset'] for a in cluster)
                    spread=statistics.median(abs(a['offset']-intercept) for a in cluster)
                    hypotheses.append((count,-spread,trial_rate,intercept,cluster))
                if hypotheses:
                    _,_,candidate_rate,offset,anchors=max(hypotheses,key=lambda h:(h[0],h[1]))
                prefix_proposal = (accumulate_prefixes(session,candidate,cues,prefix_fragments,end,rates,require_fresh=False)
                                   if prefix_fragments is not None else None)
                if prefix_proposal:
                    fallback.append(prefix_proposal)
                if offset is not None:
                    if any(a.get('prefixConsensus') for a in anchors):
                        # This proof can be valid for several edits of a film.
                        # Examine every edition before proposing a sparse lock.
                        pass  # Only fingerprint-scoped numeric history may propose this clock.
                    else:
                        selected=(candidate,anchors,candidate_rate)
                        break
                if fragments:
                    group = accumulate_fragments(session, candidate, cues, fragments, end, candidate_rate)
                    if group:
                        agrees=False
                        if prefix_proposal and not any(a.get('ambiguousEvidence') for a in prefix_proposal[1]):
                            _,prefix_group,prefix_rate=prefix_proposal
                            a=prefix_rate*end+statistics.median(x['offset'] for x in prefix_group)
                            b=candidate_rate*end+statistics.median(x['offset'] for x in group)
                            agrees=abs(a-b)<.55
                        if not agrees:fallback.append((candidate, group, candidate_rate))
            # Stronger ordinary evidence from any edition wins.
            if selected is None and len(fallback) == 1:
                proposal=fallback[0]
                if (not any(a.get('prefixConsensus') for a in proposal[1]) or
                        any(a.get('freshEvidence') for a in proposal[1])):
                    selected = proposal
            matcher=getattr(self,'semantic_matcher',None)
            if selected is None and clock is not None:
                ai=getattr(getattr(self,'cache',None),'ai',None)
                if matcher is None and ai is not None:
                    matcher=self.semantic_matcher=SemanticDialogue(ai,self.lock,lambda:self.sessions,
                        lambda:self.candidates,self.event)
                if matcher is not None:
                    selected=matcher.take(session,trial,end,speech,token)
                    identity=(getattr(self,'resource_identity',None) if
                              getattr(self,'resource_identity_programme',None)==self.programme['key'] else None)
                    model=session.get('sourceModel',{})
                    refresh_semantic=(projected and model.get('semanticDialogue') and
                        model.get('maxAgeSeconds',1800)-(time.time()-model.get('verifiedAt',0))<=180)
                    if selected is None and ((not projected and session['unmatchedWindows']>=2) or refresh_semantic):
                        for candidate in trial:
                            if matcher.offer(token,session,identity,candidate,speech,words,start,end):break
            if selected is None:
                if prior_speech is not None and speech!=prior_speech:
                    self.event('unmatched_speech_language',session=token,epoch=epoch,language=speech)
                    return
                if len(words)>=10:
                    session['unmatchedWindows']+=1;session['exhausted']=not projected and session['unmatchedWindows']>=3
                    if not projected:
                        session['reference']=None;session['intercept']=None;session['windows']=[w for w in session['windows'] if w['end']<=start]
                    self.event('unmatched_speech',session=token,start=start,end=end,words=len(words))
                return
            candidate,anchors,selected_rate=selected
            semantic_verified=any(a.get('semanticDialogue') for a in anchors)
            if not semantic_verified:session.pop('semanticState',None)
            if prior_speech is not None and speech!=prior_speech:
                for key in ('priorReference','lastMatchedReference','sourceModel','transportAt','pendingTransport','candidateKey','priorRate','priorRateVerified','priorAsset','adStart','adClockStart','acceptedClock','editionSwitch','clockJump'):
                    session.pop(key,None)
                session.update(reference=None,windows=[],intercept=None,rate=1.,rateVerified=False,points={},unmatchedWindows=0,exhausted=False)
            session['audioLanguage']=speech
            session['audioLanguageEpoch']=epoch
            if session.get('adStart') is not None:
                exact=[a for a in anchors if not (a.get('fuzzyPrefix') or a.get('sparseWords') or a.get('semanticDialogue')) and a['words']>=4]
                enough_exact=(len({a['cue'] for a in exact})>=2 and
                    max(a['asrStart'] for a in exact)-min(a['asrStart'] for a in exact)>=2)
                if not enough_exact and not short_cue_clock_evidence(anchors) and not semantic_verified:
                    return
                if enough_exact:anchors=exact
            accepted=session.get('acceptedClock',{})
            if any(anchor.get('sparseWords') for anchor in anchors):
                offset = statistics.median(a['subtitleStart'] - selected_rate * a['asrStart'] for a in anchors)
                fingerprint = track_fingerprint(self.clock_cues(candidate, speech) or [])
                trusted = (accepted.get('page') == candidate['page']
                           and session.get('acceptedTrack') == fingerprint
                           and abs(accepted['intercept'] - offset) < .6)
                if not trusted:
                    proposal = session.get('sparseClockProposal')
                    cue_ids = {a['cue'] for a in anchors}
                    if proposal and proposal.get('track') != fingerprint:
                        proposal = None
                    agrees = (proposal and proposal['page'] == candidate['page']
                              and 3 <= end - proposal['end'] <= 40
                              and abs(proposal['intercept'] - offset) < .55
                              and bool(cue_ids - proposal['cueIds']))
                    if not agrees:
                        if (not proposal or proposal['page'] != candidate['page']
                                or end - proposal['end'] > 40
                                or abs(proposal['intercept'] - offset) >= .55):
                            session['sparseClockProposal'] = dict(page=candidate['page'], end=end, track=fingerprint,
                                                                   intercept=offset, cueIds=cue_ids)
                        return
            session.pop('sparseClockProposal',None)
            if accepted and accepted.get('page')!=candidate['page']:
                pending=session.setdefault('editionSwitch',{})
                if pending.get('page')!=candidate['page']:
                    pending=dict(page=candidate['page'],windows=[]);session['editionSwitch']=pending
                windows=pending['windows']
                windows[:]=[w for w in windows if end-w['end']<=30]
                windows.append(dict(end=end,cues=[a['cue'] for a in anchors]))
                if not (len({w['end'] for w in windows})>=2 and
                        max(w['end'] for w in windows)-min(w['end'] for w in windows)>=6 and
                        len({cue for w in windows for cue in w['cues']})>=4):
                    session.pop('sourceModel',None);session.pop('transportAt',None)
                    session['reference']=None
                    session['windows']=[w for w in session['windows'] if w['end']<=start]
                    self.event('subtitle_edition_pending',session=token,epoch=epoch,start=start,end=end)
                    return
                self.event('subtitle_edition_changed',session=token,epoch=epoch,start=start,end=end,
                           referenceId=hashlib.sha256(candidate['page'].encode()).hexdigest())
            session.pop('editionSwitch',None)
            if session.get('candidateKey')!=candidate['page']:
                session.update(candidateKey=candidate['page'],points={},intercept=None,rate=selected_rate)
            old_points=dict(session['points'])
            for a in anchors:session['points'][a['cue']]=dict(cue=a['cue'],sourcePts=a['asrStart'],subtitleStart=a['subtitleStart'])
            points=list(session['points'].values())[-128:];proposal=fit_clock_rate(points,session['rate'])
            rate=selected_rate if semantic_verified else proposal['rate'] if proposal else session['rate'] if session.get('rateVerified',False) else selected_rate
            intercept=proposal['intercept'] if proposal else statistics.median(a['subtitleStart']-rate*a['asrStart'] for a in anchors)
            baseline=session.get('acceptedClock',{})
            baseline=baseline if baseline.get('page')==candidate['page'] else {}
            prior=baseline.get('intercept',session['intercept']);old_rate=baseline.get('rate',session['rate'])
            residuals=[(a['subtitleStart']-(old_rate*a['asrStart']+prior))/old_rate for a in anchors] if prior is not None else []
            innovation=abs((rate*end+intercept)-(old_rate*end+prior))/rate if prior is not None else 0
            if innovation>.9:
                proven_clock=bool(baseline and session.get('rateVerified',False))
                jumps=session.setdefault('clockJump',[])
                horizon=120 if proven_clock else 30
                jumps[:]=[j for j in jumps if end-j['end']<=horizon and abs(j['offset']-(rate*end+intercept-end))<.5][-7:]
                jumps.append(dict(end=end,offset=rate*end+intercept-end,cues=[a['cue'] for a in anchors],
                    points=[dict(cue=a['cue'],sourcePts=a['asrStart'],subtitleStart=a['subtitleStart']) for a in anchors[:128] if start<=a['asrStart']<end]))
                confirmed=(len({j['end'] for j in jumps})>=2 and
                    max(j['end'] for j in jumps)-min(j['end'] for j in jumps)>=6 and
                    len({cue for j in jumps for cue in j['cues']})>=4)
                jump_points={p['cue']:p for j in jumps for p in j.get('points',[])}
                jump_points=dict(list(jump_points.items())[-128:])
                if confirmed and proven_clock:
                    # A short, internally consistent ASR timing wobble must
                    # not replace a clock already proved across 45 seconds.
                    jump_intercept=statistics.median(p['subtitleStart']-rate*p['sourcePts'] for p in jump_points.values()) if jump_points else intercept
                    confirmed=clock_rate_confident(list(jump_points.values()),rate,jump_intercept)
                    if confirmed:intercept=jump_intercept
                if not confirmed:
                    session.pop('sourceModel',None);session.pop('transportAt',None)
                    session['reference']=None;session['windows']=[w for w in session['windows'] if w['end']<=start]
                    session['points']=old_points
                    self.event('acoustic_clock_rejected',session=token,epoch=epoch,start=start,end=end,innovationSeconds=innovation)
                    return
                session['points']=jump_points if proven_clock else {a['cue']:dict(cue=a['cue'],sourcePts=a['asrStart'],subtitleStart=a['subtitleStart']) for a in anchors}
                points=list(session['points'].values())
                self.event('acoustic_clock_jump_confirmed',session=token,epoch=epoch,start=start,end=end,innovationSeconds=innovation)
            session.pop('clockJump',None)
            session['acceptedTrack'] = track_fingerprint(self.clock_cues(candidate, speech) or [])
            session['acceptedClock']=dict(page=candidate['page'],rate=rate,intercept=intercept)
            warm_rate=bool(candidate is session.get('priorReference') and session.get('priorRateVerified',False) and abs(rate-session.get('priorRate',rate))<1e-8)
            candidate = self.pin_reference(candidate, session.get('lastMatchedReference'))
            session.update(lastMatchedReference=candidate,reference=candidate,intercept=intercept,rate=rate,rateVerified=clock_rate_confident(points,rate,intercept) or warm_rate,unmatchedWindows=0,exhausted=False)
            prior_model=session.get('sourceModel')
            resuming=bool(warm_rate and prior_model and prior_model['epoch']!=epoch and session.get('acousticResumeEpoch')!=epoch)
            pending=session.get('pendingTransport')
            inherited=bool(prior_model and prior_model['reference']['page']==candidate['page'] and prior_model['rate']==rate and clock and prior_model['clock']['epoch']==clock['epoch'] and abs(prior_model['intercept']-intercept)/rate<=.75)
            if clock and (session.get('rateVerified',False) or inherited):
                session['sourceModel']=dict(asset=asset,programme=self.programme['key'],epoch=epoch,clock=clock,reference=candidate,rate=rate,intercept=intercept,verifiedAt=time.time(),notBefore=prior_model.get('notBefore',0) if inherited else 0)
                if semantic_verified:
                    session['sourceModel'].update(semanticDialogue=True,maxAgeSeconds=session.pop('semanticClockLimit',1800))
            # Refresh only observed movie windows; ad intervals remain excluded.
            trusted_rate=session.get('rateVerified',False) or candidate is session.get('priorReference') and session.get('priorRateVerified',False) and abs(rate-session.get('priorRate',rate))<1e-8
            movie_end=max(end+12,position+12) if trusted_rate and buffered_clock_matches else end+12
            self.clock_window(session,candidate,start,movie_end,rate,intercept)
            self.event('client_acoustic_lock',referenceId=hashlib.sha256(candidate['page'].encode()).hexdigest(),session=token,epoch=epoch,start=start,end=end,rate=rate,intercept=intercept,anchors=anchors,residualSeconds=residuals,clockRateVerified=session['rateVerified'],clockRateReused=warm_rate,alignmentMethod='semantic_dialogue' if semantic_verified else 'sparse_dialogue' if any(a.get('sparseWords') for a in anchors) else 'exact_dialogue')
            if resuming:
                session['acousticResumeEpoch']=epoch
                if clock:session['transportAt']=time.time()
                self.event('client_acoustic_clock_resume',session=token,epoch=epoch,referenceId=hashlib.sha256(candidate['page'].encode()).hexdigest(),start=start,end=end,rate=rate,intercept=intercept,confirmationCues=[a['cue'] for a in anchors],transportProposalErrorSeconds=(intercept-pending['intercept'])/rate if pending else None)
                session.pop('pendingTransport',None);session.pop('adStart',None);session.pop('adClockStart',None)
    def set_language(self, token, language, variant=UNCHANGED):
        if language not in LANGUAGES:
            raise ValueError('unsupported_language')
        with self.lock:
            session = self.sessions[token]
            if variant is UNCHANGED and session.get('variantId'):
                # A delayed audio request cannot undo the picker selection.
                return
            if language != session['language']:
                session.pop('resourceReference', None)
                session['language'] = language
                if hasattr(self, 'requested_languages'):
                    self.fetch_subtitles(language)
            if variant is UNCHANGED:
                return
            if variant is not None and (not isinstance(variant, str) or not re.fullmatch(r'[a-f0-9]{64}', variant)):
                raise ValueError('invalid_subtitle_variant')
            catalog = self.variant_catalog()
            reference = session.get('reference')
            if variant and not catalog.matching(variant) and not catalog.supports(reference, variant):
                variant = None
            if variant == session.get('variantId'):
                return
            session.pop('resourceReference', None)
            session['variantId'] = variant
            if not variant:
                return
            if catalog.supports(reference, variant):
                return
            speech = session.get('audioLanguage', 'en')
            acoustic_key = catalog.key(reference, speech)
            equivalent = next((candidate for candidate in catalog.matching(variant)
                               if acoustic_key and catalog.key(candidate, speech) == acoustic_key), None)
            if equivalent is not None and not session.get('ad'):
                self.replace_reference(session, equivalent)
                return
            # Another cut requires fresh acoustic evidence. Ads stay suspended.
            for key in ('lastMatchedReference', 'priorReference', 'priorRate',
                        'priorRateVerified', 'priorAsset', 'sourceModel', 'transportAt',
                        'pendingTransport', 'candidateKey', 'acceptedClock',
                        'editionSwitch', 'clockJump', 'sparseClockProposal', 'fragmentClocks', 'prefixClocks', 'earlySpeech'):
                session.pop(key, None)
            session.update(reference=None, intercept=None, rate=1., rateVerified=False,
                           points={}, pendingAnchors={}, unmatchedWindows=0, exhausted=False,
                           windows=[window for window in session['windows'] if window['state'] == 'SUSPENDED'])

    @staticmethod
    def pin_reference(candidate, previous=None):
        if '_bodyPins' in candidate:
            return candidate
        if (previous and '_bodyPins' in previous and
                previous['page'] == candidate['page'] and previous['tracks'] == candidate['tracks'] and
                previous.get('provenance') == candidate.get('provenance')):
            return previous
        bodies = [cues for cues in candidate['tracks'].values() if isinstance(cues, CachedCues)]
        if not bodies:
            return candidate
        return {**candidate, '_bodyPins': tuple(cues.shared_pin() for cues in bodies)}

    def replace_reference(self, session, candidate):
        candidate = self.pin_reference(candidate, session.get('lastMatchedReference'))
        for window in session['windows']:
            if window.get('state') != 'LOCKED' or 'subtitleClock' not in window:
                continue
            window['tracks'] = self.caption_tracks(candidate, window['start'], window['end'],
                                                   **window['subtitleClock'])
        session['reference'] = session['lastMatchedReference'] = candidate
        session['candidateKey'] = candidate['page']
        if session.get('acceptedClock'):
            session['acceptedClock']['page'] = candidate['page']
        if session.get('sourceModel'):
            session['sourceModel']['reference'] = candidate

    def refresh_reference_languages(self, session):
        previous = session.get('reference')
        if not previous or session.get('variantId'):
            return
        speech = session.get('audioLanguage', 'en')
        preferred = session['language']
        # Without a real file in the spoken language, the clock belongs to the
        # exact foreign file whose recovered dialogue proved it.
        acoustic = lambda candidate: candidate['tracks'].get(speech) if source_language(candidate)=='en' else source_track(candidate)
        selection = lambda candidate: self.preferred_track(candidate,preferred)
        def rank(candidate):
            tag = selection(candidate)
            return (tag==preferred, tag not in (None,'en'), not self.ai_track(candidate,tag))
        compatible = (candidate for candidate in self.candidates or []
                      if candidate is not previous
                      and (candidate['page'] == previous['page']
                           or rank(candidate)>rank(previous))
                      and source_language(candidate) == source_language(previous)
                      and acoustic(candidate) == acoustic(previous)
                      and (self.ai_track(previous,selection(previous)) and rank(candidate)>rank(previous)
                           or all(self.ai_track(previous,language) or
                                  candidate['tracks'].get(language) == cues
                                  for language, cues in previous['tracks'].items())))
        current = max(compatible, key=rank, default=None)
        if current is not None and rank(current)>=rank(previous):
            self.replace_reference(session, current)

    def response(self, token, position=None):
        with self.lock:
            session = self.sessions[token]
            session['lastAccess'] = time.time()
            valid = self.valid_context(session['source'], None)
            current = valid and session['programmeKey'] == self.programme['key']
            translation=None
            if current:
                if session.get('localResources'):
                    # A cache hit performs no GET. Retain its independently
                    # authorized file identity, without paid-work authority.
                    self.resource_exports(session)
                self.refresh_reference_languages(session)
                translation=self.ensure_translation(session)
            catalog = self.variant_catalog()
            reference = session.get('reference') if current else None
            pinned = session.get('variantId') if current else None
            allowed = None
            if current and session.get('originalSrt') and self.cache.client_delivery_configured() is False:
                allowed = self._original_choices(session, catalog)
                if pinned and self.candidates is not None and pinned not in allowed.values():
                    session.pop('variantId', None)
                    pinned = None
            phase = ('programme_unavailable' if not valid else
                     'service_unavailable' if self.discovery_error else
                     'searching' if self.candidates is None else
                     ('available' if self.candidates else 'unavailable') if session.get('localAlignmentOnly') else
                     'synchronizing' if session.get('semanticState',{}).get('inFlight') or self.drafting_clock(session) else
                     'unavailable' if not self.candidates or session['exhausted'] else
                     'matched' if reference else 'synchronizing')
            choices = catalog.choices(reference, pinned, allowed) if valid else []
            if pinned:
                active = pinned if catalog.supports(reference, pinned) and not session.get('ad') else None
            else:
                preferred = catalog.track(reference, self.preferred_track(reference,session['language']))
                active = preferred['id'] if preferred and not session.get('ad') else None
            searching = set(getattr(self, 'requested_languages', ()))
            if getattr(self, 'searching_language', None):
                searching.add(self.searching_language)
            window=session.get('lastWindow') or {}
            covered={t['language'] for t in self.caption_tracks(reference,window['start'],window['end'],session['rate'],session['intercept'])} if reference and window and session.get('intercept') is not None else set()
            available=sorted(tag for tag in reference['tracks'] if tag in LANGUAGES and
                not reference.get('provenance',{}).get(tag,{}).get('partial') or tag in covered) if reference else []
            # Before acoustic matching there is no reference yet, but the
            # provider may already have returned usable subtitle tracks. Keep
            # those languages visible so the client can distinguish
            # “resource found, clock pending” from “no resource found”.
            discovered_languages=sorted({tag for candidate in self.candidates or []
                                         for tag, cues in candidate.get('tracks', {}).items()
                                         if tag in LANGUAGES and cues})
            discovered_source_languages=sorted({tag for candidate in self.candidates or []
                                                for tag, cues in candidate.get('tracks', {}).items()
                                                if tag in SOURCE_LANGUAGES and cues})
            retry_after = max(0, math.ceil(getattr(self, 'deferred_until', 0) - time.monotonic()))
            status = dict(phase=phase, translation=translation, candidateCount=len(self.candidates or []),
                          searchingLanguages=sorted(searching) if valid else [],
                          resourceLanguages=sorted({choice['language'] for choice in choices}) or (discovered_languages if allowed is None else []),
                          sourceLanguages=discovered_source_languages,
                          availableLanguages=available,
                          cacheHit=bool(self.candidates and all(candidate.get('cacheHit') for candidate in self.candidates)),
                          variantCandidates=choices, selectedVariantId=pinned, activeVariantId=active)
            if valid and retry_after:
                status['discoveryDeferred'] = True
                status['retryAfterSeconds'] = retry_after
            response = dict(audioLanguageV1=True,
                        transportClockVerified=bool(session.get('transportAt') and time.time()-session['transportAt']<=15
                                                    and reference and not session.get('ad')),
                        session=token, source=session['source'], clientClock=True, playbackReady=False,
                        playbackUrl=session['source'], programmeKey=self.programme['key'], programme=self.programme,
                        mediaClockOrigin=0, subtitleStatus=status, windows=self.visible_windows(session) if current and not session.get('localAlignmentOnly') else [])
            if session.get('localResources'):
                exported = self.resource_exports(session) if current else []
                # A warm cache can be older than the provider cooldown.
                # Coalesce the first repair across viewers, then let maintenance
                # handle further attempts. The worker checks the provider floor
                # under the movie lock before making any request.
                if (current and not exported and status['cacheHit']
                        and not getattr(self, 'discovery_busy', False)
                        and getattr(self, '_warm_repair_key', None) != self.programme['key']
                        and self._may_retry_original(session)):
                    self._warm_repair_key = self.programme['key']
                    self.fetch_subtitles('en', recover_original=True)
                response['resourceTimelineV1'] = True
                response['resourceManifest'] = dict(programmeKey=self.programme['key'],
                    state='available' if exported else 'pending' if self.candidates is None else 'unavailable',
                    resources=[item[0] for item in exported])
                if pinned:
                    status['activeVariantId'] = pinned if any(
                        pinned in item[0]['variantIds'] for item in exported) else None
                response['windows'] = []
            elif session.get('resourceTimelineRequested'):
                response['resourceTimelineV1'] = False
                response['resourceTimelineStatus'] = 'not_configured'
            return response

    def guide_failed(self,error):
        with self.lock:
            age=time.time()-self.last_guide_success
            # Retain the current verified programme only inside its scheduled
            # interval and the existing 120-second freshness limit.
            self.gap=age>120 or time.time()>=self.programme['stopUtc']
            self.event('programme_poll_failed',errorType=type(error).__name__,
                       lastGoodAgeSeconds=round(age,3),retainedCurrentProgramme=not self.gap)
    def maintain_once(self):
        if self.stop_event.is_set():return
        with self.lock:
            self.sessions={t:s for t,s in self.sessions.items() if time.time()-s['lastAccess']<=180}
        if time.monotonic()<self.next_guide:return
        self.next_guide=time.monotonic()+25
        try:
            source,programme=self.guide()
            with self.lock:
                changed=programme['key']!=self.programme['key'];self.source,self.programme=source,programme
                self.last_guide_success=time.time();self.gap=False
                if changed:
                    self.discovery_generation+=1
                    self.manual_searches.clear()
                    getattr(self, 'original_retries', set()).clear()
                    self.requested_languages.clear()
                    self.candidates=None
                    self.variants=SubtitleVariants(None)
                    for session in self.sessions.values():
                        session.pop('variantId', None)
                languages = {s['language'] for s in self.sessions.values()}
                if changed:
                    for language in languages or {'en'}:
                        self.fetch_subtitles(language)
                elif not self.discovery_busy and time.monotonic() - self.last_discovery >= RETRY_TTL:
                    available = {language for candidate in self.candidates or [] for language in candidate['tracks']
                                 if not self.ai_track(candidate,language)}
                    # An aligned fallback must not stop discovery for an active
                    # viewer. The shared cache controls each provider retry.
                    # A cached language can have no downloadable edition. Retry
                    # discovery once per hub tick, never once per viewer/poll.
                    recover = self.candidates and any(
                        self._may_retry_original(s) and not self.resource_exports(dict(s))
                        for s in self.sessions.values())
                    if recover:
                        self.fetch_subtitles('en', recover_original=True)
                    for language in languages - available:
                        if not recover or language != 'en':
                            self.fetch_subtitles(language)
        except Exception as error:self.guide_failed(error)

    def maintain(self):
        while not self.stop_event.wait(1):self.maintain_once()
