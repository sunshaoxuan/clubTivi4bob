#!/usr/bin/python3
"""Install only files authorized by the host's pinned backend release plan."""
from __future__ import annotations
from itertools import islice
from contextlib import contextmanager
import argparse
from dataclasses import dataclass
import fcntl
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import signal
import stat
import subprocess
import tarfile
import tempfile
import time

SHA = re.compile(r'[0-9a-f]{40}')
DIGEST = re.compile(r'[0-9a-f]{64}')
MAX_FILE = 2 * 1024 * 1024
MAX_FILES = 64

EPG_OBSERVATION_FILES = frozenset({
    'website/epg_auto_search_worker.py',
    'website/epg_identity_search.py',
    'website/epg_rotation_observation.py',
})
EPG_FOLLOWUP_FILES = frozenset({'website/epg_auto_search.py', 'website/epg_evidence_review.py'})
ROUTE_RECOVERY_FILES = frozenset({'website/channel_route_recovery.py'})
SITE = {
    'backup_server_data.py', 'channel_catalog.py',
    *(name.removeprefix('website/') for name in EPG_FOLLOWUP_FILES),
    *(name.removeprefix('website/') for name in EPG_OBSERVATION_FILES),
    'epg_catalog.py', 'epg_channel_search.py', 'epg_store.py', 'prune.py', 'publish_channel_catalog.py',
    'server_worker.py', 'snapshot_retention.py', 'templates/privacy.html',
}
SUBTITLES = {
    'client_clock.py', 'discovery_worker.py', 'multi_client_clock.py', 'programme_guide.py',
    'resource_limits.py', 'service.py', 'subtitle_cache.py', 'subtitle_catalog.py',
    'subtitle_edition.py', 'subtitle_io.py', 'subtitle_stremio.py', 'subtitle_subdl.py',
}
SUBTITLE_RESOURCE_FILES = frozenset({
    'tools/live_subtitles/client_clock.py', 'tools/live_subtitles/subtitle_cache.py',
})
SUBTITLE_LOCAL_RESOURCE_FILES = SUBTITLE_RESOURCE_FILES | {
    'tools/live_subtitles/multi_client_clock.py', 'tools/live_subtitles/service.py',
}
SUBTITLE_GUIDE_FILES = frozenset({
    'tools/live_subtitles/programme_guide.py', 'tools/live_subtitles/service.py',
})
SUBTITLE_RESOURCE_GROUPS = (SUBTITLE_RESOURCE_FILES, SUBTITLE_LOCAL_RESOURCE_FILES, SUBTITLE_GUIDE_FILES)
SUBTITLE_SERVICE = 'bobtv-client-subtitles.service'
SUBTITLE_JOURNAL_ROOT = Path('/var/lib/bobtv-backend')
CONSUMERS = ('bobtv.service', 'bobtv-epg-api.service', 'bobtv-client-subtitles.service')
JOBS = (
    'bobtv-data-backup', 'bobtv-prune', 'bobtv-catalog', 'bobtv-catalog-taxonomy',
    'bobtv-server-worker', 'bobtv-epg-discovery', 'bobtv-epg-identity-search',
    'bobtv-epg-provider-discovery', 'bobtv-epg-publisher', 'bobtv-epg-runtime-health',
    'bobtv-epg-schedules', 'bobtv-epg-source-discovery', 'bobtv-epg-validator',
    'bobtv-pending-channel-ai', 'bobtv-task@classification', 'bobtv-task@discovery',
)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def read_bounded(file):
    data = file.read(MAX_FILE + 1)
    if len(data) > MAX_FILE:
        raise ValueError('backend_file_size_limit')
    return data


@dataclass
class Change:
    path: Path
    previous: bytes | None
    replacement: bytes
    owner: tuple[int, int]
    mode: int


def target_for(name, roots):
    for prefix, names in (('website', SITE | {p.removeprefix('website/') for p in ROUTE_RECOVERY_FILES}), ('tools/live_subtitles', SUBTITLES)):
        if name.startswith(prefix + '/') and name[len(prefix) + 1:] in names:
            root = roots[prefix].resolve(strict=True)
            target = root / name[len(prefix) + 1:]
            if target.is_symlink() or target.parent.resolve(strict=True) != target.parent:
                raise ValueError(f'unsafe_live_path: {name}')
            return target
    raise ValueError(f'file_outside_backend_allowlist: {name}')


def read_candidate(archive_path, files):
    if EPG_OBSERVATION_FILES.intersection(files) and not EPG_OBSERVATION_FILES.issubset(files):
        raise ValueError('incomplete_epg_observation_release')
    if EPG_FOLLOWUP_FILES.intersection(files) and not EPG_FOLLOWUP_FILES.issubset(files):
        raise ValueError('incomplete_epg_followup_release')
    if ROUTE_RECOVERY_FILES.intersection(files) and set(files) != ROUTE_RECOVERY_FILES:
        raise ValueError('route_recovery_exact_group_required')
    replacements = {}
    with tarfile.open(archive_path, 'r:gz') as archive:
        for member in archive:
            if member.isdir():
                continue
            if member.name not in files:
                raise ValueError('unapproved_backend_archive_member')
            if member.name in replacements or not member.isfile() or member.size > MAX_FILE:
                raise ValueError('unsafe_backend_archive_member')
            with archive.extractfile(member) as stream:
                replacements[member.name] = read_bounded(stream)
    if set(replacements) != set(files):
        raise ValueError('approved_file_missing_from_archive')
    return replacements


def require_production_dependencies(plan, site):
    dependencies = {
        'website/epg_auto_search_worker.py': ('epg_official_directory.py', 'epg_rotation_observation.py'),
        'website/epg_catalog.py': ('epg_rotation_observation.py',),
        'website/publish_channel_catalog.py': ('market_review_hold.py', 'public_source_catalog.py', 'public_sources.json'),
    }
    for name, required in dependencies.items():
        if name in plan:
            for dependency in required:
                if not (site / dependency).is_file():
                    raise ValueError('missing_production_dependency: ' + dependency)


def prepare(archive, plan, roots):
    if not isinstance(plan, dict) or not 0 < len(plan) <= MAX_FILES:
        raise ValueError('invalid_file_approval')
    paths = {name: target_for(name, roots) for name in plan}
    replacements = read_candidate(archive, plan)
    changes = []
    for name, approval in plan.items():
        path = paths[name]
        replacement = replacements[name]
        after, before = approval['after'], approval['before']
        if (not DIGEST.fullmatch(after) or not isinstance(before, list) or not before or
                any(value is not None and not DIGEST.fullmatch(value) for value in before)):
            raise ValueError(f'invalid_file_approval: {name}')
        if name in ROUTE_RECOVERY_FILES and None in before:
            raise ValueError('route_recovery_requires_existing_file')
        if name in EPG_FOLLOWUP_FILES and None in before:
            raise ValueError('epg_followup_requires_existing_file: ' + name)
        if name in EPG_OBSERVATION_FILES and None in before:
            raise ValueError(f'epg_observation_requires_existing_file: {name}')
        if digest(replacement) != after:
            raise ValueError(f'archive_digest_mismatch: {name}')
        try:
            with path.open('rb') as stream:
                info = os.fstat(stream.fileno())
                if not stat.S_ISREG(info.st_mode):
                    raise ValueError(f'non_regular_live_file: {name}')
                previous = read_bounded(stream)
        except FileNotFoundError:
            info = path.parent.stat()
            previous = None
        existing = digest(previous) if previous is not None else None
        if existing not in before:
            raise ValueError(f'live_digest_mismatch: {name}')
        if existing != after:
            if path.suffix == '.py':
                compile(replacement, str(path), 'exec')
            mode = stat.S_IMODE(info.st_mode) & 0o777 if previous is not None else 0o644
            changes.append(Change(path, previous, replacement, (info.st_uid, info.st_gid), mode))
    return changes


