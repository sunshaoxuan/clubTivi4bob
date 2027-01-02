"""Permission-gated programme storage and two-node verified atomic publication.

No grants or mappings are installed implicitly. Existing diagnostic sources
remain unapproved. Fixture publication tests never write to production data.
"""
from datetime import datetime, timezone
import gzip
from collections import Counter
from contextlib import nullcontext
import hashlib
import json
import os
from pathlib import Path
import re
import time

from epg_discovery import fingerprint
from epg_ingest import EpgError, parse_xmltv, fetch
from publish_channel_catalog import _atomic_write
from source_registry import validate_public_url
from epg_route_binding import validate_scope, public_identity
from internal_epg_auth import ReadAuthHandler
from epg_ingest import NoRedirect
from process_channel_inventory import _HTTPHandler, _HTTPSHandler
from urllib.request import build_opener, ProxyHandler
from snapshot_retention import mark_activated
from epg_programme_pack import channel_list, encode, pack_path, prune_packs, write_pack

NODES = ('https://bobtv.briconbric.com', 'https://cndrp.com/bobtv')
# Released clients reject any row more than 48 hours old at import time.
# Leave time for the immutable snapshot to be downloaded after publication.
PUBLIC_HISTORY_SECONDS = 47 * 3600
# Limits of the complete snapshot, enforced by every released client. Clients that
# read single channels are not bound by them, so a guide that outgrows them is
# shortened in the snapshot only and publication goes on.
SNAPSHOT_PROGRAMMES = 200000
SNAPSHOT_DECODED = 32 * 1024 * 1024
SNAPSHOT_COMPRESSED = 8 * 1024 * 1024
# Days ahead and seconds back, tried in this order.
SNAPSHOT_WINDOWS = (*((days, PUBLIC_HISTORY_SECONDS) for days in (14, 7, 5, 4, 3, 2, 1)),
                    (1, 86400), (1, 6 * 3600), (1, 0))
MAX_PROGRAMMES = 1000000
# Schedules from general public guides, matched by exact station name.
PUBLIC_GUIDE_POLICY = 'public_guide_exact_name_v1'


# What clients read of a programme's origin. The full record, up to two kilobytes for
# every programme, stays in the database; a TV box should not have to load it.
PUBLISHED_PROVENANCE = ('dataLicense', 'dataLicenseEvidenceUrl', 'sourceEventId', 'movieId', 'episodeId',
                        'episodeLabel', 'seasonId', 'marketCode', 'serviceId')


def _provenance(mapping):
    evidence = json.loads(mapping['evidence'])
    return evidence, {'sourceUrl': mapping['source_url'], 'dataLicense': mapping['data_license'],
        'dataLicenseEvidenceUrl': mapping['evidence_url'], 'mappingEvidence': evidence,
        'confidence': mapping['confidence'], 'originalChannelNames': json.loads(mapping['names_json'])}


def published_provenance(mapping):
    """What every published programme states about its approval: a digest, and the licence if it has one."""
    evidence, full = _provenance(mapping)
    result = {'approval': fingerprint(full)[:16]}
    if evidence.get('automaticAdmission') != PUBLIC_GUIDE_POLICY:
        result.update(dataLicense=full['dataLicense'], dataLicenseEvidenceUrl=full['dataLicenseEvidenceUrl'])
    return result


def expected_provenance(mapping):
    """What every stored programme must state about the approval it came from.

    Public guides cover hundreds of channels, so their rows carry the source and a
    digest of the approval instead of repeating it in full.
    """
    evidence, full = _provenance(mapping)
    if evidence.get('automaticAdmission') == PUBLIC_GUIDE_POLICY:
        return {'sourceUrl': full['sourceUrl'], 'approval': fingerprint(full)[:16]}
    return full


def _reviewed_route_scope(channel_id, evidence):
    if 'routeScope' not in evidence:
        return None
    if evidence.get('routeScopeExplicitlyReviewed') is not True:
        raise EpgError('epg_route_review_required')
    from catalog_inventory import DATA
    from epg_discovery import catalog_index
    channel = catalog_index(DATA).get(channel_id)
    if channel is None:
        raise EpgError('epg_route_identity_drift')
    return validate_scope(evidence['routeScope'], channel)


