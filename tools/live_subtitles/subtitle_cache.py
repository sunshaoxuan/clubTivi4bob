"""Persistent, movie/edition/language subtitle resources; never cache live offsets."""
from collections.abc import Sequence
import contextlib
from functools import lru_cache
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata
from weakref import WeakValueDictionary
from urllib.parse import urlsplit

from discovery_worker import check_worker_status
from resource_limits import DiscoveryDeferred, ensure_discovery_headroom, write_workspace
from subtitle_edition import (chinese_script, merge_editions, timing_evidence, track_fingerprint,
                              translation_fingerprint, rebase_translation,
                              source_facts, source_language, source_track)
from subtitle_identity import resolve as resolve_identity, release_year
from subtitle_ai import SubtitleAI, TARGET_NAMES, PIPELINE, PROVIDER as AI_PROVIDER
from subtitle_catalog import (LANGUAGES, SOURCE_LANGUAGES, PROVIDER_AUDIT, discover as catalog_discover, matches_movie_title, parse_srt,
                              resource_path, title_norm, variant_counts)
from subtitle_edition import transcript_fingerprint

NEGATIVE_TTL = 900
RETRY_TTL = 60
RESOURCE_SCHEMA = 6
_PROVIDER_PROCESSES = threading.BoundedSemaphore(1)
MAX_INDEX_BYTES = 4 * 1024 * 1024
MAX_SCAN_ENTRIES = 32768
MAX_SCAN_REFERENCES = 262144


def indexed_title(title):
    match = re.fullmatch(r'(The|An|A) +(.+)', title, re.IGNORECASE)
    if match:
        return f'{match[2]}, {match[1]}'
    return None


def matches_bound_title_year(label, title, year):
    """Only for an independently IMDb-bound file. Keep every token and year."""
    if matches_movie_title(label, title, year):
        return True
    inverted = indexed_title(title)
    if (inverted and re.search(r',\s*' + re.escape(title.split()[0]) + r'\W+' + str(year) + r'\b', label, re.IGNORECASE)
            and matches_movie_title(label, inverted, year)):
        return True
    def latin_ascii(word):
        parts = unicodedata.normalize('NFD', word)
        plain = ''.join(c for c in parts if not unicodedata.combining(c))
        return plain if plain.isascii() and plain.isalpha() else word
    expected, actual = title_norm(title), title_norm(label)
    n = len(expected)
    return bool(n and type(year) is int and 1800 <= year <= 2099
                and actual[n:n+1] == [str(year)]
                and all(a == b or (a.isascii() != b.isascii() and
                                   latin_ascii(a) == latin_ascii(b))
                        for a, b in zip(actual[:n], expected)))


def discovery_aliases(programme, aliases):
    """Spelling hints only. Cache admission still checks the exact release year."""
    if not re.fullmatch(r'tt[0-9]{7,10}', str(programme.get('imdbId', ''))):
        return aliases
    title = programme['title']
    inverted = indexed_title(title)
    if inverted and inverted not in aliases:
        aliases = (*aliases, inverted)
    plain = ''.join(c for c in unicodedata.normalize('NFD', title) if not unicodedata.combining(c))
    if (plain != title and plain.isascii() and plain not in aliases
            and matches_bound_title_year(f"{plain} {programme['year']}", title, programme['year'])):
        return (*aliases, plain)
    return aliases


def release_matches(programme, source_imdb, label, name, year):
    if (isinstance(source_imdb, str) and re.fullmatch(r'tt[0-9]{7,10}', source_imdb)
            and source_imdb == programme.get('imdbId')):
        return matches_bound_title_year(label, name, year)
    return matches_movie_title(label, name, year)


def matches_official_year(programme, label, source_imdb):
    # A verified release year may differ from the official programme year.
    # Retain that edition only with an independent exact film ID and title.
    return (programme.get('identityEvidence') == 'official_movie_record'
            and isinstance(source_imdb, str)
            and re.fullmatch(r'tt[0-9]{7,10}', source_imdb) is not None
            and source_imdb == programme.get('imdbId')
            and type(programme.get('year')) is int
            and matches_movie_title(label, programme['title'], programme['year']))


def verified_release_aliases(programme):
    if programme.get('identityEvidence')=='reviewed_localized_title_pending_audio_verification':
        aliases=programme.get('verifiedTitleAliases',[])
        if (not re.fullmatch(r'tt[0-9]{7,10}',str(programme.get('imdbId','')))
                or not isinstance(aliases,list) or len(aliases)>6
                or any(not isinstance(name,str) or not 1<=len(name)<=200 for name in aliases)):
            return ()
        return tuple(aliases)
    if programme.get('identityEvidence')!='official_movie_record' or not programme.get('imdbId'):
        return ()
    slug = programme.get('movieId') or ''
    if '-aka-' not in slug:
        return ()
    alias = slug.rsplit('-aka-',1)[-1].replace('-',' ')
    return (alias,) if re.fullmatch(r'[a-z0-9 ]{2,80}',alias) else ()


def movie_aliases(programme):
    aliases = []
    imdb = programme.get('imdbId')
    if imdb is not None:
        if not (isinstance(imdb, str) and re.fullmatch(r'tt[0-9]{7,10}', imdb)):
            raise ValueError('unverified_imdb_identifier')
        aliases.append('imdb:' + imdb)
    movie = programme.get('movieId')
    if movie:
        if not isinstance(movie,str) or not re.fullmatch(r'[a-z0-9-]{1,200}', movie):
            raise ValueError('invalid_official_movie_identifier')
        aliases.append('rakuten:' + programme.get('marketCode', 'uk') + ':' + movie)
    title, year = programme.get('title'), programme.get('year')
    if not isinstance(title, str) or not title.strip() or not isinstance(year, int) or not 1888 <= year <= 2100:
        raise ValueError('movie_title_and_year_required')
    if not aliases:
        # Title alone cannot distinguish remakes or unrelated films.
        aliases.append('title-year:' + json.dumps([re.findall(r'[^\W_]+', unicodedata.normalize('NFKC', title).casefold()), year], separators=(',', ':')))
    return aliases


