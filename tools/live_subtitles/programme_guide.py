"""Resolve a viewer route against the current signed public catalog and EPG.

Client hints never authorize a programme or a media fetch. Only metadata and
subtitle resources are read on the server. Playback timing comes from the client.
"""
import hashlib
import json
import re
import threading
import time
import unicodedata
from pathlib import Path
from urllib.parse import urlsplit, urlencode, quote
from urllib.request import Request, urlopen
from service import (snapshot, unload_snapshots, channel_programmes, public_read,
                     official_imdb_id, provider_route_key, official_programme_record)
from subtitle_catalog import title_norm
from subtitle_identity import FILM_TYPES


def wikidata_read(**query):
    url = 'https://www.wikidata.org/w/api.php?' + urlencode(dict(format='json', **query))
    with urlopen(Request(url, headers={'User-Agent': 'BobTV-Subtitle/1.0'}), timeout=5) as response:
        if urlsplit(response.url).hostname != 'www.wikidata.org':
            raise ValueError('unreviewed_film_identity_redirect')
        raw = response.read(1024 * 1024 + 1)
    if len(raw) > 1024 * 1024:
        raise ValueError('film_identity_response_limit')
    return json.loads(raw)


def film_number(title):
    # Normalize Unicode Roman sequel numbers without dropping the sequel.
    return re.sub(r'[\u2160-\u216b\u2170-\u217b]$',
                  lambda match: str(int(unicodedata.numeric(match[0]))), title)


def film_search_title(title):
    # A programme may split one feature across two broadcast slots. Strip only
    # explicit bracketed part markers, retaining numbered sequel identities.
    return film_number(re.sub(r'\s*[（(](?:上|中|下)(?:集|部)?[）)]\s*$', '', title).strip())


def film_alias(title, year=None, imdb_id=None, *, reviewed_only=False):
    """Require a unique film with the exact localized label or alias."""
    title = film_search_title(title)
    # Reviewed titles bridge naming differences. A checked-in pointer
    # still needs a fresh matching movie record before seeding subtitle search.
    aliases = json.loads((Path(__file__).with_name('film_identity_aliases.json')).read_text())
    if aliases.get('schemaVersion') != 1 or len(aliases.get('films', [])) > 256:
        raise ValueError('invalid_reviewed_film_aliases')
    reviewed = [film for film in aliases['films']
                if any(identity_title(name) == identity_title(title) for name in film['titles'])]
    if reviewed:
        if len(reviewed) != 1:
            return None
        film = reviewed[0]
        imdb, released = film['imdbId'], film['year']
        imdb_type = film.get('imdbType', 'movie')
        if (not re.fullmatch(r'tt[0-9]{7,10}', imdb) or type(released) is not int
                or imdb_type not in FILM_TYPES
                or (year is not None and year != released) or (imdb_id and imdb_id != imdb)):
            return None
        rows = json.loads(public_read('https://v3.sg.media-imdb.com/suggestion/x/'+imdb+'.json')).get('d', [])
        matching = [r for r in rows if r.get('id') == imdb and r.get('qid') == imdb_type
                    and r.get('y') == released and identity_title(r.get('l','')) == identity_title(film['imdbTitle'])]
        if len(matching) != 1:
            return None
        return dict(title=matching[0]['l'], year=released, imdbId=imdb,
                    verifiedTitleAliases=film.get('releaseTitles', []),
                    identityEvidence='reviewed_localized_title_pending_audio_verification')
    if reviewed_only:
        return None
    language = 'zh' if re.search(r'[\u3400-\u9fff]', title) else 'en'
    results = wikidata_read(action='wbsearchentities', language=language, search=title, limit=6)
    ids = [r['id'] for r in results.get('search', []) if re.fullmatch(r'Q[0-9]+', r.get('id', ''))][:6]
    if not ids:
        return None
    entities = wikidata_read(action='wbgetentities', ids='|'.join(ids),
                             props='labels|aliases|claims', languages='zh|zh-hans|zh-hant|en')
    matches = {}
    for item in entities.get('entities', {}).values():
        claims = item.get('claims', {})
        def values(prop):
            return [r.get('mainsnak', {}).get('datavalue', {}).get('value')
                    for r in claims.get(prop, []) if r.get('rank') != 'deprecated']
        if not any(isinstance(v, dict) and v.get('id') == 'Q11424' for v in values('P31')):
            continue
        labels = item.get('labels', {})
        names = list(labels.values()) + [a for entries in item.get('aliases', {}).values() for a in entries]
        if not any(identity_title(n.get('value', '')) == identity_title(title) for n in names):
            continue
        imdb_ids = {v for v in values('P345') if isinstance(v, str) and re.fullmatch(r'tt[0-9]{7,10}', v)}
        years = {int(v['time'][1:5]) for v in values('P577') if isinstance(v, dict)
                 and re.match(r'^\+[0-9]{4}-', v.get('time', ''))}
        if len(imdb_ids) != 1 or len(years) != 1:
            continue
        imdb, released = next(iter(imdb_ids)), next(iter(years))
        if (year is not None and released != year) or (imdb_id and imdb_id != imdb):
            continue
        matches[imdb] = dict(title=labels.get('en', {}).get('value') or title,
                             imdbId=imdb, year=released)
    return next(iter(matches.values())) if len(matches) == 1 else None