def migrate(conn):
    conn.executescript('''
      CREATE TABLE IF NOT EXISTS epg_data_grants (
        source_id TEXT PRIMARY KEY, source_url TEXT NOT NULL,
        evidence_url TEXT NOT NULL, data_license TEXT NOT NULL,
        approved_at INTEGER NOT NULL, revoked INTEGER NOT NULL DEFAULT 0);
      CREATE TABLE IF NOT EXISTS epg_data_attributions (
        source_id TEXT PRIMARY KEY, metadata TEXT NOT NULL,
        approved_at INTEGER NOT NULL);
      CREATE TABLE IF NOT EXISTS epg_mapping_approvals (
        channel_id TEXT PRIMARY KEY, catalog_identity_hash TEXT NOT NULL,
        source_id TEXT NOT NULL, original_id TEXT NOT NULL,
        source_identity_hash TEXT NOT NULL, confidence REAL NOT NULL,
        evidence TEXT NOT NULL, approved_at INTEGER NOT NULL,
        locked INTEGER NOT NULL, revoked INTEGER NOT NULL DEFAULT 0);
      CREATE TABLE IF NOT EXISTS epg_programmes (
        channel_id TEXT NOT NULL, source_id TEXT NOT NULL, original_id TEXT NOT NULL,
        starts INTEGER NOT NULL, stops INTEGER NOT NULL, title TEXT NOT NULL,
        provenance TEXT NOT NULL,
        PRIMARY KEY(channel_id,source_id,original_id,starts,stops,title));
      CREATE TABLE IF NOT EXISTS epg_schedule_state (
        channel_id TEXT PRIMARY KEY, content_hash TEXT,
        last_success INTEGER, last_checked INTEGER, last_failure INTEGER,
        last_error TEXT, coverage_start INTEGER, coverage_end INTEGER);
      CREATE TABLE IF NOT EXISTS epg_programme_audit (
        id INTEGER PRIMARY KEY, channel_id TEXT NOT NULL, checked_at INTEGER NOT NULL,
        state TEXT NOT NULL, content_hash TEXT, reason TEXT);
      CREATE TABLE IF NOT EXISTS epg_publication_audit (
        id INTEGER PRIMARY KEY, checked_at INTEGER NOT NULL,
        version TEXT NOT NULL, sha256 TEXT NOT NULL, node_evidence TEXT NOT NULL);
      CREATE TABLE IF NOT EXISTS epg_source_payloads (
        source_id TEXT PRIMARY KEY, sha256 TEXT NOT NULL, fetched_at INTEGER NOT NULL,
        cached_at INTEGER NOT NULL, file_name TEXT NOT NULL);
      CREATE TABLE IF NOT EXISTS epg_ingestion_jobs (
        channel_id TEXT PRIMARY KEY, input_hash TEXT NOT NULL, state TEXT NOT NULL,
        attempts INTEGER NOT NULL DEFAULT 0, next_retry INTEGER NOT NULL DEFAULT 0,
        checked_at INTEGER NOT NULL, last_error TEXT);
      CREATE TABLE IF NOT EXISTS epg_publication_manifests (
        audit_id INTEGER PRIMARY KEY, manifest TEXT NOT NULL);
      CREATE TABLE IF NOT EXISTS epg_publication_state (
        id INTEGER PRIMARY KEY CHECK(id=1), audit_id INTEGER NOT NULL);
    ''')
    _migrate_publication_revision(conn)


def _migrate_publication_revision(conn):
    # Queue leases, search receipts and runtime checkpoints change continuously.
    # Only inputs to publication invalidate its optimistic preflight.
    conn.executescript("CREATE TABLE IF NOT EXISTS epg_content_revision(id INTEGER PRIMARY KEY CHECK(id=1),revision INTEGER NOT NULL);"
                       "INSERT OR IGNORE INTO epg_content_revision VALUES(1,0);")
    inputs = {'epg_programmes': None, 'epg_data_grants': None,
        'epg_mapping_approvals': None, 'epg_data_attributions': None,
        'source_identities': None, 'source_identity_context': None,
        'probe_audit': None, 'source_health': ['id', 'url', 'configuration'],
        'discovery_jobs': ['channel_id', 'identity_hash', 'payload', 'active']}
    for table, columns in inputs.items():
        schema = conn.execute('PRAGMA table_info('+table+')').fetchall()
        if not schema:
            continue
        columns = columns or [r[1] for r in schema]
        changed = ' OR '.join('old."'+c+'" IS NOT new."'+c+'"' for c in columns)
        for event in ('INSERT', 'UPDATE', 'DELETE'):
            condition = ' WHEN '+changed if event == 'UPDATE' else ''
            conn.execute('CREATE TRIGGER IF NOT EXISTS content_revision_'+table+'_'+event.lower()+
                ' AFTER '+event+' ON '+table+condition+
                ' BEGIN UPDATE epg_content_revision SET revision=revision+1 WHERE id=1; END')
    conn.commit()


def _validate_data_attribution(configuration, data_license, attribution):
    if configuration.get('format') == 'taipei-monthly-csv' and data_license != 'Open Government Data License 1.0':
        raise EpgError('taipei_data_license_mismatch')
    if configuration.get('format') == 'tvmaze-json' and data_license != 'CC BY-SA 4.0':
        raise EpgError('tvmaze_data_license_mismatch')
    credit_policies = {
        'CC BY-SA 4.0': ('https://creativecommons.org/licenses/by-sa/4.0/', True),
        'Open Government Data License 1.0': ('https://data.gov.tw/license', False),
    }
    if data_license in credit_policies:
        license_url, share_alike = credit_policies[data_license]
        required = {'sourceLabel', 'attributionUrl', 'licenseUrl', 'modificationNotice', 'shareAlikeRequired'}
        if (not isinstance(attribution, dict) or set(attribution) != required
                or attribution['shareAlikeRequired'] is not share_alike
                or attribution['licenseUrl'] != license_url
                or any(not isinstance(attribution[key], str) or not 1 <= len(attribution[key].strip()) <= 512
                    for key in ('sourceLabel', 'modificationNotice'))):
            raise EpgError('source_attribution_required')
        validate_public_url(attribution['attributionUrl'])
        if configuration.get('format') == 'tvmaze-json' and (attribution['sourceLabel'] != 'TVmaze'
                or attribution['attributionUrl'] != 'https://www.tvmaze.com/'):
            raise EpgError('tvmaze_attribution_mismatch')
    elif attribution is not None:
        raise EpgError('unsupported_attribution_license')