def read_index(path):
    with path.open('rb') as stream:
        data = stream.read(MAX_INDEX_BYTES + 1)
    if len(data) > MAX_INDEX_BYTES:
        raise ValueError('subtitle_index_size_limit')
    return json.loads(data)


def atomic(path, data):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, name = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(data); stream.flush(); os.fsync(stream.fileno())
        os.replace(name, path)
    finally:
        if os.path.exists(name): os.unlink(name)


def write_index(path, manifest):
    data = json.dumps(manifest, ensure_ascii=False).encode()
    if len(data) > MAX_INDEX_BYTES:
        raise DiscoveryDeferred('subtitle_index_size_limit')
    atomic(path, data)


def srt_bytes(cues):
    def stamp(seconds):
        ms = round(seconds * 1000)
        return f'{ms//3600000:02}:{ms//60000%60:02}:{ms//1000%60:02},{ms%1000:03}'
    return '\n\n'.join(f"{i}\n{stamp(c['start'])} --> {stamp(c['end'])}\n{c['text']}" for i, c in enumerate(cues, 1)).encode()


_DECODE_LOCK = threading.Lock()
_PIN_LOCK = threading.Lock()
_PINS = WeakValueDictionary()


@lru_cache(maxsize=8)
def decode_body(path, digest, size, revision):
    with path.open('rb') as stream:
        raw = stream.read(2 * 1024 * 1024 + 1)
    if len(raw) != size or hashlib.sha256(raw).hexdigest() != digest:
        raise ValueError('subtitle_blob_checksum')
    return parse_srt(raw)


class BodyPin:
    def __init__(self, handle):
        self.handle = handle

    def __del__(self):
        self.handle.close()


def prioritize_originals(rows):
    """Rank direct English files at ingestion, never decode lazy hits to sort."""
    def direct(row):
        return (source_language(row) == 'en' and
                source_facts(row).get('provider') == 'OpenSubtitles via Stremio')
    def rank(row):
        cues = row['tracks']['en']
        previous = -1
        for cue in cues:
            if cue['start'] < previous:
                return (1, 0)
            previous = cue['start']
        return (0, -len(cues))
    originals = [row for row in rows if direct(row)]
    if len(originals) < 2 or any(isinstance(row['tracks']['en'], CachedCues) for row in originals):
        return rows
    ordered = iter(sorted(originals, key=rank))
    return [next(ordered) if direct(row) else row for row in rows]


class CachedCues(Sequence):
    """Immutable cue metadata with a bounded, shared decoded body cache."""
    def __init__(self, path, record):
        self.path = path
        self.digest = record['sha256']
        self.size = record['bytes']
        self.count = record['cueCount']
        self.track_digest = record['trackFingerprint']
        self.transcript_digest = record['transcriptFingerprint']

    def pin(self):
        lock = self.path.open('rb')
        try:
            fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
            if self.path.stat().st_ino != os.fstat(lock.fileno()).st_ino:
                raise FileNotFoundError(self.path)
            return lock
        except BaseException:
            lock.close()
            raise

    def shared_pin(self):
        with _PIN_LOCK:
            stat = self.path.stat()
            key = stat.st_dev, stat.st_ino
            pin = _PINS.get(key)
            if pin is None:
                handle = self.pin()
                stat = os.fstat(handle.fileno())
                pin = BodyPin(handle)
                _PINS[(stat.st_dev, stat.st_ino)] = pin
            return pin

    def __len__(self):
        return self.count

    def body(self):
        stat = self.path.stat()
        revision = stat.st_ino, stat.st_size, stat.st_ctime_ns
        with _DECODE_LOCK:
            return decode_body(self.path, self.digest, self.size, revision)

    def __getitem__(self, key):
        return self.body()[key]

    def __iter__(self):
        return iter(self.body())

    def __eq__(self, other):
        if isinstance(other, CachedCues):
            return self.track_digest == other.track_digest
        if isinstance(other, (list, tuple)):
            return self.body() == list(other)
        return NotImplemented


