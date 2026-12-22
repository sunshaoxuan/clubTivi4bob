#!/usr/bin/python3
"""Install only files authorized by the host's pinned backend release plan."""
from itertools import islice
from contextlib import contextmanager
import argparse
from dataclasses import dataclass
import fcntl
import hashlib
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


def activate(archive, plan, roots, *, control=systemctl, jobs=JOBS, consumers=CONSUMERS, recover=False):
    if ROUTE_RECOVERY_FILES.intersection(plan):
        if recover:
            raise ValueError('route_recovery_explicit_recovery_plan_required')
        return activate_route_recovery(archive, plan, roots)
    if set(plan) == EPG_FOLLOWUP_FILES:
        # Only the source-search oneshot calls the changed planning/review paths.
        # Leave website, subtitle playback and all unrelated timers untouched.
        jobs = tuple(job for job in jobs if job == 'bobtv-epg-source-discovery')
        consumers = ()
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
            activate(args.archive, plan, roots, jobs=jobs, recover=args.recover)


if __name__ == '__main__':
    main()