def reviewed_data_use(conn, source_id):
    """Read-only current data-rights evidence, never a channel mapping approval."""
    tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if not {'epg_data_grants', 'epg_data_attributions'} <= tables:
        return None
    row = conn.execute('''SELECT g.*,h.url,h.configuration,a.metadata FROM epg_data_grants g
      JOIN source_health h ON h.id=g.source_id
      LEFT JOIN epg_data_attributions a ON a.source_id=g.source_id
      WHERE g.source_id=? AND g.revoked=0''', (source_id,)).fetchone()
    if not row or row['source_url'] != row['url']:
        return None
    try:
        if not isinstance(row['data_license'], str) or not row['data_license'].strip():
            return None
        validate_public_url(row['source_url'])
        validate_public_url(row['evidence_url'])
        configuration = json.loads(row['configuration'])
        attribution = json.loads(row['metadata']) if row['metadata'] is not None else None
        if not isinstance(configuration, dict):
            return None
        _validate_data_attribution(configuration, row['data_license'], attribution)
    except (EpgError, ValueError, TypeError, KeyError):
        return None
    return {'dataLicense': row['data_license'], 'dataLicenseEvidenceUrl': row['evidence_url'],
        'reviewFingerprint': fingerprint([row['source_url'], row['evidence_url'],
            row['data_license'], row['approved_at'], attribution])}


def approve_data_use(conn, source_id, *, source_url, evidence_url, data_license,
                     programme_data_permission=False, attribution=None, now=None, in_transaction=False):
    """Trusted administrator entry point; a code license alone is insufficient."""
    if programme_data_permission is not True or not isinstance(data_license, str) or not data_license.strip():
        raise EpgError('programme_data_permission_required')
    validate_public_url(source_url)
    validate_public_url(evidence_url)
    row = conn.execute('SELECT url,configuration FROM source_health WHERE id=?', (source_id,)).fetchone()
    if not row or row['url'] != source_url:
        raise EpgError('source_url_mismatch')
    _validate_data_attribution(json.loads(row['configuration']), data_license, attribution)
    approved_at = int(time.time() if now is None else now)
    with (nullcontext() if in_transaction else conn):
        conn.execute('INSERT OR REPLACE INTO epg_data_grants VALUES(?,?,?,?,?,0)',
            (source_id, source_url, evidence_url, data_license, approved_at))
        conn.execute('DELETE FROM epg_data_attributions WHERE source_id=?', (source_id,))
        if attribution:
            conn.execute('INSERT INTO epg_data_attributions VALUES(?,?,?)',
                (source_id, json.dumps(attribution, sort_keys=True), approved_at))


def _source_context(row):
    try:
        context = json.loads(row['context_json'] or '{}')
    except (TypeError, ValueError):
        raise EpgError('invalid_source_identity_context') from None
    if not isinstance(context, dict):
        raise EpgError('invalid_source_identity_context')
    return context


def source_identity(row):
    identity = [row['original_id'], json.loads(row['names_json'])]
    context = _source_context(row)
    # Preserve existing XML identity hashes when there is no structured context.
    # A network, country, region or timezone change invalidates a prior review.
    return fingerprint(identity + ([context] if context else []))