def is_player_epg(context):
    return isinstance(context, dict) and context.get('contextKind') == 'player-epg-v1'


def player_programme(context, channel_id, now):
    title, start, stop = (context.get(k) for k in ('title', 'startUtc', 'stopUtc'))
    if (context.get('catalogChannelId') != channel_id or not isinstance(title, str)
            or not 0 < len(title) <= 200 or title != title.strip()
            or not identity_title(title) or any(ord(c) < 32 for c in title)
            or type(start) is not int or type(stop) is not int
            or not start <= now < stop or stop - start > 8 * 3600):
        raise ValueError('invalid_player_programme')
    material = json.dumps([channel_id, title, start, stop], ensure_ascii=False, separators=(',', ':'))
    key = 'player-epg:' + hashlib.sha256(material.encode()).hexdigest()
    if context.get('key') != key:
        raise ValueError('invalid_player_programme_key')
    return dict(key=key, catalogChannelId=channel_id, title=title, startUtc=start, stopUtc=stop,
                contextKind='player-epg-v1', year=None, imdbId=None, movieId=None,
                clockIsSubtitleOffset=False)


def identity_title(value):
    return re.findall(r'[^\W_]+',unicodedata.normalize('NFKC',film_number(value)).casefold())


def video_identity_candidates(exact, programme_type):
    """Filter a published video guide lookup, never a client-supplied type."""
    excluded = {'podcastSeries', 'podcastEpisode'}
    if programme_type in FILM_TYPES:
        excluded.update({'tvSeries', 'tvMiniSeries', 'tvEpisode'})
    # Keep unknown types and conflicting classifications of the same ID
    # ambiguous. Neither channel branding nor runtime proves a film identity.
    remaining = [row for row in exact if row.get('qid') not in excluded]
    retained_ids = {row['id'] for row in remaining}
    if any(row['id'] in retained_ids and row.get('qid') in excluded for row in exact):
        return []
    return remaining


def route_key(source):
    return provider_route_key(source)


