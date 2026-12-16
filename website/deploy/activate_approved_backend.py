#!/usr/bin/python3
"""Install only files authorized by the host's pinned backend release plan."""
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
    for prefix, names in (('website', SITE), ('tools/live_subtitles', SUBTITLES)):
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


def activate(archive, plan, roots, *, control=systemctl, jobs=JOBS, consumers=CONSUMERS, recover=False):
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
        activate(args.archive, plan, roots, jobs=jobs, recover=args.recover)


if __name__ == '__main__':
    main()