def approve_mapping(conn, channel_id, source_id, original_id, *, evidence,
                    confidence=1.0, locked=True, now=None, in_transaction=False):
    """Explicit context review, with immutable identity fingerprints and locks."""
    job = conn.execute('SELECT * FROM discovery_jobs WHERE channel_id=? AND active=1', (channel_id,)).fetchone()
    source = conn.execute('''SELECT i.*,c.context_json FROM source_identities i
      LEFT JOIN source_identity_context c ON c.source_id=i.source_id AND c.original_id=i.original_id
      WHERE i.source_id=? AND i.original_id=?''',
        (source_id, original_id)).fetchone()
    if not job or not source or not isinstance(evidence, dict):
        raise EpgError('identity_review_required')
    channel = json.loads(job['payload'])
    required = {'evidenceUrl', 'countryCode', 'regionCode', 'sourceCountryCode', 'sourceRegionCode', 'sameChannelAndDelayVersion'}
    if not required <= evidence.keys() or evidence['sameChannelAndDelayVersion'] is not True:
        raise EpgError('identity_context_unverified')
    validate_public_url(evidence['evidenceUrl'])
    if not channel.get('countryCode') or evidence['countryCode'] != channel['countryCode'] or evidence['regionCode'] != channel.get('regionCode'):
        raise EpgError('catalog_context_mismatch')
    if evidence['sourceCountryCode'] != evidence['countryCode'] or evidence['sourceRegionCode'] != evidence['regionCode']:
        raise EpgError('source_context_mismatch')
    context = _source_context(source)
    if ((context.get('countryCode') and context['countryCode'] != evidence['sourceCountryCode'])
            or ('regionCode' in context and context['regionCode'] != evidence['sourceRegionCode'])):
        raise EpgError('source_context_mismatch')
    if type(confidence) not in (int, float) or not 0.95 <= confidence <= 1:
        raise EpgError('identity_confidence_required')
    previous = conn.execute('SELECT * FROM epg_mapping_approvals WHERE channel_id=?', (channel_id,)).fetchone()
    scope = _reviewed_route_scope(channel_id, evidence)
    if previous and previous['locked'] and json.loads(previous['evidence']).get('routeScope') != scope:
        raise EpgError('mapping_locked')
    identity_hash = source_identity(source)
    if previous and previous['locked'] and (previous['source_id'], previous['original_id'], previous['catalog_identity_hash'], previous['source_identity_hash']) != (source_id, original_id, job['identity_hash'], identity_hash):
        raise EpgError('mapping_locked')
    with (nullcontext() if in_transaction else conn):
        conn.execute('INSERT OR REPLACE INTO epg_mapping_approvals VALUES(?,?,?,?,?,?,?,?,?,0)',
            (channel_id, job['identity_hash'], source_id, original_id, identity_hash, confidence,
             json.dumps(evidence, sort_keys=True), int(time.time() if now is None else now), int(locked)))


def _approved(conn, channel_id):
    row = conn.execute('''SELECT a.*,j.identity_hash,j.payload,i.names_json,i.original_id AS checked_original_id,
      g.source_url,g.evidence_url,g.data_license,c.context_json FROM epg_mapping_approvals a
      JOIN discovery_jobs j ON j.channel_id=a.channel_id AND j.active=1
      JOIN source_identities i ON i.source_id=a.source_id AND i.original_id=a.original_id
      LEFT JOIN source_identity_context c ON c.source_id=i.source_id AND c.original_id=i.original_id
      JOIN epg_data_grants g ON g.source_id=a.source_id AND g.revoked=0
      WHERE a.channel_id=? AND a.revoked=0''', (channel_id,)).fetchone()
    if not row:
        raise EpgError('approved_mapping_and_data_grant_required')
    if json.loads(row['evidence']).get('automaticAdmission') == 'first_party_xmltv_cc0_v1':
        last_proof = conn.execute("""SELECT error_code FROM probe_audit WHERE source_id=?
            AND (state='healthy' OR error_code='automatic_source_proof_changed')
            ORDER BY id DESC LIMIT 1""", (row['source_id'],)).fetchone()
        if not last_proof or last_proof[0]:
            raise EpgError('current_data_use_review_required')
    if row['catalog_identity_hash'] != row['identity_hash'] or row['source_identity_hash'] != source_identity(row):
        raise EpgError('mapping_identity_drift')
    if row['data_license'] in ('CC BY-SA 4.0', 'Open Government Data License 1.0') and not conn.execute(
            'SELECT 1 FROM epg_data_attributions WHERE source_id=?', (row['source_id'],)).fetchone():
        raise EpgError('source_attribution_required')
    # An existing approval row is insufficient after source URL, licence,
    # permission evidence or attribution has changed or become invalid.
    # Reuse the same current-rights validator as discovery and coverage before
    # any raw cache handoff, programme ingestion or new public snapshot.
    if reviewed_data_use(conn, row['source_id']) is None:
        raise EpgError('current_data_use_review_required')
    _reviewed_route_scope(channel_id, json.loads(row['evidence']))
    context = _source_context(row)
    if context.get('provider') == 'rakuten-tv':
        from epg_rakuten import verify_current_catalogue_route
        verify_current_catalogue_route(channel_id, context, json.loads(row['evidence']))
    if context.get('provider') == 'pluto-tv':
        from epg_pluto import verify_current_catalogue_route
        verify_current_catalogue_route(channel_id, context, json.loads(row['evidence']))
    return row


