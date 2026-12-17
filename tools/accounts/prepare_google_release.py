"""Offline preparation for a manually approved website maintenance handoff.

This tool cannot install, access a server, invoke systemctl or grant approval.
All baseline evidence must come from the existing formal publishing role.
"""
import argparse
import gzip
import hashlib
import io
import json
from pathlib import Path
import re
import subprocess
import tarfile
import zlib

FILES = ('website/accounts.py', 'website/account_web.html', 'website/account_web.js',
         'website/account_admin_link.html', 'website/route_lead_review.py',
         'website/route_lead_review.html', 'website/route_lead_review.js')
SHA = re.compile(r'[0-9a-f]{40}')
HASH = re.compile(r'[0-9a-f]{64}')
MAX_FILE = 2 * 1024 * 1024


def digest(data):
    return hashlib.sha256(data).hexdigest()


def pack(files):
    out = io.BytesIO()
    with gzip.GzipFile(fileobj=out, mode='wb', mtime=0) as gz:
        with tarfile.open(fileobj=gz, mode='w') as tf:
            for name, data in sorted(files.items()):
                member = tarfile.TarInfo(name)
                member.size, member.mode = len(data), 0o644
                tf.addfile(member, io.BytesIO(data))
    return out.getvalue()


def unpack(blob, allowed):
    if len(blob) > MAX_FILE * len(FILES):
        raise ValueError('archive_limit')
    result = {}
    with tarfile.open(fileobj=io.BytesIO(blob), mode='r:gz') as tf:
        for member in tf:
            if (member.name not in allowed or member.name in result or not member.isfile()
                    or member.mode != 0o644 or not 0 < member.size <= MAX_FILE):
                raise ValueError('invalid_archive_member')
            result[member.name] = tf.extractfile(member).read(MAX_FILE + 1)
    if set(result) != set(allowed):
        raise ValueError('incomplete_archive')
    return result


def build(repo, sha):
    if not SHA.fullmatch(sha):
        raise ValueError('invalid_commit')
    files = {}
    for name in FILES:
        result = subprocess.run(['git', '-C', str(repo), 'show', sha + ':' + name],
                                capture_output=True, timeout=10, check=False)
        if result.returncode or not 0 < len(result.stdout) <= MAX_FILE:
            raise ValueError('source_file_unavailable')
        files[name] = result.stdout
    archive = pack(files)
    return archive, {'source_commit': sha, 'archive_sha256': digest(archive),
                     'files': {name: digest(data) for name, data in files.items()},
                     'production_approved': False, 'production_modified': False}