class ProgrammeGuide:
    IDLE_SECONDS = 60

    def __init__(self):
        self.catalog_used = 0
        self.lock=threading.RLock();self.metadata={};self.identities={};self.catalog=None;self.catalog_at=0;self.indexed_catalog=None;self.route_index={}
        self.player_lookup_attempts = []
        self.player_lookup_slots = threading.BoundedSemaphore(2)
    def indexed_channels(self,catalog,key):
        with self.lock:
            if self.indexed_catalog is not catalog:
                index={}
                for channel in catalog['channels']:
                    keys={route_key(route['url']) for route in channel['routes']}
                    for route in keys:
                        if route is not None:index.setdefault(route,[]).append(channel)
                self.route_index=index;self.indexed_catalog=catalog
            return self.route_index.get(key,[]) if key is not None else []

    def unload_idle(self):
        """Hold the catalogue and the programmes only while someone needs them."""
        channel_programmes.unload()
        with self.lock:
            if self.catalog is None or time.monotonic() - self.catalog_used <= self.IDLE_SECONDS:
                return False
            self.catalog = self.indexed_catalog = None
            self.route_index = {}
        unload_snapshots()
        return True

    def player_search_identity(self, programme):
        title = programme['title']
        key = ('player-alias', title)
        now = time.time()
        with self.lock:
            cached = self.identities.get(key)
        if cached and now - cached[0] <= 3600:
            result = cached[1]
        else:
            if not self.player_lookup_slots.acquire(blocking=False):
                raise RuntimeError('player_film_lookup_busy')
            try:
                with self.lock:
                    self.player_lookup_attempts = [t for t in self.player_lookup_attempts if now-t < 60]
                    if len(self.player_lookup_attempts) >= 24:
                        raise RuntimeError('player_film_lookup_budget')
                    self.player_lookup_attempts.append(now)
                result = film_alias(title)
                with self.lock:
                    if len(self.identities) >= 1024:self.identities.pop(next(iter(self.identities)))
                    self.identities[key] = (now, result)
            finally:
                self.player_lookup_slots.release()
        return {**programme, **result, 'searchable': True} if result else None

    def channel(self,source):
        with self.lock:
            self.catalog_used=time.monotonic();catalog=self.catalog
        if catalog is None:
            catalog=snapshot('channel-catalog')
            with self.lock:self.catalog=catalog;self.catalog_at=time.monotonic()
        key=route_key(source)
        matches=self.indexed_channels(catalog,key)
        if not matches and time.monotonic()-self.catalog_at>25:
            catalog=snapshot('channel-catalog')
            with self.lock:self.catalog=catalog;self.catalog_at=time.monotonic()
            matches=self.indexed_channels(catalog,key)
        if len(matches)!=1:raise ValueError('unbound_public_route')
        return matches[0]
    def current(self,channel_id,source):
        if time.monotonic()-self.catalog_at>25:
            catalog=snapshot('channel-catalog')
            with self.lock:self.catalog=catalog;self.catalog_at=self.catalog_used=time.monotonic()
        now=time.time();rows=[p for p in channel_programmes(channel_id) if p['startUtc']<=now<p['stopUtc']]
        if len(rows)!=1:raise ValueError('unambiguous_current_programme_required')
        p=rows[0];facts=p.get('provenance',{});movie=facts.get('movieId');episode=facts.get('episodeId');event=facts.get('sourceEventId')
        key=f"{p['sourceId']}:{p['originalChannelId']}:{event or p['startUtc']}:{p['stopUtc']}:{movie or episode or '-'}"
        result=dict(key=key,catalogChannelId=channel_id,programmeSourceId=p['sourceId'],originalChannelId=p['originalChannelId'],sourceEventId=event,movieId=movie if re.fullmatch(r'[a-z0-9-]{1,200}',movie or '') else None,title=p['title'],year=None,imdbId=None,startUtc=p['startUtc'],stopUtc=p['stopUtc'],clockIsSubtitleOffset=False,searchable=False)
        identity = official_programme_record(p, self.metadata, self.lock, read=public_read)
        if identity is not None:
            result.update(identity)
        else:
            # An exact unique movie title can seed retrieval, but cannot authorize
            # captions: every edition still needs independent acoustic alignment.
            title=p['title'];hint=official_imdb_id(facts);year=facts.get('year');kind=facts.get('programmeType')
            if not isinstance(kind, str):
                kind = None
            if kind in {'tvSeries', 'tvMiniSeries', 'tvEpisode', 'podcastSeries', 'podcastEpisode'}:
                return source, result
            identity_key=(title,hint,year,kind)
            with self.lock:cached=self.identities.get(identity_key)
            if cached is None or now-cached[0]>3600:
                rows=json.loads(public_read('https://v3.sg.media-imdb.com/suggestion/x/'+quote(title.lower(),safe='')+'.json')).get('d',[])
                exact=[r for r in rows if identity_title(title) and identity_title(r.get('l',''))==identity_title(title) and re.fullmatch(r'tt[0-9]{7,10}',r.get('id','')) and isinstance(r.get('y'),int) and (not hint or hint==r['id']) and (not isinstance(year,int) or year==r['y'])]
                eligible = video_identity_candidates(exact, kind)
                found=eligible[0] if (len({r['id'] for r in eligible})==1
                    and len({r.get('qid') for r in eligible})==1
                    and len({r['y'] for r in eligible})==1
                    and eligible[0].get('qid') in FILM_TYPES) else None
                with self.lock:
                    if len(self.identities)>=1024:self.identities.pop(next(iter(self.identities)))
                    self.identities[identity_key]=(now,found)
            else:found=cached[1]
            if found:result.update(year=found['y'],imdbId=found['id'],searchable=True,identityEvidence='exact_unique_title_metadata_pending_audio_verification')
            elif (not cached or now-cached[0]>3600) and not exact:
                try:
                    alias=film_alias(title,year if type(year) is int else None,hint,
                                    reviewed_only=not re.search(r'[\u3400-\u9fff]', title))
                except (OSError, ValueError, TypeError, KeyError):
                    alias=None
                if alias:
                    with self.lock:self.identities[identity_key]=(now,dict(y=alias['year'],id=alias['imdbId'],l=alias['title'],alias=alias))
                    result.update(alias)
                    result['searchable'] = True
            if found and found.get('l') and identity_title(found['l']) != identity_title(title):
                result.update(title=found['l'],identityEvidence='localized_film_alias_pending_audio_verification')
            if found and 'alias' in found:
                result.update(found['alias'])
        return source,result
    def resolve(self,source,context=None):
        c=self.channel(source)
        if isinstance(context,dict) and context.get('catalogChannelId') not in (None,c['id']):raise ValueError('route_programme_mismatch')
        if is_player_epg(context):
            return c,(source,player_programme(context,c['id'],time.time()))
        return c,self.current(c['id'],source)