def ingest_batch(conn, source_id, payload, channel_ids, *, fetched_at, now=None):
    """At most five approved public identities; last valid schedules survive failure."""
    now = int(time.time() if now is None else now)
    if not 1 <= len(channel_ids) <= 5 or len(set(channel_ids)) != len(channel_ids):
        raise EpgError('batch_size_limit')
    approved = [_approved(conn, identity) for identity in channel_ids]
    if any(row['source_id'] != source_id for row in approved):
        raise EpgError('source_mapping_mismatch')
    source = conn.execute('SELECT * FROM source_health WHERE id=?', (source_id,)).fetchone()
    digest = hashlib.sha256(payload).hexdigest()
    if not source or digest != source['content_sha256'] or fetched_at != source['last_success'] or fetched_at > now + 60:
        raise EpgError('fetch_provenance_mismatch')
    from epg_ingest import parse_source
    parsed = parse_source(json.loads(source['configuration']), payload, now)
    fetch_receipt = json.loads(source['response_metadata'] or '{}') or {}
    result = []
    for mapping in approved:
        identity, original_id = mapping['channel_id'], mapping['original_id']
        programmes = [p for p in parsed['programmes'] if p['originalChannelId'] == original_id]
        has_now = any(p['startUtc'] <= now < p['endUtc'] for p in programmes)
        has_next = any(p['startUtc'] > now for p in programmes)
        if not has_now or not has_next:
            with conn:
                conn.execute('''INSERT INTO epg_schedule_state(channel_id,last_checked,last_failure,last_error)
                  VALUES(?,?,?,?) ON CONFLICT(channel_id) DO UPDATE SET last_checked=excluded.last_checked,
                  last_failure=excluded.last_failure,last_error=excluded.last_error''',
                    (identity, now, now, 'insufficient_current_future_coverage'))
                conn.execute('INSERT INTO epg_programme_audit(channel_id,checked_at,state,reason) VALUES(?,?,?,?)',
                    (identity, now, 'retained_last_good', 'insufficient_current_future_coverage'))
            result.append({'channelId': identity, 'changed': False, 'retainedLastGood': True})
            continue
        semantic_hash = fingerprint([mapping['source_id'], original_id, mapping['catalog_identity_hash'],
            mapping['source_identity_hash'], mapping['data_license'], mapping['evidence_url'],
            mapping['evidence'], mapping['confidence'], programmes])
        with conn:
            conn.execute('BEGIN IMMEDIATE')
            _approved(conn, identity)
            fresh = conn.execute('SELECT content_sha256,last_success FROM source_health WHERE id=?', (source_id,)).fetchone()
            if fresh['content_sha256'] != digest or fresh['last_success'] != fetched_at:
                raise EpgError('fetch_changed_during_ingestion')
            old = conn.execute('SELECT content_hash FROM epg_schedule_state WHERE channel_id=?', (identity,)).fetchone()
            changed = not old or old['content_hash'] != semantic_hash
            if changed:
                conn.execute('DELETE FROM epg_programmes WHERE channel_id=?', (identity,))
                for programme in programmes:
                    provenance = {**programme, 'sourceUrl': mapping['source_url'], 'fetchedAtUtc': fetched_at,
                        'programmeSourceUrl': programme.get('sourceUrl', mapping['source_url']),
                        'fetchedSourceUrl': fetch_receipt.get('sourceUrl', mapping['source_url']),
                        'rawSha256': digest, 'dataLicenseEvidenceUrl': mapping['evidence_url'],
                        'dataLicense': mapping['data_license'],
                        'mappingEvidence': json.loads(mapping['evidence']), 'confidence': mapping['confidence'],
                        'originalChannelNames': parsed['channels'][original_id]}
                    conn.execute('INSERT INTO epg_programmes VALUES(?,?,?,?,?,?,?)',
                        (identity, source_id, original_id, programme['startUtc'], programme['endUtc'],
                         programme['title'], json.dumps(provenance, ensure_ascii=False, sort_keys=True)))
            conn.execute('''INSERT INTO epg_schedule_state VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(channel_id)
              DO UPDATE SET content_hash=excluded.content_hash,last_success=excluded.last_success,
              last_checked=excluded.last_checked,last_error=NULL,coverage_start=excluded.coverage_start,
              coverage_end=excluded.coverage_end''',
                (identity, semantic_hash, now, now, None, None,
                 min(p['startUtc'] for p in programmes), max(p['endUtc'] for p in programmes)))
            conn.execute('INSERT INTO epg_programme_audit(channel_id,checked_at,state,content_hash) VALUES(?,?,?,?)',
                (identity, now, 'changed' if changed else 'unchanged', semantic_hash))
        result.append({'channelId': identity, 'changed': changed, 'retainedLastGood': False})
    return result


def approval_fingerprint(conn):
    return fingerprint({table: [list(row) for row in conn.execute('SELECT * FROM ' + table + ' ORDER BY 1')]
        for table in ('epg_data_grants', 'epg_mapping_approvals', 'epg_data_attributions')})


def cache_validated_payload(conn, directory, source_id, payload, now):
    """Private handoff only after data rights AND a current exact mapping grant.

    The validator owns worker.lock during this operation. Unapproved diagnostic
    feeds never acquire a raw programme cache. One bounded file per source is
    atomically replaced, independently of the last-good programme database.
    """
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='epg_data_grants'").fetchone():
        return False
    if not conn.execute('SELECT 1 FROM epg_data_grants WHERE source_id=? AND revoked=0', (source_id,)).fetchone():
        return False
    permitted = False
    for row in conn.execute('SELECT channel_id FROM epg_mapping_approvals WHERE source_id=? AND revoked=0', (source_id,)).fetchall():
        try:
            _approved(conn, row['channel_id'])
            permitted = True
            break
        except EpgError:
            continue
    if not permitted:
        return False
    if not re.fullmatch(r'[a-z0-9][a-z0-9-]{0,79}', source_id) or not 0 < len(payload) <= 8 * 1024 * 1024:
        raise EpgError('payload_cache_limit')
    digest = hashlib.sha256(payload).hexdigest()
    receipt = conn.execute('SELECT content_sha256,last_success FROM source_health WHERE id=?', (source_id,)).fetchone()
    if not receipt or receipt['content_sha256'] != digest or receipt['last_success'] != now:
        raise EpgError('fetch_provenance_mismatch')
    migrate(conn)
    path = Path(directory) / 'payload-cache' / (source_id + '.bin')
    if path.is_symlink() or path.parent.is_symlink():
        raise EpgError('unsafe_payload_cache_path')
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(path.parent, 0o700)
    _atomic_write(path, payload)
    os.chmod(path, 0o600)
    with conn:
        conn.execute('INSERT OR REPLACE INTO epg_source_payloads VALUES(?,?,?,?,?)',
            (source_id, digest, now, now, path.name))
    return True