class SubtitleCache:
    def __init__(self, root, *, clock=time.time, legacy_roots=(),
                 delivery_policy_path='/etc/bobtv/subtitle-client-delivery.json',
                 delivery_policy_owner=0, delivery_scope='session-viewing'):
        self.legacy_roots = tuple(Path(p) for p in legacy_roots)
        self.root, self.clock = Path(root), clock
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        (self.root/'blobs').mkdir(exist_ok=True, mode=0o700)
        self.ai = SubtitleAI(self.root/'.ai')
        self.delivery_policy_path = Path(delivery_policy_path)
        self.delivery_policy_owner = delivery_policy_owner
        self.delivery_scope = delivery_scope
        self._delivery_policy_cache = None

    def client_delivery_configured(self):
        """Only a provably absent policy negotiates the legacy window protocol.

        An unreadable, replaced or invalid policy is not an absence of the
        feature. Its file-delivery checks must continue to fail closed.
        """
        try:
            fd = os.open(self.delivery_policy_path.parent,
                         os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                parent = os.fstat(fd)
                if parent.st_uid != self.delivery_policy_owner or parent.st_mode & 0o022:
                    return True
                try:
                    os.stat(self.delivery_policy_path.name, dir_fd=fd,
                            follow_symlinks=False)
                except FileNotFoundError:
                    return False
                return True
            finally:
                os.close(fd)
        except OSError:
            return True

    def client_delivery_allowed(self, programme, candidate, language):
        """A provider/cache record cannot grant its own redistribution rights."""
        imdb = programme.get('imdbId') if isinstance(programme, dict) else None
        if not re.fullmatch(r'tt[0-9]{7,10}', imdb or ''):
            return False
        try:
            directory = self.delivery_policy_path.parent.lstat()
            if (not stat.S_ISDIR(directory.st_mode) or self.delivery_policy_path.parent.is_symlink()
                    or directory.st_uid != self.delivery_policy_owner or directory.st_mode & 0o022):
                return False
            fd = os.open(self.delivery_policy_path, os.O_RDONLY | os.O_NOFOLLOW)
            try:
                details = os.fstat(fd)
                if (not stat.S_ISREG(details.st_mode) or details.st_uid != self.delivery_policy_owner
                        or details.st_mode & 0o022 or details.st_nlink != 1
                        or not 0 < details.st_size <= 512 * 1024):
                    return False
                revision = (details.st_dev, details.st_ino, details.st_size,
                            details.st_mtime_ns, details.st_ctime_ns)
                cached = self._delivery_policy_cache
                if cached and cached[0] == revision:
                    rows = cached[1]
                else:
                    with os.fdopen(fd, 'rb', closefd=False) as source:
                        raw = source.read(512 * 1024 + 1)
                    if len(raw) != details.st_size:
                        return False
                    data = json.loads(raw)
                    if (not isinstance(data, dict) or set(data) != {'schemaVersion', 'resources'}
                            or data['schemaVersion'] != 1 or not isinstance(data['resources'], list)
                            or len(data['resources']) > 2048):
                        return False
                    rows = data['resources']
                    self._delivery_policy_cache = (revision, rows)
            finally:
                os.close(fd)
            base_language = source_language(candidate)
            base = source_track(candidate)
            facts = source_facts(candidate)
            target = candidate.get('tracks', {}).get(language)
            if not base or not target:
                return False
            target_facts = candidate.get('provenance', {}).get(language, {})
            if target_facts.get('imdbId') not in (None, imdb):
                return False
            base_hash, target_hash = track_fingerprint(base), track_fingerprint(target)
            for row in rows:
                if (not isinstance(row, dict) or set(row) != {'imdbId', 'language', 'trackSha256',
                        'provider', 'scope', 'approvalId', 'expiresUtc', 'allowDerivedTranslations'}
                        or row['imdbId'] != imdb or row['scope'] != self.delivery_scope
                        or not isinstance(row['provider'], str) or not 0 < len(row['provider']) <= 128
                        or not isinstance(row['approvalId'], str)
                        or not re.fullmatch(r'[A-Za-z0-9_.:-]{1,128}', row['approvalId'])
                        or type(row['expiresUtc']) is not int or row['expiresUtc'] <= self.clock()
                        or type(row['allowDerivedTranslations']) is not bool):
                    continue
                if (row['language'] == language and row['trackSha256'] == target_hash
                        and row['provider'] == target_facts.get('provider')):
                    return True
                if (row['allowDerivedTranslations'] and row['provider'] == facts.get('provider')
                        and row['language'] == base_language
                        and row['trackSha256'] == base_hash and target_facts.get('generated') is True
                        and target_facts.get('referenceFingerprint') == base_hash
                        and target_facts.get('translatedFrom') == base_language
                        and self.ai.permits_translation(facts)):
                    return True
            return False
        except (OSError, ValueError, TypeError, KeyError):
            return False

    def resolve_programme(self, programme):
        return resolve_identity(programme,self.root)

    def translation_source(self, reference, candidates, language):
        fingerprint=translation_fingerprint(source_track(reference))
        unique={track_fingerprint(source_track(row)):row for row in [reference,*(candidates or [])]
            if source_track(row) and not source_facts(row).get('generated')
            and source_language(row)==source_language(reference)
            and self.ai.permits_translation(source_facts(row))
            and translation_fingerprint(source_track(row))==fingerprint}
        # A started or complete cache wins over an untouched provider alias.
        source=max(unique.values(),key=lambda row:(self.ai.cache_score(source_track(row),language),
                   track_fingerprint(source_track(row)))) if unique else reference
        return source,[source_track(row) for row in unique.values()]

    def with_ai_translation(self, programme, candidates, language, *, reference_page=None,
                            cancelled=lambda:False, priority_time=None, on_progress=None):
        if (language not in TARGET_NAMES or not candidates or not self.ai.enabled or
                not programme.get('searchable') or not programme.get('imdbId') or
                not programme.get('identityEvidence')):
            return candidates
        reference=next((row for row in candidates
            if (source_facts(row).get('imdbId')==programme['imdbId']
                or reference_page is not None and row['page']==reference_page
                and source_facts(row).get('imdbId') is None
                and source_facts(row).get('provider')=='Subtitle Cat')
            and source_track(row) and not source_facts(row).get('generated')
            and (reference_page is None or row['page']==reference_page)),None)
        if (reference is None or reference['tracks'].get(language) and not reference.get('provenance',{}).get(language,{}).get('partial') or
                not self.ai.permits_translation(source_facts(reference))):
            return candidates
        source,aliases=self.translation_source(reference,candidates,language)
        english=source_track(source)
        def candidate(cues):
            translated={**reference,'tracks':{**reference['tracks'],language:
                rebase_translation(english,cues,source_track(reference))},
                'provenance':{**reference.get('provenance',{}),language:{
                    'provider':AI_PROVIDER,'release':f'AI {language} · proofread','generated':True,
                    'referenceFingerprint':track_fingerprint(source_track(reference)),
                    'translatedFrom':source_language(reference),
                    'translationFingerprint':translation_fingerprint(english),'pipeline':PIPELINE,
                    'partial':len(cues)!=len(english)}}}
            return [translated if item is reference else item for item in candidates]
        def progress(cues):
            if on_progress:on_progress(candidate(cues))
        cues=self.ai.translate(programme['title'],english,language,cancelled=cancelled,
                              priority_time=priority_time,on_progress=progress,equivalent_english=aliases,
                              source_language=source_language(reference))
        return candidate(cues) if cues else candidates

    # Compatibility for external diagnostic callers; new production scheduling
    # uses the exact requested language, including Traditional Chinese.
    def with_ai_chinese(self, programme, candidates, language, **options):
        return self.with_ai_translation(programme,candidates,language,**options)

    def identity(self, programme):
        aliases = movie_aliases(programme)
        with sqlite3.connect(self.root/'identities.sqlite3', timeout=15) as db:
            db.execute('CREATE TABLE IF NOT EXISTS aliases(alias TEXT PRIMARY KEY, cache_key TEXT NOT NULL)')
            db.execute('BEGIN IMMEDIATE')
            keys = {r[0] for a in aliases for r in db.execute('SELECT cache_key FROM aliases WHERE alias=?', (a,))}
            if len(keys) > 1: raise ValueError('conflicting_movie_identity_requires_review')
            key = next(iter(keys)) if keys else aliases[0]
            for alias in aliases:
                db.execute('INSERT OR IGNORE INTO aliases VALUES (?,?)', (alias, key))
        return hashlib.sha256(key.encode()).hexdigest()

    @contextlib.contextmanager
    def locked(self, key):
        folder = self.root/key; folder.mkdir(exist_ok=True, mode=0o700)
        with (folder/'lookup.lock').open('a') as lock, (self.root/'blobs.lock').open('a') as blobs:
            fcntl.flock(lock, fcntl.LOCK_EX)
            fcntl.flock(blobs, fcntl.LOCK_SH)
            try: yield folder
            finally: fcntl.flock(lock, fcntl.LOCK_UN)

    @contextlib.contextmanager
    def attempt(self, folder, programme, language):
        # The work lock is owned by this process for the full attempt. If it
        # dies, the next holder resumes the same SQLite row and increments it.
        identity = hashlib.sha256(json.dumps([
            folder.name, programme['subtitleYear'], verified_release_aliases(programme),
            language, RESOURCE_SCHEMA,
        ], separators=(',', ':')).encode()).hexdigest()
        path = self.root / 'discovery-attempts.sqlite3'
        with contextlib.closing(sqlite3.connect(path, timeout=15)) as db:
            with db:
                db.execute("""CREATE TABLE IF NOT EXISTS attempts (
                    identity TEXT PRIMARY KEY, attempts INTEGER NOT NULL,
                    started REAL NOT NULL, finished REAL, outcome TEXT NOT NULL)""")
                db.execute("""INSERT INTO attempts VALUES (?, 1, ?, NULL, 'running')
                    ON CONFLICT(identity) DO UPDATE SET attempts=attempts+1,
                    started=excluded.started, finished=NULL, outcome='running'""",
                    (identity, self.clock()))
            outcome = 'failed'
            try:
                yield
                outcome = 'completed'
            except (DiscoveryDeferred, MemoryError):
                outcome = 'deferred'
                raise
            finally:
                with db:
                    db.execute('UPDATE attempts SET finished=?, outcome=? WHERE identity=?',
                               (self.clock(), outcome, identity))

    def collect(self, *, grace=7 * 86400, file_limit=64, byte_limit=32 * 1024 * 1024):
        """Remove only verified orphan names after observing them unreferenced."""
        report = dict(files=0, bytes=0, reason='completed')
        with (self.root/'blobs.lock').open('a') as lease:
            try:
                fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return dict(report, reason='cache_in_use')
            references = set()
            for number, folder in enumerate(self.root.iterdir()):
                if number >= MAX_SCAN_ENTRIES:
                    return dict(report, reason='index_scan_limit')
                path = folder / 'index.json'
                if not path.is_file():
                    continue
                try:
                    manifest = read_index(path)
                    references.update(record['sha256'] for record in manifest.get('resources', []))
                    references.update(record['sha256'] for edition in manifest.get('editions', [])
                                      for record in edition['tracks'].values())
                    if len(references) > MAX_SCAN_REFERENCES:
                        return dict(report, reason='reference_scan_limit')
                except (OSError, ValueError, TypeError, KeyError):
                    return dict(report, reason='unreadable_index')
            with contextlib.closing(sqlite3.connect(self.root/'blob-retention.sqlite3')) as db, db:
                db.execute('CREATE TABLE IF NOT EXISTS orphans (digest TEXT PRIMARY KEY, since REAL)')
                db.executemany('DELETE FROM orphans WHERE digest=?', ((digest,) for digest in references))
                now = self.clock()
                for number, path in enumerate((self.root/'blobs').iterdir()):
                    if number >= MAX_SCAN_ENTRIES:
                        report['reason'] = 'blob_scan_limit'
                        break
                    if re.fullmatch(r'[a-f0-9]{64}\.srt', path.name) and path.stem not in references:
                        db.execute('INSERT OR IGNORE INTO orphans VALUES (?, ?)', (path.stem, now))
                rows = db.execute('SELECT digest FROM orphans WHERE since<=? ORDER BY since,digest LIMIT ?',
                                  (now - grace, file_limit)).fetchall()
                for (digest,) in rows:
                    path = self.root/'blobs'/(digest+'.srt')
                    if path.is_file() and not path.is_symlink():
                        size = path.stat().st_size
                        if report['bytes'] + size > byte_limit:
                            return dict(report, reason='byte_limit')
                        with path.open('rb') as body:
                            try:
                                fcntl.flock(body, fcntl.LOCK_EX | fcntl.LOCK_NB)
                            except BlockingIOError:
                                continue
                            path.unlink()
                        report['files'] += 1
                        report['bytes'] += size
                    db.execute('DELETE FROM orphans WHERE digest=?', (digest,))
        return report

    def load(self, folder, *, lazy=False):
        try:
            manifest = read_index(folder/'index.json')
            if manifest['schemaVersion'] != 1: raise ValueError('cache_schema')
        except (OSError, ValueError, KeyError): return [], {}
        candidates = []
        for edition in manifest.get('editions', []):
            tracks, provenance = {}, {}
            for language, record in edition['tracks'].items():
                if language not in SOURCE_LANGUAGES or not re.fullmatch(r'[0-9a-f]{64}', record['sha256']): continue
                try:
                    path = self.root/'blobs'/(record['sha256']+'.srt')
                    if not 0 < record['bytes'] <= 2 * 1024 * 1024 or path.stat().st_size != record['bytes']:
                        continue
                    if lazy and manifest.get('resourceSchemaVersion') == RESOURCE_SCHEMA and all(
                            key in record for key in ('trackFingerprint', 'transcriptFingerprint', 'cueCount')):
                        tracks[language] = CachedCues(path, record)
                    else:
                        raw = path.read_bytes()
                        if hashlib.sha256(raw).hexdigest() != record['sha256']:
                            continue
                        tracks[language] = parse_srt(raw)
                    provenance[language] = record['provenance']
                except (OSError, ValueError, UnicodeError): continue
            base = source_language(edition['metadata'])
            if base not in tracks: continue
            tracks = {lang: cues for lang, cues in tracks.items()
                      if isinstance(cues, CachedCues) and isinstance(tracks[base], CachedCues)
                      or timing_evidence(tracks[base], cues, provenance.get(base), provenance.get(lang))}
            candidates.append({**edition['metadata'], 'tracks': tracks,
                               'provenance': {lang:provenance[lang] for lang in tracks}, 'cacheHit': True})
        return candidates, manifest.get('searches', {})

    def persist_blob(self, digest, raw):
        path = self.root / 'blobs' / (digest + '.srt')
        try:
            with path.open('rb') as stream:
                if stream.read(len(raw) + 1) == raw:
                    return
        except FileNotFoundError:
            pass
        atomic(path, raw)

    def resource_records(self, folder):
        try:return read_index(folder/'index.json').get('resources',[])
        except (OSError,ValueError):return []

    def resource_bytes(self, record, root):
        try:
            url=urlsplit(record['url']);language=record['language'];sha=record['sha256']
            if (language not in (*SOURCE_LANGUAGES, 'zh') or url.scheme!='https' or url.username
                    or url.port not in (None,443) or url.hostname not in ('www.subtitlecat.com','dl.subdl.com','subs5.strem.io')
                    or not re.fullmatch(r'[0-9a-f]{64}',sha)):
                return None
            raw=(Path(root)/(sha+'.srt')).read_bytes()
            if not 0<len(raw)<=2*1024*1024 or len(raw)!=record['bytes'] or hashlib.sha256(raw).hexdigest()!=sha:return None
            parse_srt(raw)
            return raw
        except (OSError,ValueError,KeyError,UnicodeError,TypeError):return None

    def hydrate_resources(self, folder, download_root):
        for record in self.resource_records(folder):
            raw=self.resource_bytes(record,self.root/'blobs')
            if raw is None:continue
            destination=Path(download_root);destination.mkdir(parents=True,exist_ok=True)
            write_workspace(destination/(record['sha256']+'.srt'), raw, atomic)
            write_workspace(resource_path(destination,record['url'],record['language']),
                            json.dumps(record,ensure_ascii=False).encode(), atomic)

    def preserve_resources(self, folder, download_root):
        records={(r['url'],r['language']):r for r in self.resource_records(folder)
                 if self.resource_bytes(r,self.root/'blobs') is not None}
        for path in Path(download_root).glob('subtitle-resource-*.json'):
            try:source=json.loads(path.read_text())
            except (OSError,ValueError):continue
            raw=self.resource_bytes(source,download_root)
            if raw is None:continue
            record = {key: source[key] for key in (
                'provider', 'url', 'language', 'label', 'sha256', 'bytes', 'cueCount',
                'archiveSha256', 'imdbId', 'identityLookup', 'aiIdentityReviewed') if key in source}
            record['actualLanguage'] = chinese_script(parse_srt(raw), source['language'])
            self.persist_blob(record['sha256'], raw)
            records[(record['url'],record['language'])]=record
        return list(records.values())

    @staticmethod
    def provider_outcomes(download_root):
        try:
            audit = json.loads((Path(download_root)/PROVIDER_AUDIT).read_text())
            return audit.get('providerOutcomes', [])
        except (OSError, ValueError):
            return []

    @staticmethod
    def provider_state(previous, outcomes, errors, language, now):
        states = {provider: dict(languages) for provider, languages in previous.items()}
        for result in outcomes:
            provider = result.get('provider')
            outcome = result.get('outcome')
            if not isinstance(provider, str) or outcome == 'skipped':
                continue
            variants = result.get('acceptedVariantCounts', {}).get(language, 0)
            if outcome in ('partial', 'unavailable'):
                # Adapter errors below carry the exact affected language.
                continue
            ttl = RETRY_TTL if variants else NEGATIVE_TTL
            states.setdefault(provider, {})[language] = dict(
                checkedAt=now, retryAt=now + ttl, reason='found' if variants else 'no_matching_resource')
        for failure in errors:
            provider = failure.get('provider')
            affected = failure.get('language') or language
            if isinstance(provider, str) and affected in LANGUAGES:
                fact = dict(checkedAt=now, retryAt=now + RETRY_TTL, reason='provider_failure')
                states.setdefault(provider, {})[affected] = fact
        return states

    @staticmethod
    def workspace_errors(download_root):
        try:
            return json.loads((Path(download_root)/'provider-errors.json').read_text())
        except (OSError, ValueError):
            return []

    def store(self, folder, programme, candidates, download_root, *, searched=False, requested_language='en',
              preserve_searches=None):
        editions = []
        admitted = []
        for candidate in candidates:
            base = source_language(candidate)
            if base not in candidate['tracks']: continue
            records = {}
            verified_tracks = {}
            for language, cues in candidate['tracks'].items():
                facts = candidate.get('provenance', {}).get(language, {})
                evidence=timing_evidence(candidate['tracks'][base],cues,candidate.get('provenance',{}).get(base),facts)
                if language not in SOURCE_LANGUAGES or not evidence: continue
                facts={**facts,'timingEvidence':evidence}
                raw = srt_bytes(cues)
                original = facts.get('sha256', '')
                if re.fullmatch(r'[0-9a-f]{64}', original):
                    file = Path(download_root)/(original+'.srt')
                    if file.exists():
                        downloaded = file.read_bytes()
                        if hashlib.sha256(downloaded).hexdigest() == original and parse_srt(downloaded) == cues:
                            raw = downloaded
                parse_srt(raw)
                digest = hashlib.sha256(raw).hexdigest()
                self.persist_blob(digest, raw)
                records[language] = dict(sha256=digest, bytes=len(raw), provenance=facts, cueCount=len(cues),
                                         trackFingerprint=track_fingerprint(cues),
                                         transcriptFingerprint=transcript_fingerprint(cues))
                verified_tracks[language] = cues
            metadata = {k:candidate[k] for k in ('page','label','searchUrl','rejectedClockGridLanguages','sourceLanguage') if k in candidate}
            signature = {language: track_fingerprint(cues) for language, cues in verified_tracks.items()}
            edition = hashlib.sha256(json.dumps([candidate['page'], signature], sort_keys=True).encode()).hexdigest()
            editions.append(dict(id=edition, metadata=metadata, tracks=records))
            admitted.append({'tracks': verified_tracks})
        resources=self.preserve_resources(folder,download_root)
        paired={record['sha256'] for e in editions if 'en' in e['tracks'] for record in e['tracks'].values()}
        for resource in resources:resource['pairedWithEnglish']=resource['sha256'] in paired
        available = variant_counts(admitted)
        outcomes = self.provider_outcomes(download_root)
        provider_errors = self.workspace_errors(download_root)
        try:
            previous = read_index(folder/'index.json').get('providerSearches', {})
        except (OSError, ValueError):
            previous = {}
        pending = {resource.get('actualLanguage', resource['language'])
                   for resource in resources if not resource['pairedWithEnglish']}
        if None in pending or 'zh' in pending:
            pending.update(('zh-CN', 'zh-TW'))
        identity_pending = any(row.get('outcome') == 'identity_pending'
                               or row.get('reason') == 'verified_imdb_required'
                               for row in outcomes)
        # A targeted original retry did not search the other languages.
        # Preserve their exact ages and leave unsearched languages absent.
        searches = dict(preserve_searches or {})
        now = self.clock()
        provider_searches = self.provider_state(
            previous, outcomes, provider_errors, requested_language, now)
        for language in LANGUAGES:
            if preserve_searches is not None and language != requested_language:
                continue
            variants = available.get(language, 0)
            if any(state.get('reason') == 'provider_failure' and state['retryAt'] > now
                   for states in provider_searches.values() if (state := states.get(language))):
                outcome = 'temporarily_unavailable'
            elif variants:
                outcome = 'cached'
            elif language in pending:
                outcome = 'timing_pending'
            elif identity_pending:
                outcome = 'identity_pending'
            else:
                outcome = 'not_found_this_search'
            searches[language] = dict(checkedAt=self.clock(), outcome=outcome, variantCount=variants)
        write_index(folder/'index.json', dict(schemaVersion=1,
            lookupAliases=list(verified_release_aliases(programme)),
            resourceSchemaVersion=RESOURCE_SCHEMA if searched else 3, identity=movie_aliases(programme),
            title=programme['title'], year=programme['year'], subtitleYear=programme.get('subtitleYear',programme['year']),
            editions=editions, resources=resources, searches=searches, providerOutcomes=outcomes, providerSearches=provider_searches))

    def import_existing(self, programme, folder):
        for root in self.legacy_roots:
            for path in root.glob('**/subtitles/discovery.json'):
                try:
                    if path.stat().st_size > 32*1024*1024: continue
                    decisions = path.parent.parent/'decisions.jsonl'
                    with decisions.open('rb') as stream:
                        stream.seek(max(0, decisions.stat().st_size-65536))
                        lines = stream.read().splitlines()
                    observed = None
                    for line in reversed(lines[-10:]):
                        try: observed=json.loads(line);break
                        except ValueError: continue
                    if not observed or observed.get('program') != programme.get('movieId'): continue
                    candidates = json.loads(path.read_text())
                    candidates = [c for c in candidates if matches_movie_title(c.get('label',''), programme['title'], programme['year'])]
                    if not candidates: continue
                    self.store(folder, programme, candidates, path.parent)
                    return True
                except (OSError, ValueError, KeyError, TypeError): continue
        return False

    def discover_for_service(self, programme, **options):
        # A verified cached edition must be visible while provider discovery
        # is still running.  Waiting for a cold worker here made a warm
        # subtitle cache look empty to the client.
        requested_language = options.get('requested_language', 'en')
        if not options.get('refresh') and not options.get('recover_original'):
            cached = self._admitted_service_cache(programme)
            if cached and any(row.get('tracks', {}).get(requested_language)
                              for row in cached):
                return cached
        if not _PROVIDER_PROCESSES.acquire(blocking=False):
            raise DiscoveryDeferred('subtitle_provider_process_capacity')
        try:
            def lookup(params):
                ensure_discovery_headroom()
                request = json.dumps(dict(root=str(self.root), legacyRoots=[str(p) for p in self.legacy_roots],
                                          programme=programme, options=params))
                # Share a single glibc arena within the existing worker limit.
                env = {**os.environ, 'MALLOC_ARENA_MAX': '1'} if sys.platform == 'linux' else None
                try:
                    return subprocess.run(
                        [sys.executable, str(Path(__file__).with_name('discovery_worker.py'))],
                        input=request, text=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                        env=env, timeout=180, check=False,
                    )
                except subprocess.TimeoutExpired:
                    raise DiscoveryDeferred('subtitle_provider_process_timeout') from None
            result = lookup(options)
            # A combined search can exhaust memory downloading or parsing before committing
            # any editions. Retry only the bound original in a fresh worker.
            if (result.returncode in (83, 84)
                    and not options.get('refresh') and not options.get('recover_original')
                    and programme.get('identityEvidence') and not programme.get('contextKind')
                    and re.fullmatch(r'tt[0-9]{7,10}', str(programme.get('imdbId', '')))):
                fallback = lookup(dict(requested_language='en', recover_original=True))
                check_worker_status(fallback.returncode)
                admitted = self._admitted_service_cache(programme)
                if any(row.get('tracks', {}).get('en') for row in admitted):
                    return admitted
            check_worker_status(result.returncode)
            programme = resolve_identity(programme, self.root)
            return self._admitted_service_cache(programme)
        finally:
            _PROVIDER_PROCESSES.release()

    def _admitted_service_cache(self, programme):
        """Load only cache editions that pass the normal programme identity gate."""
        try:
            programme = resolve_identity(programme, self.root)
            aliases = verified_release_aliases(programme)
            with self.locked(self.identity(programme)) as folder:
                cached, _ = self.load(folder, lazy=True)
                manifest = read_index(folder/'index.json')
                lookup_year = programme['year']
                if manifest.get('subtitleYear', programme['year']) != programme['year']:
                    verified_year = release_year(programme, self.root)
                    if verified_year is not None:
                        lookup_year = verified_year
                def same_film(candidate):
                    label = candidate.get('label', '')
                    facts = source_facts(candidate)
                    source_imdb = facts.get('imdbId')
                    if source_imdb is not None and programme.get('imdbId') not in (None, source_imdb):
                        return False
                    return (matches_official_year(programme, label, source_imdb) or
                            any(release_matches(programme, source_imdb, label, name, lookup_year)
                                for name in (programme['title'], *aliases)) or
                            bool(source_imdb and source_imdb == programme.get('imdbId') and
                                 (facts.get('aiIdentityReviewed') is True or any(
                                     title_norm(label) == title_norm(name) for name in aliases))) or
                            bool(source_imdb and source_imdb == programme.get('imdbId') and
                                 title_norm(label) == title_norm(programme['title'])))
                return [row for row in cached if same_film(row)]
        except (OSError, ValueError, KeyError, TypeError):
            return []

    def get_or_discover_for_playback(self, programme, download_root, discover, **options):
        return self.get_or_discover(programme, download_root, discover, lazy=True, **options)

    def get_or_discover(self, programme, download_root, discover, *, requested_language='en', refresh=False, lazy=False, recover_original=False):
        if requested_language not in LANGUAGES: raise ValueError('unsupported_language')
        programme=resolve_identity(programme,self.root)
        release_aliases = verified_release_aliases(programme)
        with self.locked(self.identity(programme)) as folder:
            cached, searches = self.load(folder, lazy=lazy)
            try:
                manifest=read_index(folder/'index.json')
                resource_schema=manifest.get('resourceSchemaVersion',0)
                if programme.get('imdbId') and 'imdb:'+programme['imdbId'] not in manifest.get('identity',[]):resource_schema=0
            except (OSError,ValueError):resource_schema=0;manifest={}
            if manifest.get('lookupAliases',[])!=list(release_aliases):searches={}
            if resource_schema < RESOURCE_SCHEMA:
                searches = {key: result for key, result in searches.items()
                            if result.get('outcome') == 'temporarily_unavailable'}
            if not cached and not searches and self.import_existing(programme, folder):
                cached, searches = self.load(folder, lazy=lazy)
                # An observed legacy edition is immediately usable once. The
                # next request upgrades its old, non-exhaustive search record.
                if not refresh and any(requested_language in row['tracks'] for row in cached):
                    return cached
            lookup_year=programme['year']
            if not cached or manifest.get('subtitleYear',programme['year'])!=programme['year']:
                verified_year=release_year(programme,self.root)
                if verified_year is not None:lookup_year=verified_year
                if lookup_year!=manifest.get('subtitleYear',programme['year']):searches={}
            programme={**programme,'subtitleYear':lookup_year}
            def same_film(candidate):
                label = candidate.get('label', '')
                facts = source_facts(candidate)
                source_imdb = facts.get('imdbId')
                if source_imdb is not None and programme.get('imdbId') not in (None, source_imdb):
                    return False
                return (matches_official_year(programme, label, source_imdb) or
                        any(release_matches(programme, source_imdb, label, name, lookup_year) for name in
                            (programme['title'],*release_aliases)) or
                        bool(source_imdb and source_imdb == programme.get('imdbId') and
                             (facts.get('aiIdentityReviewed') is True or any(
                                 title_norm(label)==title_norm(name) for name in release_aliases))) or
                        bool(source_imdb and source_imdb == programme.get('imdbId')
                             and title_norm(label) == title_norm(programme['title'])))
            admitted = [candidate for candidate in cached if same_film(candidate)]
            if len(admitted) != len(cached):
                # Old prefix matches must neither poison this IMDb identity nor
                # retain their negative language-search TTL after rejection.
                cached, searches = admitted, {}
            languages = {lang for candidate in cached for lang in candidate['tracks']}
            attempted = searches.get(requested_language, {})
            age = self.clock()-attempted.get('checkedAt', 0)
            outcome = attempted.get('outcome')
            fresh_miss = outcome in ('not_found_this_search', 'timing_pending', 'identity_pending') and age < NEGATIVE_TTL
            recent_error = outcome == 'temporarily_unavailable' and age < RETRY_TTL
            if recent_error:
                if cached: return cached
                raise RuntimeError('subtitle_provider_temporarily_unavailable')
            if refresh and resource_schema >= RESOURCE_SCHEMA and outcome and age < RETRY_TTL:
                return cached
            if recover_original:
                from subtitle_stremio import PROVIDER as original
                # A native download requires an independently bound original.
                # Never refresh all adapters or spend review credits for this.
                if refresh or requested_language != 'en' or discover is not catalog_discover:
                    return cached
                states = manifest.get('providerSearches', {}).get(original, {})
                if any(state.get('retryAt', 0) > self.clock() for state in states.values()):
                    return cached
            if not recover_original and not refresh and cached and resource_schema >= RESOURCE_SCHEMA and (
                    (requested_language in languages and outcome != 'temporarily_unavailable') or fresh_miss):
                return cached
            if not refresh and not cached and fresh_miss: return []
            try:
                with self.attempt(folder, programme, requested_language):
                    self.hydrate_resources(folder,download_root)
                    try:
                        options = dict(requested_language=requested_language,imdb_id=programme.get('imdbId'))
                        if (discover is catalog_discover and resource_schema == RESOURCE_SCHEMA
                                and manifest.get('lookupAliases', []) == list(release_aliases)
                                and manifest.get('subtitleYear') == lookup_year):
                            now = self.clock()
                            options['skip_providers'] = {
                                provider for provider, states in manifest.get('providerSearches', {}).items()
                                if (state := states.get(requested_language))
                                and state.get('retryAt', 0) > now
                                and (not refresh or state.get('reason') == 'provider_failure')
                            }
                        if recover_original:
                            from subtitle_catalog import SUBTITLECAT
                            from subtitle_subdl import PROVIDER as subdl
                            options.setdefault('skip_providers', set()).update((SUBTITLECAT, subdl))
                        hints = discovery_aliases(programme, release_aliases)
                        if hints: options['aliases'] = hints
                        if not recover_original and self.ai.enabled and programme.get('searchable') and programme.get('identityEvidence'):
                            options['reviewer'] = self.ai.review
                        found = discover(programme['title'],lookup_year,download_root,**options)
                        if hints != release_aliases:
                            found = [row for row in found if same_film(row)]
                    except (DiscoveryDeferred, MemoryError):
                        raise
                    except Exception:
                        try: manifest = read_index(folder/'index.json')
                        except (OSError, ValueError): manifest = dict(schemaVersion=1, identity=movie_aliases(programme), title=programme['title'], year=programme['year'], editions=[], searches={})
                        manifest['resources']=self.preserve_resources(folder,download_root)
                        for resource in manifest['resources']:resource.setdefault('pairedWithEnglish',False)
                        manifest.setdefault('searches', {})[requested_language] = dict(checkedAt=self.clock(), outcome='temporarily_unavailable')
                        outcomes = self.provider_outcomes(download_root)
                        if outcomes:
                            manifest['providerOutcomes'] = outcomes
                        manifest['providerSearches'] = self.provider_state(
                            manifest.get('providerSearches', {}), outcomes,
                            self.workspace_errors(download_root), requested_language, self.clock())
                        write_index(folder/'index.json', manifest)
                        raise
                    # Retain previously valid languages/editions if a later provider
                    # search temporarily omits them. Different English grids stay separate.
                    values = sorted(merge_editions([*cached, *found]),
                        key=lambda c: 0 if source_facts(c).get('provider')=='OpenSubtitles via Stremio' else 1)
                    values = prioritize_originals(values)
                    self.store(folder, programme, values, download_root, searched=True,
                               requested_language=requested_language,
                               preserve_searches=searches if recover_original else None)
                    return self.load(folder, lazy=True)[0] if lazy else values
            except (DiscoveryDeferred, MemoryError):
                raise
            except Exception:
                if cached:
                    return cached
                raise