def preflight(manifest, archive, baseline, recovery, repo):
    """Validate technical evidence only. A valid result never authorizes execution."""
    if not isinstance(manifest, dict) or not isinstance(baseline, dict):
        raise ValueError('evidence_missing')
    sha = manifest.get('source_commit')
    if not isinstance(sha, str) or not SHA.fullmatch(sha):
        raise ValueError('invalid_commit')
    if baseline.get('source_commit') != sha or baseline.get('archive_sha256') != digest(archive):
        raise ValueError('candidate_not_bound')
    candidate = unpack(archive, FILES)
    if manifest.get('archive_sha256') != digest(archive) or manifest.get('files') != {n:digest(v) for n,v in candidate.items()}:
        raise ValueError('candidate_hash_mismatch')
    _, trusted = build(repo, sha)
    if trusted['files'] != manifest['files']:
        raise ValueError('source_identity_mismatch')
    # There is no install path. Receipt identifiers are for later independent
    # human verification; accepting a string never claims that verification.
    for key in ('formal_role_receipt', 'exclusive_maintenance_receipt', 'secure_recovery_receipt', 'safe_login_recovery_receipt'):
        if not isinstance(baseline.get(key), str) or not baseline[key].strip():
            raise ValueError('prerequisite_unknown')
    if baseline.get('consumers') != ['bobtv.service']:
        raise ValueError('service_scope_unverified')
    if baseline.get('website_state') not in ({'active':'active','sub':'running'}, {'active':'inactive','sub':'dead'}):
        raise ValueError('original_state_unknown')
    if not isinstance(baseline.get('unit_sha256'), str) or not HASH.fullmatch(baseline['unit_sha256']):
        raise ValueError('unit_identity_unknown')
    if baseline.get('start_path_unchanged') is not True or baseline.get('other_consumers_excluded') is not True:
        raise ValueError('loading_scope_unknown')
    before = baseline.get('files')
    if not isinstance(before, dict) or set(before) != set(FILES):
        raise ValueError('baseline_file_set')
    required_old = set()
    for name, info in before.items():
        if (not isinstance(info, dict) or set(info) != {'exists','sha256','uid','gid','mode'}
                or type(info.get('exists')) is not bool):
            raise ValueError('baseline_unknown')
        if any(type(info.get(k)) is not int or info[k] < 0 for k in ('uid','gid','mode')) or info['mode'] > 0o777:
            raise ValueError('metadata_unknown')
        if info['exists']:
            if not isinstance(info.get('sha256'), str) or not HASH.fullmatch(info['sha256']):
                raise ValueError('baseline_unknown')
            required_old.add(name)
        elif info.get('sha256') is not None:
            raise ValueError('absence_not_proven')
    meta = baseline.get('config_metadata')
    if (not isinstance(meta, dict) or set(meta) != {'uid','gid','mode'} or any(type(meta.get(k)) is not int or meta[k] < 0 for k in ('uid','gid','mode'))
            or meta['mode'] > 0o777):
        raise ValueError('config_metadata_unknown')
    flag = baseline.get('public_flag')
    if not isinstance(flag, dict) or set(flag) != {'exists','value'} or type(flag.get('exists')) is not bool:
        raise ValueError('flag_unknown')
    if (flag['exists'] and type(flag.get('value')) is not bool) or (not flag['exists'] and flag.get('value') is not None):
        raise ValueError('flag_unknown')
    if not isinstance(baseline.get('recovery_sha256'), str) or baseline['recovery_sha256'] != digest(recovery):
        raise ValueError('recovery_not_bound')
    old = unpack(recovery, required_old)
    if any(digest(old[n]) != before[n]['sha256'] for n in required_old):
        raise ValueError('recovery_hash_mismatch')
    return {'status':'technical_preflight_only', 'source_commit':sha,
            'files':len(FILES), 'production_approved':False, 'production_modified':False,
            'service_restore':baseline['website_state'],
            'public_flag_restore':flag,
            'recovery':{n:before[n] for n in FILES},
            'approval_and_real_state_recheck':'required_by_existing_official_website_role'}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('build','preflight'))
    parser.add_argument('--repo', type=Path, default=Path(__file__).resolve().parents[2])
    parser.add_argument('--commit')
    parser.add_argument('--directory', type=Path, required=True)
    parser.add_argument('--baseline', type=Path)
    parser.add_argument('--recovery', type=Path)
    args = parser.parse_args()
    try:
        if args.action == 'build':
            archive, manifest = build(args.repo, args.commit or '')
            # Existing handoffs are never overwritten.
            args.directory.mkdir(mode=0o700, parents=True, exist_ok=False)
            (args.directory/'candidate.tar.gz').write_bytes(archive)
            (args.directory/'manifest.json').write_text(json.dumps(manifest,indent=2)+'\n')
            print(json.dumps({'status':'local_candidate_only','source_commit':manifest['source_commit'],'files':len(FILES),'production_modified':False}))
        else:
            if args.baseline is None or args.recovery is None:
                raise ValueError('evidence_missing')
            print(json.dumps(preflight(json.loads((args.directory/'manifest.json').read_text()),
                (args.directory/'candidate.tar.gz').read_bytes(), json.loads(args.baseline.read_text()), args.recovery.read_bytes(), args.repo)))
    except (ValueError, OSError, tarfile.TarError, EOFError, zlib.error, subprocess.SubprocessError, TypeError, KeyError):
        # No paths, original exceptions, baselines or tokens in failure output.
        print(json.dumps({'status':'blocked','reason':'invalid_or_missing_handoff_evidence','production_modified':False}))
        return 2
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