def published_channel(mapping):
    channel = json.loads(mapping['payload'])
    scope = json.loads(mapping['evidence']).get('routeScope')
    if scope is not None:
        # A legacy client cannot join this ID to the parent catalogue channel.
        channel = public_identity(channel, mapping['catalog_identity_hash'], scope)
    published_hash = fingerprint({key: channel.get(key) for key in
        ('id', 'name', 'epgId', 'countryCode', 'regionCode')})
    return {**channel, 'sourceId': mapping['source_id'], 'originalChannelId': mapping['original_id'],
            'catalogIdentityHash': published_hash, 'confidence': mapping['confidence']}


# Some XMLTV lists rotate the same generic dayparts under every station name.
_DAYPART = re.compile(
    r' - (?:Late Night|Overnight Re-run|Early Morning|Live Broadcast|Morning Edition|'
    r'Midday Programming|Afternoon Programming|Evening Prime)$', re.I)


def daypart_template(titles):
    """Require several different slots with a shared prefix to protect real film titles."""
    slots = {}
    for title in titles:
        match = _DAYPART.search(title)
        if match and match.start():
            seen = slots.setdefault(title[:match.start()].casefold(), set())
            seen.add(match.group().casefold())
            if len(seen) >= 3:
                return True
    return False


def build_payload(conn, now=None, runway=0):
    """All publishable channels that still have a programme starting after ``runway`` seconds."""
    now = int(time.time() if now is None else now)
    channels, programmes = [], []
    for (identity,) in conn.execute('SELECT channel_id FROM epg_mapping_approvals ORDER BY channel_id').fetchall():
        try:
            mapping = _approved(conn, identity)
        except EpgError:
            continue
        rows = conn.execute('''SELECT * FROM epg_programmes WHERE channel_id=? AND source_id=? AND original_id=?
          AND stops>? AND starts<=? ORDER BY starts,stops,title''',
            (identity, mapping['source_id'], mapping['original_id'], now - PUBLIC_HISTORY_SECONDS, now + 14 * 86400)).fetchall()
        # Old schedules can survive a rejected refresh until the last row expires.
        if mapping['source_id'].startswith('public-guide-') and daypart_template(r['title'] for r in rows):
            continue
        # A grant or contextual review can change before the next ingestion.
        # Retain the last-good rows privately until their provenance is rebuilt
        # under the current approval, and never publish a mixed permission set.
        expected = expected_provenance(mapping)
        checked_rows = []
        for row in rows:
            try:
                provenance = json.loads(row['provenance'])
            except (TypeError, ValueError):
                break
            if not isinstance(provenance, dict) or any(
                    provenance.get(key) != value for key, value in expected.items()):
                break
            checked_rows.append((row, provenance))
        if len(checked_rows) != len(rows):
            continue
        # A real source gap at now does not invalidate its dated future rows.
        # Coverage reports measure current + future separately; never invent a
        # current programme or drop the entire channel merely to fill a gap.
        if not any(p['starts'] > now + runway for p in rows):
            continue
        channel = published_channel(mapping)
        channels.append(channel)
        approval = published_provenance(mapping)
        for row, provenance in checked_rows:
            # Most rows add nothing of their own; those of a channel then share one record.
            own = {k: provenance[k] for k in PUBLISHED_PROVENANCE if provenance.get(k) is not None and k not in approval}
            programmes.append({'channelId': channel['id'], 'sourceId': channel['sourceId'], 'originalChannelId': channel['originalChannelId'],
                'title': row['title'], 'startUtc': row['starts'], 'stopUtc': row['stops'],
                'provenance': {**own, **approval} if own else approval})
    if not channels or not programmes:
        raise EpgError('no_publishable_current_future_data')
    if len(channels) > 10000 or len(programmes) > MAX_PROGRAMMES:
        raise EpgError('publication_size_limit')
    sources = {c['sourceId'] for c in channels}
    attributions = [{'sourceId': row['source_id'], **json.loads(row['metadata'])}
        for row in conn.execute('SELECT * FROM epg_data_attributions ORDER BY source_id') if row['source_id'] in sources]
    core = {'schemaVersion': 1, 'channels': channels, 'programmes': programmes,
        'dataAttributions': attributions}
    return {**core, 'version': 'epg-' + fingerprint(core)}