def replace(change, data):
    if data is None:
        change.path.unlink(missing_ok=True)
        return
    fd, scratch = tempfile.mkstemp(prefix='.bobtv-activation-', dir=change.path.parent)
    try:
        with os.fdopen(fd, 'wb') as file:
            file.write(data)
            file.flush()
            if os.geteuid() == 0:
                os.fchown(file.fileno(), *change.owner)
            os.fchmod(file.fileno(), change.mode)
            os.fsync(file.fileno())
        os.replace(scratch, change.path)
    finally:
        Path(scratch).unlink(missing_ok=True)


def systemctl(action, *units):
    result = subprocess.run(['/usr/bin/systemctl', action, *units], text=True, capture_output=True,
                            timeout=120, check=True)
    return result.stdout.strip()


_ROUTE_STATES = frozenset({'prepared', 'installed', 'verified', 'committed',
    'rolled_back_in_guard', 'recovery_needed', 'recovery_required', 'rolled_back'})
_ROUTE_FINISHED = frozenset({'committed', 'rolled_back'})


def _route_assert_exclusion(maintenance):
    assertion = getattr(maintenance, 'assert_exclusive', None)
    if assertion is not None:
        assertion()


def _route_replace(change, data):
    replace(change, data)
    fd = os.open(change.path.parent, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


@contextmanager
def _route_scope(roots):
    if roots['website'].is_symlink():
        raise ValueError('unsafe_route_recovery_root')
    site = roots['website'].resolve(strict=True)
    root = site.parent / '.route-recovery-release'
    root.mkdir(mode=0o700, exist_ok=True)
    info = root.lstat()
    if (not stat.S_ISDIR(info.st_mode) or root.is_symlink()
            or info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700):
        raise ValueError('unsafe_route_recovery_journal')
    fd = os.open(root, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield root
    finally:
        os.close(fd)


def _route_read(path, maximum):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                or stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1
                or not 0 < info.st_size <= maximum):
            raise ValueError('unsafe_route_recovery_file')
        with os.fdopen(fd, 'rb', closefd=False) as stream:
            data = stream.read(maximum + 1)
        if len(data) != info.st_size:
            raise ValueError('route_recovery_record_changed')
        return data
    finally:
        os.close(fd)


def _route_records(root, roots):
    directories = list(islice(root.iterdir(), 65))
    if len(directories) > 64:
        raise ValueError('route_recovery_journal_limit')
    target = target_for('website/channel_route_recovery.py', roots)
    result = []
    for directory in directories:
        info = directory.lstat()
        if (not re.fullmatch(r'(transaction-|\.initializing-)[A-Za-z0-9_]+', directory.name)
                or not stat.S_ISDIR(info.st_mode) or directory.is_symlink()
                or info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700):
            raise ValueError('unsafe_route_recovery_transaction')
        if directory.name.startswith('.initializing-'):
            files = list(islice(directory.iterdir(), 5))
            if len(files) > 4:
                raise ValueError('route_recovery_initialization_limit')
            for file in files:
                if file.name not in {'record.json', '0.before', '0.after'} and not re.fullmatch(r'\.record-[A-Za-z0-9_]+', file.name):
                    raise ValueError('unknown_route_recovery_initialization_file')
                meta = file.lstat()
                limit = MAX_FILE if file.name in {'0.before', '0.after'} else 65536
                if (file.is_symlink() or not stat.S_ISREG(meta.st_mode)
                        or meta.st_uid != os.geteuid() or stat.S_IMODE(meta.st_mode) != 0o600
                        or meta.st_nlink != 1 or not 0 <= meta.st_size <= limit):
                    raise ValueError('unsafe_route_recovery_initialization')
            # This namespace precedes all live-file mutation and is never promoted
            # during recovery. Keep it for audit; native prestate can be resumed.
            continue
        members = list(islice(directory.iterdir(), 12))
        names = {p.name for p in members}
        authoritative = {'record.json', '0.before', '0.after'}
        if len(members) > 11 or not authoritative.issubset(names):
            raise ValueError('unknown_route_recovery_record_files')
        for file in members:
            if file.name in authoritative:
                continue
            if not re.fullmatch(r'\.record-[A-Za-z0-9_]+', file.name):
                raise ValueError('unknown_route_recovery_record_files')
            meta = file.lstat()
            if (file.is_symlink() or not stat.S_ISREG(meta.st_mode)
                    or meta.st_uid != os.geteuid() or stat.S_IMODE(meta.st_mode) != 0o600
                    or meta.st_nlink != 1 or not 0 <= meta.st_size <= 65536):
                raise ValueError('unsafe_route_recovery_record_temporary')
            # A prior authoritative record remains valid across atomic updates.
            # Never parse or promote an interrupted update temporary.
        record = json.loads(_route_read(directory / 'record.json', 65536))
        if (not isinstance(record, dict) or set(record) != {'schema', 'entries', 'events', 'state'}
                or record['schema'] != 1 or not isinstance(record['state'], str)
                or record['state'] not in _ROUTE_STATES
                or not isinstance(record['events'], list)
                or not 0 < len(record['events']) <= 128
                or record['events'][0] != 'prepared'
                or record['events'][-1] != record['state']
                or any(not isinstance(x, str) or x not in _ROUTE_STATES for x in record['events'])
                or not isinstance(record['entries'], list) or len(record['entries']) != 1):
            raise ValueError('invalid_route_recovery_record')
        entry = record['entries'][0]
        if (not isinstance(entry, dict)
                or set(entry) != {'path', 'before', 'after', 'owner', 'mode'}
                or entry['path'] != str(target)
                or not isinstance(entry['before'], str) or not DIGEST.fullmatch(entry['before'])
                or not isinstance(entry['after'], str) or not DIGEST.fullmatch(entry['after'])
                or not isinstance(entry['mode'], int) or not 0 <= entry['mode'] <= 0o777
                or not isinstance(entry['owner'], list) or len(entry['owner']) != 2
                or any(type(v) is not int or v < 0 for v in entry['owner'])):
            raise ValueError('invalid_route_recovery_target')
        before = _route_read(directory / '0.before', MAX_FILE)
        after = _route_read(directory / '0.after', MAX_FILE)
        if digest(before) != entry['before'] or digest(after) != entry['after']:
            raise ValueError('route_recovery_journal_digest_mismatch')
        result.append((directory, record, target, before, after))
    return result


def activate_route_recovery(archive, plan, roots, *, maintenance=None, verify=None):
    if set(plan) != ROUTE_RECOVERY_FILES:
        raise ValueError('route_recovery_exact_group_required')
    if maintenance is None or verify is None:
        raise ValueError('route_recovery_native_maintenance_adapter_required')
    with _route_scope(roots) as root:
        if any(r[1]['state'] not in _ROUTE_FINISHED for r in _route_records(root, roots)):
            raise ValueError('route_recovery_unreconciled_journal')
        return _activate_route_recovery_body(archive, plan, roots,
                                            maintenance=maintenance, verify=verify)


def recover_route_recovery(plan, roots, *, maintenance=None, verify=None):
    """Local recovery seam, requires external approval and a fresh exclusion guard."""
    if set(plan) != ROUTE_RECOVERY_FILES or maintenance is None or verify is None:
        raise ValueError('route_recovery_recovery_approval_and_adapter_required')
    approval = plan['website/channel_route_recovery.py']
    if (not isinstance(approval, dict) or set(approval) != {'before', 'after'}
            or not isinstance(approval['before'], list) or not approval['before']
            or any(not isinstance(v, str) or not DIGEST.fullmatch(v) for v in approval['before'])
            or not isinstance(approval['after'], str) or not DIGEST.fullmatch(approval['after'])):
        raise ValueError('invalid_route_recovery_approval')
    with _route_scope(roots) as root:
        records = _route_records(root, roots)
        pending = [r for r in records if r[1]['state'] not in _ROUTE_FINISHED]
        if not pending:
            return False
        if len(pending) != 1:
            raise ValueError('ambiguous_route_recovery_journal')
        directory, record, target, before, after = pending[0]
        entry = record['entries'][0]
        if entry['before'] not in approval['before'] or entry['after'] != approval['after']:
            raise ValueError('unapproved_route_recovery_record')
        try:
            with maintenance():
                info = target.lstat()
                if (not stat.S_ISREG(info.st_mode) or target.is_symlink()
                        or (info.st_uid, info.st_gid) != tuple(entry['owner'])
                        or stat.S_IMODE(info.st_mode) != entry['mode']
                        or target.read_bytes() not in (before, after)):
                    raise ValueError('route_recovery_live_state_unknown')
                _route_record(directory, record, 'recovery_needed')
                if target.read_bytes() != before:
                    _route_assert_exclusion(maintenance)
                    _route_replace(Change(target, before, before, tuple(entry['owner']), entry['mode']), before)
                if target.read_bytes() != before or not verify():
                    raise RuntimeError('route_recovery_recovery_verification_failed')
                _route_record(directory, record, 'rolled_back_in_guard')
            _route_record(directory, record, 'rolled_back')
        except BaseException:
            _route_record(directory, record, 'recovery_required')
            raise
        return True


def _route_record(directory, record, state):
    record.setdefault('events', []).append(state)
    record['state'] = state
    data = json.dumps(record, sort_keys=True).encode()
    fd, scratch = tempfile.mkstemp(prefix='.record-', dir=directory)
    try:
        with os.fdopen(fd, 'wb') as out:
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
        os.replace(scratch, directory / 'record.json')
        parent = os.open(directory, os.O_RDONLY)
        try:
            os.fsync(parent)
        finally:
            os.close(parent)
    finally:
        Path(scratch).unlink(missing_ok=True)


def _route_journal(roots, changes):
    root = roots['website'].parent / '.route-recovery-release'
    root.mkdir(mode=0o700, exist_ok=True)
    info = root.lstat()
    if (not stat.S_ISDIR(info.st_mode) or root.is_symlink()
            or info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700):
        raise ValueError('unsafe_route_recovery_journal')
    directory = Path(tempfile.mkdtemp(prefix='.initializing-', dir=root))
    entries = []
    for i, change in enumerate(changes):
        for suffix, data in [('before', change.previous), ('after', change.replacement)]:
            fd = os.open(directory / f'{i}.{suffix}',
                         os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            with os.fdopen(fd, 'wb') as out:
                out.write(data)
                out.flush()
                os.fsync(out.fileno())
        entries.append({'path': str(change.path), 'before': digest(change.previous),
                        'after': digest(change.replacement), 'mode': change.mode,
                        'owner': list(change.owner)})
    record = {'schema': 1, 'entries': entries}
    _route_record(directory, record, 'prepared')
    published = root / ('transaction-' + directory.name.removeprefix('.initializing-'))
    if published.exists() or published.is_symlink():
        raise ValueError('route_recovery_transaction_exists')
    os.rename(directory, published)
    directory = published
    parent_fd = os.open(root.parent, os.O_RDONLY)
    try:
        os.fsync(parent_fd)
    finally:
        os.close(parent_fd)
    fd = os.open(root, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
    return directory, record


def _activate_route_recovery_body(archive, plan, roots, *, maintenance=None, verify=None):
    """Offline adapter seam. Native maintenance/recovery proof remains required."""
    if set(plan) != ROUTE_RECOVERY_FILES:
        raise ValueError('route_recovery_exact_group_required')
    if maintenance is None or verify is None:
        raise ValueError('route_recovery_native_maintenance_adapter_required')
    journal = None
    changes = []
    def restore():
        # Must only be called inside a newly acquired or still-held guard.
        # Inspect every target before writing any byte.
        _route_assert_exclusion(maintenance)
        for change in changes:
            info = change.path.lstat()
            if (not stat.S_ISREG(info.st_mode) or change.path.is_symlink()
                    or (info.st_uid, info.st_gid) != change.owner
                    or stat.S_IMODE(info.st_mode) != change.mode
                    or change.path.read_bytes() not in (change.previous, change.replacement)):
                raise ValueError('route_recovery_state_changed')
        for change in reversed(changes):
            if change.path.read_bytes() != change.previous:
                _route_replace(change, change.previous)
            if change.path.read_bytes() != change.previous:
                raise RuntimeError('route_recovery_rollback_failed')
    try:
        with maintenance():
            changes = prepare(archive, plan, roots)
            if not changes:
                if not verify():
                    raise RuntimeError('route_recovery_health_failed')
                return
            journal, record = _route_journal(roots, changes)
            try:
                for change in changes:
                    _route_assert_exclusion(maintenance)
                    _route_replace(change, change.replacement)
                    if change.path.read_bytes() != change.replacement:
                        raise ValueError('installed_file_verification_failed')
                _route_record(journal, record, 'installed')
                if not verify():
                    raise RuntimeError('route_recovery_health_failed')
                _route_record(journal, record, 'verified')
            except BaseException:
                restore()
                _route_record(journal, record, 'rolled_back_in_guard')
                raise
        _route_record(journal, record, 'committed')
    except BaseException:
        if journal is not None:
            _route_record(journal, record, 'recovery_needed')
            try:
                # __exit__ may already have released the original lock.
                with maintenance():
                    restore()
                    _route_record(journal, record, 'rolled_back_in_guard')
                _route_record(journal, record, 'rolled_back')
            except BaseException:
                _route_record(journal, record, 'recovery_required')
        raise


def _subtitle_health():
    connection = http.client.HTTPConnection('127.0.0.1', 8923, timeout=3)
    try:
        connection.request('GET', '/health')
        response = connection.getresponse()
        raw = response.read(65537)
        if response.status != 200 or len(raw) > 65536:
            return False
        value = json.loads(raw)
        return value.get('status') == 'ready' and value.get('clientOnly') is True
    except (OSError, ValueError, http.client.HTTPException):
        return False
    finally: connection.close()


def subtitle_exec_digest(value):
    # systemctl's ExecStart embeds changing execution metadata. Bind only the
    # loaded invocation; reject compound/malformed commands rather than guess.
    if not isinstance(value, str) or len(value) > 16384:
        raise ValueError('subtitle_exec_metadata_unknown')
    match = re.fullmatch(
        r'\{ path=([^;\n]+) ; argv\[\]=([^;\n]+) ; ignore_errors=(yes|no)'
        r' ; start_time=[^;\n]* ; stop_time=[^;\n]* ; pid=[0-9]+'
        r' ; code=[^;\n]* ; status=[^;\n]* \}', value)
    if match is None or not match[1].startswith('/'):
        raise ValueError('subtitle_exec_metadata_unknown')
    return digest(json.dumps(list(match.groups()), separators=(',', ':')).encode())


# Only these completed receipts predate the January directory switch.
# They remain immutable and must never be used for live recovery.
_PREVIOUS_SUBTITLE_ROOT = Path('/opt/bobtv/live-subtitles/releases/a19e909840332c920219863d42eacbc81d989dfa')
_PREVIOUS_SUBTITLE_BINDING = '893b083c1aaf119693d8aacdb66df704c88dbd65fab51c1c3d74319a6640c326'
_CURRENT_SUBTITLE_BINDING = 'c17c6e174339e2b8333d5abdaf33a3f5866e7d37947fe144c0313a4db191b6af'
_PREVIOUS_SUBTITLE_RECORDS = {
    '340e0665207b1595ab3f430ad66c38f3e5448b2c': 'd2522e51dd3bddfa20e872f00c1c1ff2a6eb9d82fd466d38ea031546f7964cf9',
    '3a4ddba7c8050b8ccdf77157b0ddcb95701a1808': 'cd937557929c5c3612c26a08db687efb0ca95a651168bef4fdc5ff79cfb86bc8',
    '3a6db4fcdc851c3119cd2d904a73badd77b9d25c': 'dab7a71074d2fb5bd2a5f240c9212bbb3a894ef60a0fda81886b44ffc70dd145',
    '41643329d5935ebb7fc5bab564cdfa5c44d73ea1': 'aa4389370b36f3dc30acfca18933e9edca04e33119b2dd66b6a771ef96a71ea6',
    '442ca886314527823ea31fadbcc6e820275a9216': 'f353094428a3a3f9783970021420805b02c5dc1d5079aede3739a21eb2a4dae6',
    '4d5221c5a9a17c556d4f0f8636f42546d979960a': 'fd36ee6a5ae07372bf1a237f10b1375307d3b15d6855abe1ce9415f017a8fceb',
    '4ecdc3838b5085d688590edb456a07a19e81eff2': 'ee980db814857421992aa1f1bec875a10b63e2d0431391a593085c05e2bf6824',
    '6f2629315b499775b7a52a56a51af9f0c9ad23ca': 'a4e2bb975340ac95bbe5fdc5426fa0a02426324d03d4c13b3724d2acb53b00e1',
    '7c3bf917110054fe9755e6658806804b7c498ec3': '0767bb1edd6144ca5f902350e6312e1bd5eb496a0d49b86c1a1d679ebce763f0',
}


class SubtitleResourceRelease:
    """Exact opt-in resource transaction; legacy two-file recovery stays readable."""
    states = frozenset({'prepared', 'stopped', 'installed_0', 'installed_1',
                        'verified', 'committed', 'rolled_back', 'recovery_required'})
    finished = frozenset({'committed', 'rolled_back'})

    def __init__(self, commit, policy, plan, roots, *, control=systemctl,
                 protected=Path('/var/lib/bobtv-backend'),
                 unit=Path('/etc/systemd/system/bobtv-client-subtitles.service'),
                 health=_subtitle_health, pause=time.sleep):
        keys = {'commit', 'archiveSha256', 'unitSha256', 'execStartSha256',
                'preState', 'recoveryAllowed', 'dropIns'}
        four_files = set(plan) == SUBTITLE_LOCAL_RESOURCE_FILES
        guide_files = set(plan) == SUBTITLE_GUIDE_FILES
        scoped_policy = four_files or guide_files
        group = 'subtitle-guide-v1' if guide_files else 'subtitle-local-resources-v1'
        if scoped_policy:
            keys |= {'group', 'expiresUtc', 'workflowRunId'}
        if (not isinstance(commit, str) or not SHA.fullmatch(commit)
                or not isinstance(policy, dict) or set(policy) != keys
                or policy['commit'] != commit
                or any(not isinstance(policy[k], str) or not DIGEST.fullmatch(policy[k])
                       for k in ('archiveSha256', 'unitSha256', 'execStartSha256'))
                or policy['preState'] not in ('active', 'inactive')
                or policy['recoveryAllowed'] is not True
                or not isinstance(policy['dropIns'], dict) or len(policy['dropIns']) > 8
                or frozenset(plan) not in SUBTITLE_RESOURCE_GROUPS
                or scoped_policy and (policy['group'] != group
                    or type(policy['expiresUtc']) is not int or policy['expiresUtc'] <= 0
                    or type(policy['workflowRunId']) is not int or policy['workflowRunId'] <= 0)):
            raise ValueError('exact_subtitle_policy_required')
        for approval in plan.values():
            if (not isinstance(approval, dict) or set(approval) != {'before', 'after'}
                    or not isinstance(approval['before'], list) or len(approval['before']) != 1
                    or not isinstance(approval['before'][0], str)
                    or not DIGEST.fullmatch(approval['before'][0])
                    or not isinstance(approval['after'], str) or not DIGEST.fullmatch(approval['after'])):
                raise ValueError('exact_subtitle_file_approval_required')
        self.commit, self.policy, self.plan, self.roots = commit, policy, plan, roots
        self.control, self.protected, self.unit = control, Path(protected), Path(unit)
        allowed_parents = {self.unit.parent / (self.unit.name + '.d')}
        if self.unit == Path('/etc/systemd/system/bobtv-client-subtitles.service'):
            allowed_parents.add(Path('/etc/systemd/system.control/bobtv-client-subtitles.service.d'))
        for name, value in policy['dropIns'].items():
            if (not isinstance(name, str) or Path(name).parent not in allowed_parents
                    or not re.fullmatch(r'[A-Za-z0-9_-][A-Za-z0-9_.-]*\.conf', Path(name).name)
                    or not isinstance(value, str) or not DIGEST.fullmatch(value)):
                raise ValueError('subtitle_dropin_approval_invalid')
        self.health, self.pause = health, pause
        self.names = sorted(plan)
        self.schema = 2 if scoped_policy else 1
        self.states = type(self).states | ({'installed_2', 'installed_3'} if four_files else set())
        self.directory = self.protected / ('subtitle-resources-' + commit)

    @staticmethod
    def sync(directory):
        fd = os.open(directory, os.O_RDONLY | os.O_NOFOLLOW)
        try: os.fsync(fd)
        finally: os.close(fd)

    def trusted_directory(self, directory, *, private=False):
        info = directory.lstat()
        if (directory.is_symlink() or not stat.S_ISDIR(info.st_mode)
                or info.st_uid != os.geteuid() or info.st_mode & 0o022
                or private and stat.S_IMODE(info.st_mode) != 0o700):
            raise ValueError('untrusted_subtitle_journal_directory')

    @contextmanager
    def locked(self):
        self.trusted_directory(self.protected)
        fd = os.open(self.protected / 'subtitle-resource-activation.lock',
                     os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            info = os.fstat(fd)
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                    or stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1):
                raise ValueError('untrusted_subtitle_journal_lock')
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.sync(self.protected)
            yield
        finally: os.close(fd)

    def binding(self):
        root = self.roots['tools/live_subtitles'].resolve(strict=True)
        info = root.stat()
        return digest(json.dumps([str(root), info.st_dev, info.st_ino]).encode())

    def show(self, field):
        return self.control('show', '--property=' + field, '--value', SUBTITLE_SERVICE)

    def check_unit(self, *, allow_failed=False):
        info = self.unit.lstat()
        loaded_dropins = self.show('DropInPaths').split()
        if sorted(loaded_dropins) != sorted(self.policy['dropIns']):
            raise ValueError('subtitle_unit_binding_drift')
        for name, expected in self.policy['dropIns'].items():
            path = Path(name); details = path.lstat()
            parent = path.parent.lstat()
            if (path.is_symlink() or not stat.S_ISREG(details.st_mode)
                    or details.st_uid != os.geteuid() or details.st_mode & 0o022
                    or details.st_nlink != 1 or details.st_size > 65536
                    or path.parent.is_symlink() or not stat.S_ISDIR(parent.st_mode)
                    or parent.st_uid != os.geteuid() or parent.st_mode & 0o022
                    or digest(path.read_bytes()) != expected):
                raise ValueError('subtitle_unit_binding_drift')
        if (self.unit.is_symlink() or not stat.S_ISREG(info.st_mode)
                or info.st_uid != os.geteuid() or info.st_mode & 0o022 or info.st_nlink != 1
                or digest(self.unit.read_bytes()) != self.policy['unitSha256']
                or self.show('FragmentPath') != str(self.unit)
                or self.show('LoadState') != 'loaded'
                or self.show('TriggeredBy') != ''
                or any(self.show(field) != '' for field in (
                    'Triggers', 'PartOf', 'BindsTo', 'BoundBy', 'ConsistsOf',
                    'PropagatesStopTo', 'StopPropagatedFrom', 'RequiredBy', 'UpheldBy',
                    'OnFailure', 'OnSuccess', 'ExecStartPre', 'ExecStartPost',
                    'ExecStop', 'ExecStopPost', 'ExecCondition'))
                or self.show('NeedDaemonReload') != 'no'
                or self.show('Type') != 'simple'
                or self.show('User') != 'bobtv' or self.show('Group') != 'bobtv'
                or Path(self.show('WorkingDirectory')).resolve(strict=True)
                    != self.roots['tools/live_subtitles'].resolve(strict=True)
                or subtitle_exec_digest(self.show('ExecStart')) != self.policy['execStartSha256']):
            raise ValueError('subtitle_unit_binding_drift')
        state = self.show('ActiveState')
        if state not in (('active', 'inactive', 'failed') if allow_failed else ('active', 'inactive')):
            raise ValueError('subtitle_service_state_unknown')
        return state

    def live(self, name):
        path = target_for(name, self.roots)
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        try:
            info = os.fstat(fd)
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                    or info.st_mode & 0o022 or info.st_nlink != 1):
                raise ValueError('untrusted_subtitle_live_file')
            with os.fdopen(fd, 'rb', closefd=False) as stream: data = read_bounded(stream)
            return path, data, [info.st_uid, info.st_gid], stat.S_IMODE(info.st_mode)
        finally: os.close(fd)

    def state(self, record, phase):
        _route_record(self.directory, record, phase)

    @staticmethod
    def validate_interrupted_record(path):
        # A killed mkstemp/write may leave zero or partial bytes. They carry no
        # recovery authority; validate the private file, then use record.json.
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        try:
            info = os.fstat(fd)
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                    or stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1
                    or not 0 <= info.st_size <= 65536
                    or len(os.read(fd, 65537)) != info.st_size):
                raise ValueError('unsafe_subtitle_interrupted_record')
        finally: os.close(fd)

    def check_history_set(self, directories):
        if 'tools/live_subtitles' in self.roots and self.binding() == _CURRENT_SUBTITLE_BINDING:
            names = {path.name for path in directories}
            if any('subtitle-resources-' + key not in names for key in _PREVIOUS_SUBTITLE_RECORDS):
                raise ValueError('missing_previous_subtitle_history')

    def load_history(self):
        expected = _PREVIOUS_SUBTITLE_RECORDS.get(self.commit)
        if not expected or self.binding() != _CURRENT_SUBTITLE_BINDING:
            return self.load()
        root = _PREVIOUS_SUBTITLE_ROOT
        self.trusted_directory(root)
        if root.resolve(strict=True) != root:
            raise ValueError('unexpected_previous_subtitle_root')
        historic = SubtitleResourceRelease(self.commit, self.policy, self.plan,
            {**self.roots, 'tools/live_subtitles': root}, protected=self.protected, unit=self.unit)
        if historic.binding() != _PREVIOUS_SUBTITLE_BINDING:
            raise ValueError('changed_previous_subtitle_root')
        return historic.load(history_digest=expected)

    def load(self, *, history_digest=None):
        self.trusted_directory(self.directory, private=True)
        expected = {'record.json', 'candidate.tar.gz', *(f'{i}.before' for i in range(len(self.names)))}
        members = list(islice(self.directory.iterdir(), 16))
        if len(members) > 15 or not expected <= {p.name for p in members}:
            raise ValueError('incomplete_subtitle_journal')
        for path in members:
            if path.name not in expected and not re.fullmatch(r'\.record-[A-Za-z0-9_]+', path.name):
                raise ValueError('unknown_subtitle_journal_member')
            if path.name not in expected:
                self.validate_interrupted_record(path)
                continue
            _route_read(path, MAX_FILE * 4 if path.name == 'candidate.tar.gz' else
                        MAX_FILE if path.name.endswith('.before') else 65536)
        raw = _route_read(self.directory / 'record.json', 65536)
        record = json.loads(raw)
        if history_digest is not None and (digest(raw) != history_digest or
                not isinstance(record, dict) or record.get('state') != 'committed'):
            raise ValueError('unexpected_previous_subtitle_record')
        if (not isinstance(record, dict) or set(record) != {
                'schema', 'commit', 'policy', 'binding', 'entries', 'state', 'events'}
                or record['schema'] != self.schema or record['commit'] != self.commit
                or record['policy'] != self.policy or record['binding'] != self.binding()
                or record['state'] not in self.states
                or not isinstance(record['events'], list) or not 1 <= len(record['events']) <= 128
                or record['events'][0] != 'prepared' or record['events'][-1] != record['state']
                or any(s not in self.states for s in record['events'])
                or not isinstance(record['entries'], list) or len(record['entries']) != len(self.names)):
            raise ValueError('invalid_subtitle_journal')
        archive = self.directory / 'candidate.tar.gz'
        if digest(_route_read(archive, MAX_FILE * 4)) != self.policy['archiveSha256']:
            raise ValueError('subtitle_journal_archive_mismatch')
        candidates = read_candidate(archive, self.plan)
        for i, (name, entry) in enumerate(zip(self.names, record['entries'])):
            if (not isinstance(entry, dict) or set(entry) != {'name', 'before', 'after', 'owner', 'mode'}
                    or entry['name'] != name or entry['before'] != self.plan[name]['before'][0]
                    or entry['after'] != self.plan[name]['after']
                    or not isinstance(entry['owner'], list) or len(entry['owner']) != 2
                    or any(type(v) is not int or v < 0 for v in entry['owner'])
                    or type(entry['mode']) is not int or not 0 <= entry['mode'] <= 0o777
                    or digest(_route_read(self.directory / f'{i}.before', MAX_FILE)) != entry['before']
                    or digest(candidates[name]) != entry['after']):
                raise ValueError('subtitle_journal_approval_mismatch')
        return record

    def validate_live(self, record):
        if record['binding'] != self.binding():
            raise ValueError('subtitle_root_changed')
        for entry in record['entries']:
            _, data, owner, mode = self.live(entry['name'])
            if (digest(data) not in (entry['before'], entry['after'])
                    or owner != entry['owner'] or mode != entry['mode']):
                raise ValueError('subtitle_live_state_unknown')

    def stop(self):
        self.check_unit(allow_failed=True)
        self.control('stop', SUBTITLE_SERVICE)
        if self.check_unit() != 'inactive':
            raise RuntimeError('subtitle_consumer_not_stopped')

    def verify(self, record, direction):
        for entry in record['entries']:
            _, data, _, _ = self.live(entry['name'])
            if digest(data) != entry[direction]:
                raise ValueError('subtitle_file_readback_failed')

    def resume(self, record, direction):
        self.validate_live(record)
        self.verify(record, direction)
        if self.policy['preState'] == 'active':
            self.control('start', SUBTITLE_SERVICE)
        if self.check_unit() != self.policy['preState']:
            raise RuntimeError('subtitle_original_state_not_restored')
        if self.policy['preState'] == 'active':
            self.control('is-active', SUBTITLE_SERVICE)
            for _ in range(50):
                if self.health(): break
                self.pause(.2)
            else: raise RuntimeError('subtitle_health_not_restored')

    def restore(self, record):
        # Validate every file before stopping or changing anything.
        self.validate_live(record)
        self.stop()
        for i in reversed(range(len(self.names))):
            self.validate_live(record)
            if self.check_unit() != 'inactive':
                raise RuntimeError('subtitle_exclusion_lost')
            entry = record['entries'][i]
            path, _, _, _ = self.live(entry['name'])
            before = _route_read(self.directory / f'{i}.before', MAX_FILE)
            _route_replace(Change(path, before, before, tuple(entry['owner']), entry['mode']), before)
        self.resume(record, 'before')
        self.state(record, 'rolled_back')

    def recover(self):
        record = self.load()
        self.validate_live(record)
        if record['state'] in self.finished:
            self.verify(record, 'after' if record['state'] == 'committed' else 'before')
            return False
        try: self.restore(record)
        except BaseException:
            self.state(record, 'recovery_required')
            raise
        return True

    def forward_approval(self):
        if self.schema == 2 and self.policy['expiresUtc'] <= time.time():
            raise ValueError('subtitle_approval_expired')

    def run(self, archive, *, recover=False, checkpoint=lambda phase: None):
        with self.locked():
            if not recover: self.forward_approval()
            self.check_unit(allow_failed=recover)
            # Another incomplete transaction blocks a new release, even if its
            # SHA differs. Unknown records remain protected for formal review.
            directories = list(islice(self.protected.glob('subtitle-resources-*'), 129))
            if len(directories) > 128: raise ValueError('subtitle_journal_scan_limit')
            self.check_history_set(directories)
            for directory in directories:
                if directory != self.directory:
                    self.trusted_directory(directory, private=True)
                    record = json.loads(_route_read(directory / 'record.json', 65536))
                    try:
                        prior_plan = {e['name']: {'before': [e['before']], 'after': e['after']}
                                      for e in record['entries']}
                        prior = SubtitleResourceRelease(record['commit'], record['policy'], prior_plan,
                            self.roots, control=self.control, protected=self.protected,
                            unit=self.unit, health=self.health, pause=self.pause)
                        if prior.directory != directory: raise ValueError('subtitle_journal_name_mismatch')
                        record = prior.load_history()
                    except (KeyError, TypeError, AttributeError):
                        raise ValueError('invalid_subtitle_prior_journal') from None
                    if record['state'] not in self.finished:
                        raise ValueError('subtitle_unreconciled_transaction')
            if recover:
                if not self.directory.exists(): raise ValueError('subtitle_recovery_record_missing')
                return self.recover()
            if self.directory.exists() or self.directory.is_symlink():
                record = self.load()
                if record['state'] == 'committed':
                    self.verify(record, 'after')
                    return False
                raise ValueError('subtitle_unreconciled_transaction')
            if self.check_unit() != self.policy['preState']:
                raise ValueError('subtitle_prestate_changed')
            prepare(archive, self.plan, self.roots)
            with Path(archive).open('rb') as stream: raw = stream.read(MAX_FILE * 4 + 1)
            if len(raw) > MAX_FILE * 4 or digest(raw) != self.policy['archiveSha256']:
                raise ValueError('subtitle_archive_policy_mismatch')
            temporary = Path(tempfile.mkdtemp(prefix='.subtitle-initializing-', dir=self.protected))
            entries = []
            for i, name in enumerate(self.names):
                _, data, owner, mode = self.live(name)
                entries.append(dict(name=name, before=digest(data), after=self.plan[name]['after'], owner=owner, mode=mode))
                with (temporary / f'{i}.before').open('xb') as out:
                    os.fchmod(out.fileno(), 0o600); out.write(data); out.flush(); os.fsync(out.fileno())
            with (temporary / 'candidate.tar.gz').open('xb') as out:
                os.fchmod(out.fileno(), 0o600); out.write(raw); out.flush(); os.fsync(out.fileno())
            record = dict(schema=self.schema, commit=self.commit, policy=self.policy, binding=self.binding(), entries=entries)
            _route_record(temporary, record, 'prepared')
            self.sync(temporary)
            os.rename(temporary, self.directory); self.sync(self.protected)
            record = self.load()
            stopping_started = False
            try:
                checkpoint('prepared')
                self.validate_live(record)
                self.forward_approval()
                if self.check_unit() != self.policy['preState']:
                    raise ValueError('subtitle_prestate_changed')
                stopping_started = True
                self.stop(); self.state(record, 'stopped'); checkpoint('stopped')
                candidates = read_candidate(self.directory / 'candidate.tar.gz', self.plan)
                for i, entry in enumerate(record['entries']):
                    self.forward_approval()
                    self.validate_live(record)
                    if self.check_unit() != 'inactive': raise RuntimeError('subtitle_exclusion_lost')
                    path, before, _, _ = self.live(entry['name'])
                    _route_replace(Change(path, before, candidates[entry['name']], tuple(entry['owner']), entry['mode']), candidates[entry['name']])
                    self.state(record, 'installed_' + str(i)); checkpoint('installed_' + str(i))
                self.forward_approval()
                self.verify(record, 'after'); self.state(record, 'verified'); checkpoint('verified')
                self.forward_approval()
                self.resume(record, 'after'); checkpoint('resumed')
                self.forward_approval()
                self.state(record, 'committed')
            except BaseException:
                if not stopping_started:
                    self.state(record, 'rolled_back')
                    raise
                try: self.restore(record)
                except BaseException:
                    self.state(record, 'recovery_required')
                    raise RuntimeError('subtitle_recovery_requires_formal_resume')
                raise
            return True


def activate_subtitle_resources(archive, plan, roots, commit, policy, *, recover=False):
    return SubtitleResourceRelease(commit, policy, plan, roots).run(archive, recover=recover)


@contextmanager
def subtitle_history_barrier(plan, roots, consumers):
    """Keep other approved writers/consumers out of unfinished subtitle recovery."""
    if (SUBTITLE_SERVICE not in consumers
            and not any(name.startswith('tools/live_subtitles/') for name in plan)):
        yield
        return
    # This probe grants no policy or write authority. Reuse the exact trusted
    # journal-directory and mutex checks, then hold the lock through completion.
    probe = SubtitleResourceRelease.__new__(SubtitleResourceRelease)
    probe.protected = SUBTITLE_JOURNAL_ROOT
    with probe.locked():
        directories = list(islice(probe.protected.glob('subtitle-resources-*'), 129))
        if len(directories) > 128:
            raise ValueError('subtitle_journal_scan_limit')
        probe.roots = roots
        probe.check_history_set(directories)
        for directory in directories:
            try:
                probe.trusted_directory(directory, private=True)
                record = json.loads(_route_read(directory / 'record.json', 65536))
                plan_before = {entry['name']: {'before': [entry['before']], 'after': entry['after']}
                               for entry in record['entries']}
                prior = SubtitleResourceRelease(record['commit'], record['policy'], plan_before,
                    roots, protected=probe.protected)
                if prior.directory != directory:
                    raise ValueError('subtitle_journal_name_mismatch')
                record = prior.load_history()
            except (OSError, ValueError, TypeError, KeyError, AttributeError):
                raise ValueError('subtitle_transaction_state_unknown') from None
            if record['state'] not in prior.finished:
                raise ValueError('subtitle_unreconciled_transaction')
        yield


def activate(archive, plan, roots, *, control=systemctl, jobs=JOBS, consumers=CONSUMERS,
             recover=False, subtitle_policy=None, release_sha=None):
    if subtitle_policy is not None and frozenset(plan) not in SUBTITLE_RESOURCE_GROUPS:
        raise ValueError('exact_subtitle_group_required')
    if frozenset(plan) in SUBTITLE_RESOURCE_GROUPS:
        return activate_subtitle_resources(archive, plan, roots, release_sha,
                                          subtitle_policy, recover=recover)
    if ROUTE_RECOVERY_FILES.intersection(plan):
        if recover:
            raise ValueError('route_recovery_explicit_recovery_plan_required')
        return activate_route_recovery(archive, plan, roots)
    if set(plan) == EPG_FOLLOWUP_FILES:
        # Only the source-search oneshot calls the changed planning/review paths.
        # Leave website, subtitle playback and all unrelated timers untouched.
        jobs = tuple(job for job in jobs if job == 'bobtv-epg-source-discovery')
        consumers = ()
    # Validate the candidate before consulting any unrelated recovery state.
    # Repeat under the barrier before writing to detect changes while waiting.
    prepare(archive, plan, roots)
    with subtitle_history_barrier(plan, roots, consumers):
        if not prepare(archive, plan, roots) and not recover:
            return
        timers = [name + '.timer' for name in jobs]
        workers = [name + '.service' for name in jobs]
        running = {unit for unit in [*timers, *consumers]
                   if control('show', '--property=ActiveState', '--value', unit) in ('active', 'activating', 'reloading')}
        restart = [unit for unit in consumers if recover or unit in running]
        resume = [unit for unit in timers if unit in running or (
            recover and control('show', '--property=UnitFileState', '--value', unit) in ('enabled', 'enabled-runtime')
        )]
        installed = []

        def units(action, selected):
            if selected:
                control(action, *selected)

        try:
            units('stop', timers)
            units('stop', workers)
            units('stop', consumers)
            for change in prepare(archive, plan, roots):
                installed.append(change)
                replace(change, change.replacement)
                with change.path.open('rb') as file:
                    if read_bounded(file) != change.replacement:
                        raise ValueError('installed_file_verification_failed')
            units('start', restart)
            for unit in restart:
                units('is-active', [unit])
            units('start', resume)
        except BaseException as failure:
            try:
                units('stop', timers)
                units('stop', workers)
                units('stop', consumers)
                for change in reversed(installed):
                    replace(change, change.previous)
                units('start', restart)
                for unit in restart:
                    units('is-active', [unit])
                units('start', resume)
            except BaseException as recovery:
                raise RuntimeError('backend_recovery_failed_redeploy_approved_sha') from recovery
            raise failure



def _native_route_control(action, *arguments):
    return subprocess.check_output(['systemctl', action, *arguments], text=True, timeout=15).strip()


class NativeRouteMaintenance:
    """Single existing oneshot, unchanged timer rules, protected recovery prestate."""
    service = 'bobtv-route-recovery.service'
    timer = 'bobtv-route-recovery.timer'

    def __init__(self, commit, policy, roots, *, control=_native_route_control,
                 paths=None, clock=time.monotonic, sleep=time.sleep):
        if not SHA.fullmatch(commit) or not isinstance(policy, dict) or set(policy) != {
                'serviceSha256', 'timerSha256', 'workerUid', 'workerGid', 'workerMode', 'workerDevice', 'workerInode'}:
            raise ValueError('invalid_native_route_policy')
        if any(not isinstance(policy[k], str) or not DIGEST.fullmatch(policy[k])
               for k in ('serviceSha256', 'timerSha256')):
            raise ValueError('invalid_native_route_policy')
        if any(type(policy[k]) is not int or policy[k] < 0
               for k in ('workerUid', 'workerGid', 'workerMode', 'workerDevice', 'workerInode')) or policy['workerMode'] != 0o600:
            raise ValueError('invalid_native_route_policy')
        self.commit, self.policy, self.roots = commit, policy, roots
        self.control, self.clock, self.sleep = control, clock, sleep
        self.paths = paths or {
            'service': Path('/etc/systemd/system') / self.service,
            'timer': Path('/etc/systemd/system') / self.timer,
            'worker': Path('/var/lib/bobtv/route-recovery-worker.lock'),
            'protected': Path('/var/lib/bobtv-backend')}
        if paths is None and roots['website'].resolve() != Path('/opt/bobtv/site'):
            raise ValueError('unexpected_native_route_site')
        self.fd = None
        self.state_path = self.paths['protected'] / ('route-recovery-maintenance-' + commit + '.json')

    def show(self, unit, field):
        return self.control('show', '--property=' + field, '--value', unit)

    def check_units(self):
        for label, unit, digest_key in [('service', self.service, 'serviceSha256'),
                                        ('timer', self.timer, 'timerSha256')]:
            path = self.paths[label]
            info = path.lstat()
            if (path.is_symlink() or not stat.S_ISREG(info.st_mode)
                    or info.st_uid != os.geteuid() or info.st_mode & 0o022
                    or digest(path.read_bytes()) != self.policy[digest_key]
                    or self.show(unit, 'FragmentPath') != str(path)
                    or self.show(unit, 'DropInPaths') != ''
                    or self.show(unit, 'NeedDaemonReload') != 'no'):
                raise ValueError('native_route_unit_drift')
        if (self.show(self.timer, 'Triggers') != self.service
                or self.show(self.service, 'TriggeredBy') != self.timer
                or self.show(self.service, 'Type') != 'oneshot'
                or self.show(self.service, 'User') != 'bobtv'
                or self.show(self.service, 'Group') != 'bobtv'
                or self.show(self.service, 'WorkingDirectory') != str(self.roots['website'])
                or ('argv[]=/opt/bobtv/venv/bin/python /opt/bobtv/site/channel_route_recovery.py --limit 1 ;'
                    not in self.show(self.service, 'ExecStart'))):
            raise ValueError('native_route_binding_drift')

    def persist(self, state, phase):
        state['phase'] = phase
        state.setdefault('events', []).append(phase)
        fd, scratch = tempfile.mkstemp(prefix='.route-maintenance-', dir=self.paths['protected'])
        try:
            with os.fdopen(fd, 'wb') as out:
                os.fchmod(out.fileno(), 0o600)
                out.write(json.dumps(state, sort_keys=True).encode())
                out.flush()
                os.fsync(out.fileno())
            os.replace(scratch, self.state_path)
            fd = os.open(self.paths['protected'], os.O_RDONLY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        finally:
            Path(scratch).unlink(missing_ok=True)

    def original_state(self):
        protected = self.paths['protected']
        info = protected.lstat()
        if (protected.is_symlink() or not stat.S_ISDIR(info.st_mode)
                or info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700):
            raise ValueError('unsafe_native_route_state_directory')
        records = list(islice(protected.glob('route-recovery-maintenance-*.json'), 65))
        if len(records) > 64:
            raise ValueError('native_route_state_limit')
        for path in records:
            if path != self.state_path:
                other = json.loads(_route_read(path, 65536))
                if other.get('phase') != 'resumed':
                    raise ValueError('other_native_route_maintenance_pending')
        if self.state_path.exists() or self.state_path.is_symlink():
            state = json.loads(_route_read(self.state_path, 65536))
            if (set(state) != {'schema', 'commit', 'policy', 'timerActive', 'timerEnabled', 'phase', 'events'}
                    or state['schema'] != 1 or state['commit'] != self.commit
                    or state['policy'] != self.policy or type(state['timerActive']) is not bool
                    or state['timerEnabled'] not in ('enabled', 'disabled', 'static', 'enabled-runtime')
                    or state['phase'] not in ('prepared', 'paused', 'guarded', 'resumed', 'recovery_required')
                    or not isinstance(state['events'], list) or not 0 < len(state['events']) <= 127
                    or state['events'][-1] != state['phase']
                    or any(x not in ('prepared', 'paused', 'guarded', 'resumed', 'recovery_required') for x in state['events'])):
                raise ValueError('invalid_native_route_prestate')
            if state['phase'] != 'resumed':
                return state
        timer = self.show(self.timer, 'ActiveState')
        enabled = self.show(self.timer, 'UnitFileState')
        if timer not in ('active', 'inactive') or enabled not in ('enabled', 'disabled', 'static', 'enabled-runtime'):
            raise ValueError('unknown_native_route_prestate')
        return dict(schema=1, commit=self.commit, policy=self.policy,
                    timerActive=timer == 'active', timerEnabled=enabled, events=[])

    def reconcile_pending(self, expected):
        # Native prestate can precede creation of any byte transaction.
        if not self.state_path.exists() and not self.state_path.is_symlink():
            return False
        state = json.loads(_route_read(self.state_path, 65536))
        self.original_state()  # Validate the protected record before any action.
        if state['phase'] == 'resumed':
            return False
        with _route_scope(self.roots) as root:
            if any(r[1]['state'] not in _ROUTE_FINISHED for r in _route_records(root, self.roots)):
                raise ValueError('native_route_byte_recovery_required_first')
            with self():
                path = target_for('website/channel_route_recovery.py', self.roots)
                found = digest(path.read_bytes())
                if found not in expected or not self.verify(found):
                    raise ValueError('native_route_recovery_bytes_unapproved')
        return True

    def lock_matches(self):
        info = os.fstat(self.fd)
        path = self.paths['worker']
        current = path.lstat()
        if (path.is_symlink() or not stat.S_ISREG(info.st_mode)
                or (info.st_dev, info.st_ino) != (current.st_dev, current.st_ino)
                or (info.st_dev, info.st_ino) != (self.policy['workerDevice'], self.policy['workerInode'])
                or info.st_uid != self.policy['workerUid'] or info.st_gid != self.policy['workerGid']
                or stat.S_IMODE(info.st_mode) != self.policy['workerMode']):
            raise ValueError('native_route_worker_lock_drift')

    def assert_exclusive(self):
        self.check_units()
        if self.fd is None:
            raise ValueError('native_route_guard_not_held')
        self.lock_matches()
        if (self.show(self.service, 'ActiveState') != 'inactive'
                or self.show(self.timer, 'ActiveState') != 'inactive'):
            raise ValueError('native_route_guard_state_changed')

    def verify(self, expected):
        self.assert_exclusive()
        path = target_for('website/channel_route_recovery.py', self.roots)
        return digest(path.read_bytes()) == expected

    @contextmanager
    def __call__(self):
        self.check_units()
        state = self.original_state()
        # Persist the exact prestate before touching runtime state.
        self.persist(state, 'prepared')
        try:
            if self.show(self.timer, 'ActiveState') == 'active':
                self.control('stop', self.timer)
            if self.show(self.timer, 'ActiveState') != 'inactive':
                raise ValueError('native_route_timer_not_paused')
            self.persist(state, 'paused')
            deadline = self.clock() + 185
            while self.show(self.service, 'ActiveState') in ('active', 'activating', 'deactivating', 'reloading'):
                if self.clock() >= deadline:
                    raise TimeoutError('native_route_oneshot_drain_timeout')
                self.sleep(0.25)
            if self.show(self.service, 'ActiveState') != 'inactive':
                raise ValueError('native_route_service_not_inactive')
            self.fd = os.open(self.paths['worker'], os.O_RDONLY | os.O_NOFOLLOW)
            fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.lock_matches()
            self.check_units()
            self.persist(state, 'guarded')
            yield
        finally:
            try:
                self.check_units()
                if self.fd is not None:
                    self.lock_matches()
                if self.show(self.timer, 'UnitFileState') != state['timerEnabled']:
                    raise ValueError('native_route_enabled_state_changed')
                current = self.show(self.timer, 'ActiveState')
                if current == 'inactive' and state['timerActive']:
                    self.control('start', self.timer)
                elif current != ('active' if state['timerActive'] else 'inactive'):
                    raise ValueError('native_route_timer_restore_ambiguous')
                if self.show(self.timer, 'ActiveState') != ('active' if state['timerActive'] else 'inactive'):
                    raise ValueError('native_route_timer_restore_failed')
                self.persist(state, 'resumed')
            except BaseException:
                self.persist(state, 'recovery_required')
                raise
            finally:
                if self.fd is not None:
                    os.close(self.fd)
                    self.fd = None


def recover_native_route_recovery(plan, roots, native):
    if set(plan) != ROUTE_RECOVERY_FILES:
        raise ValueError('route_recovery_exact_group_required')
    before = plan['website/channel_route_recovery.py']['before']
    after = plan['website/channel_route_recovery.py']['after']
    if (not isinstance(before, list) or len(before) != 1
            or not isinstance(before[0], str) or not DIGEST.fullmatch(before[0])
            or not isinstance(after, str) or not DIGEST.fullmatch(after)):
        raise ValueError('exact_route_recovery_direction_required')
    changed = recover_route_recovery(plan, roots, maintenance=native,
                                    verify=lambda: native.verify(before[0]))
    return changed or native.reconcile_pending({before[0], after})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('commit')
    parser.add_argument('archive', type=Path)
    parser.add_argument('--recover', action='store_true')
    parser.add_argument('--config', type=Path, default=Path('/etc/bobtv/backend-release.json'))
    args = parser.parse_args()
    if not SHA.fullmatch(args.commit):
        parser.error('invalid_commit')
    with args.config.open('r') as file:
        info = os.fstat(file.fileno())
        if info.st_uid != 0 or info.st_mode & 0o022 or args.config.is_symlink():
            parser.error('approval_config_must_be_root_owned')
        config = json.load(file)
    plan = config['releases'][args.commit]
    roots = {'website': Path(config['site']), 'tools/live_subtitles': Path(config['subtitles'])}
    jobs = config['jobs']
    if (not isinstance(jobs, list) or len(jobs) != len(set(jobs)) or
            not set(jobs) <= set(JOBS) or not {'bobtv-data-backup', 'bobtv-prune'} <= set(jobs)):
        parser.error('invalid_backend_job_list')

    def terminate(_signal, _frame):
        raise SystemExit('backend_activation_interrupted')

    require_production_dependencies(plan, roots['website'])
    signal.signal(signal.SIGTERM, terminate)
    with Path('/var/lib/bobtv-backend/backend-activation.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if set(plan) == ROUTE_RECOVERY_FILES:
            policy = config.get('route_recovery', {}).get(args.commit)
            if policy is None:
                raise ValueError('native_route_approval_required')
            native = NativeRouteMaintenance(args.commit, policy, roots)
            if args.recover:
                recover_native_route_recovery(plan, roots, native)
            else:
                activate_route_recovery(args.archive, plan, roots, maintenance=native,
                    verify=lambda: native.verify(plan['website/channel_route_recovery.py']['after']))
        else:
            activate(args.archive, plan, roots, jobs=jobs, recover=args.recover,
                     release_sha=args.commit,
                     subtitle_policy=config.get('subtitle_resources', {}).get(args.commit))


if __name__ == '__main__':
    main()