def _node_fetch(url):
    opener = build_opener(ProxyHandler({}), NoRedirect(), _HTTPHandler(),
                          _HTTPSHandler(), ReadAuthHandler())
    return fetch({'url': url}, opener=opener)[0]


def complete_snapshot(payload, now, runway=0):
    """The guide as one file for released clients, with as much of it as their limits allow."""
    reason = 'publication_size_limit'
    for days, back in SNAPSHOT_WINDOWS:
        end, seen, kept = now + days * 86400, {}, []
        # Rows of a channel are in time order. Clients refuse a guide in which any
        # channel has nothing to come, so its first later programme always stays.
        for row in payload['programmes']:
            if row['stopUtc'] <= now - back:
                continue
            if row['startUtc'] <= end or not seen.get(row['channelId']):
                kept.append(row)
            seen[row['channelId']] = seen.get(row['channelId']) or row['startUtc'] > now + runway
        if len(kept) > SNAPSHOT_PROGRAMMES:
            reason = 'publication_size_limit'
            continue
        if len(kept) == len(payload['programmes']):
            guide = payload
        else:
            core = {**{key: value for key, value in payload.items() if key != 'version'}, 'programmes': kept}
            guide = {**core, 'version': 'epg-' + fingerprint(core)}
        raw = encode(guide)
        if len(raw) > SNAPSHOT_DECODED:
            reason = 'publication_decoded_limit'
            continue
        compressed = gzip.compress(raw, mtime=0)
        if len(compressed) <= SNAPSHOT_COMPRESSED:
            return guide, compressed
        reason = 'publication_compressed_limit'
    raise EpgError(reason)


def _valid_channel_list(manifest):
    value = manifest.get('channelList')
    return value is None or (isinstance(value, dict) and set(value) == {'sha256', 'compressedBytes'}
        and isinstance(value['sha256'], str) and re.fullmatch(r'[a-f0-9]{64}', value['sha256']) is not None
        and type(value['compressedBytes']) is int and 1 <= value['compressedBytes'] <= SNAPSHOT_COMPRESSED)


def active_manifest(conn):
    """The sole public activation pointer, committed with its audit and receipt.

    Legacy mutable filesystem manifests are deliberately never consulted.
    Missing migrations mean no new publication; broken links fail closed.
    """
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='epg_publication_state'").fetchone():
        return None
    state = conn.execute('SELECT audit_id FROM epg_publication_state WHERE id=1').fetchone()
    if state is None:
        return None
    row = conn.execute('''SELECT m.manifest,a.version,a.sha256 FROM epg_publication_manifests m
      JOIN epg_publication_audit a ON a.id=m.audit_id WHERE m.audit_id=?''', (state[0],)).fetchone()
    if not row or not isinstance(row[0], str) or len(row[0]) > 65536:
        raise EpgError('invalid_publication_receipt')
    try:
        manifest = json.loads(row[0])
        if (not isinstance(manifest, dict) or manifest.get('schemaVersion') != 1
                or manifest.get('version') != row[1] or manifest.get('sha256') != row[2]
                or not re.fullmatch(r'epg-[a-f0-9]{64}', manifest['version'])
                or not re.fullmatch(r'[a-f0-9]{64}', manifest['sha256'])
                or manifest.get('snapshotUrl') != '/api/v1/epg/snapshots/' + manifest['sha256'] + '.json.gz'
                or any(type(manifest.get(key)) is not int or not low <= manifest[key] <= high
                    for key,low,high in (('compressedBytes',1,8*1024*1024),('channelCount',1,10000),
                        ('programmeCount',1,200000),('coverageStartUtc',0,4102444800),('coverageEndUtc',0,4102444800)))
                or not _valid_channel_list(manifest)
                or manifest['coverageEndUtc'] <= manifest['coverageStartUtc']
                or not isinstance(manifest.get('generatedAt'),str) or not manifest['generatedAt'].endswith('Z')):
            raise ValueError('invalid receipt')
        datetime.fromisoformat(manifest['generatedAt'].replace('Z','+00:00'))
    except (ValueError, TypeError, KeyError):
        raise EpgError('invalid_publication_receipt') from None
    return manifest


def _publication_revision(conn):
    return conn.execute('SELECT revision FROM epg_content_revision WHERE id=1').fetchone()[0]


def _coverage_deadline(payload, now):
    """Conservative deadline while every included channel has future data.

    Compute outside the activation transaction. Crossing a programme boundary
    triggers a fresh preflight, even if another current programme could take over.
    """
    coverage = {channel['id']: [0, 0] for channel in payload['channels']}
    for programme in payload['programmes']:
        current_stop, future_start = coverage[programme['channelId']]
        if programme['startUtc'] <= now < programme['stopUtc']:
            current_stop = max(current_stop, programme['stopUtc'])
        if programme['startUtc'] > now:
            future_start = max(future_start, programme['startUtc'])
        coverage[programme['channelId']] = current_stop, future_start
    # Future-only channels remain eligible through a genuine current gap. A
    # channel's last future start is still a hard activation boundary; if it has
    # a current row, keep the existing stricter current-stop preflight bound.
    deadline = min(min(current_stop or future_start, future_start)
        for current_stop, future_start in coverage.values())
    if deadline <= now:
        raise EpgError('no_publishable_current_future_data')
    return deadline


def publish(conn, directory, *, now=None, node_fetcher=_node_fetch, minimum_channels=0, runway=0):
    """Snapshot first, node proofs next, DB audit and visible pointer together."""
    live_clock = now is None
    now = int(time.time() if now is None else now)
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    with (directory / 'publish.lock').open('a') as lock:
        import fcntl
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        approval_state = approval_fingerprint(conn)
        full = build_payload(conn, now, runway)
        if len(full['channels']) < minimum_channels:
            raise EpgError('coverage_drop_held')
        payload, compressed = complete_snapshot(full, now, runway)
        digest = hashlib.sha256(compressed).hexdigest()
        listed = channel_list(full)
        channels = {'sha256': hashlib.sha256(listed).hexdigest(), 'compressedBytes': len(listed)}
        previous = active_manifest(conn)
        if (previous is not None and previous['sha256'] == digest and previous.get('channelList') == channels
                and pack_path(directory, digest).is_file()):
            return {**previous, 'changed': False}
        mark_activated(directory, digest)
        mark_activated(directory, channels['sha256'])
        # Served by the same address and rules as the snapshot, which is proven below.
        list_file = directory / 'snapshots' / (channels['sha256'] + '.json.gz')
        if not list_file.exists() or list_file.read_bytes() != listed:
            _atomic_write(list_file, listed)
        write_pack(directory, digest, full)
        snapshot = directory / 'snapshots' / (digest + '.json.gz')
        if not snapshot.exists() or hashlib.sha256(snapshot.read_bytes()).hexdigest() != digest:
            _atomic_write(snapshot, compressed)
        snapshot_url = '/api/v1/epg/snapshots/' + digest + '.json.gz'
        proofs = []
        for node in NODES:
            try:
                downloaded = node_fetcher(node + snapshot_url)
            except (OSError, ValueError):
                raise EpgError('public_snapshot_unavailable') from None
            if len(downloaded) != len(compressed) or hashlib.sha256(downloaded).hexdigest() != digest:
                raise EpgError('public_snapshot_checksum_mismatch')
            if json.loads(gzip.decompress(downloaded)) != payload:
                raise EpgError('public_snapshot_content_mismatch')
            proofs.append({'node': node, 'sha256': digest, 'programmeCount': len(payload['programmes'])})
        manifest = {'schemaVersion': 1, 'version': payload['version'], 'sha256': digest,
            'snapshotUrl': snapshot_url, 'compressedBytes': len(compressed), 'channelList': channels,
            'channelCount': len(payload['channels']), 'programmeCount': len(payload['programmes']),
            'generatedAt': datetime.fromtimestamp(now, timezone.utc).isoformat().replace('+00:00', 'Z'),
            'coverageStartUtc': min(p['startUtc'] for p in payload['programmes']),
            'coverageEndUtc': max(p['stopUtc'] for p in payload['programmes'])}
        # Full identity, permission, provenance and programme scans stay outside
        # the write transaction. Any intervening database write fails closed.
        revision = _publication_revision(conn)
        preflight_now = int(time.time()) if live_clock else now
        if approval_state != approval_fingerprint(conn):
            raise EpgError('approval_changed_during_publication')
        # The same window as above: with many channels some row leaves it every minute.
        # Channels that run out meanwhile are caught by the coverage deadline below.
        if build_payload(conn, now, runway)['version'] != full['version']:
            raise EpgError('data_changed_during_publication')
        coverage_deadline = _coverage_deadline(payload, preflight_now)
        with conn:
            conn.execute('BEGIN IMMEDIATE')
            activation_now = int(time.time()) if live_clock else now
            if revision != _publication_revision(conn) or activation_now < preflight_now:
                raise EpgError('data_changed_during_publication')
            if activation_now >= coverage_deadline:
                raise EpgError('no_publishable_current_future_data')
            manifest['generatedAt'] = datetime.fromtimestamp(activation_now, timezone.utc).isoformat().replace('+00:00', 'Z')
            audit = conn.execute('INSERT INTO epg_publication_audit(checked_at,version,sha256,node_evidence) VALUES(?,?,?,?)',
                (activation_now, payload['version'], digest, json.dumps(proofs)))
            conn.execute('INSERT INTO epg_publication_manifests VALUES(?,?)',
                (audit.lastrowid, json.dumps(manifest, separators=(',', ':'))))
            conn.execute('INSERT INTO epg_publication_state VALUES(1,?) ON CONFLICT(id) DO UPDATE SET audit_id=excluded.audit_id',
                (audit.lastrowid,))
        prune_packs(directory, digest)
        last = {}
        for p in payload['programmes']:
            last[p['channelId']] = max(last.get(p['channelId'], 0), p['startUtc'])
        return {**manifest, 'changed': True, 'runsOutAt': min(last.values()), 'countries': dict(Counter(c.get('countryCode') or '' for c in payload['channels']))}
