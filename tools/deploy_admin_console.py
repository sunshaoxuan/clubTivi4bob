"""Deploy the /admin console to ccnode from one merged commit, with backup and rollback.

Every installed byte comes from Git: the console and route review files from
COMMIT, and accounts.py from the live source commit (19f358a2, administrators by
e-mail allowlist) passed through tools/accounts/admin_console_accounts.py, which
only moves the /admin page into admin_console.py. The deployment refuses unless
the server still holds the expected previous files.

  python tools/deploy_admin_console.py --key KEY --commit COMMIT [--dry-run]
  python tools/deploy_admin_console.py --key KEY --rollback BACKUP_DIR
"""
import argparse
import hashlib
import importlib.util
import io
import json
import shlex
import subprocess
import sys
import tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HOST = 'root@ccnode.briconbric.com'
SITE = '/opt/bobtv/site'
# The server's files before this deployment: route review from PR 67, accounts.py from 19f358a2.
PREVIOUS = {'route_lead_review.py': 'c223d423', 'route_lead_review.js': 'c223d423', 'route_lead_review.css': 'c223d423',
            'accounts.py': '19f358a2'}
FROM_COMMIT = ('admin_console.py', 'admin_console.html', 'admin_console.js', 'admin_console.css',
               'route_lead_review.py', 'route_lead_review.js', 'route_lead_review.css')
NEW_FILES = ('admin_console.py', 'admin_console.html', 'admin_console.js', 'admin_console.css')

INSTALL = r'''
import datetime,hashlib,json,os,shutil,sqlite3,subprocess,sys,tarfile,time
from pathlib import Path
site,expected,dry=Path(sys.argv[1]),json.loads(sys.argv[2]),sys.argv[3]=='1'
now={n:hashlib.sha256((site/n).read_bytes()).hexdigest() for n in expected}
drift={n:now[n] for n in expected if now[n]!=expected[n]}
if drift:print(json.dumps({'refused':'server files differ from the expected previous version','files':sorted(drift)}));sys.exit(2)
present=[n for n in ('admin_console.py','admin_console.html','admin_console.js','admin_console.css') if (site/n).exists()]
if present:print(json.dumps({'refused':'console files already present','files':present}));sys.exit(2)
if dry:print(json.dumps({'dryRun':True,'previousVerified':sorted(expected)}));sys.exit()
stamp=datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%dT%H%M%SZ')
backup=Path('/var/lib/bobtv/deployment-backups/admin-console-'+stamp);(backup/'site').mkdir(mode=0o700,parents=True)
for n in expected:shutil.copy2(site/n,backup/'site'/n)
for db in ('accounts.sqlite3','route_lead_review.sqlite3'):
 src=sqlite3.connect(f'file:/var/lib/bobtv/{db}?mode=ro',uri=True);dst=sqlite3.connect(backup/db);src.backup(dst)
 assert dst.execute('PRAGMA quick_check').fetchone()[0]=='ok';dst.close();src.close();os.chmod(backup/db,0o600)
stage=backup/'stage';stage.mkdir()
with tarfile.open(fileobj=sys.stdin.buffer,mode='r|') as t:t.extractall(stage,filter='data')
subprocess.run(['/opt/bobtv/venv/bin/python','-m','py_compile',*[str(p) for p in stage.glob('*.py')]],check=True)
installed={}
for p in sorted(stage.iterdir()):
 if p.is_file():
  tmp=site/('.'+p.name+'.new');shutil.copyfile(p,tmp);os.chown(tmp,0,0);os.chmod(tmp,0o644);os.replace(tmp,site/p.name)
  installed[p.name]=hashlib.sha256((site/p.name).read_bytes()).hexdigest()
shutil.rmtree(stage)
(backup/'manifest.json').write_text(json.dumps({'previous':expected,'installed':installed,'newFiles':sorted(set(installed)-set(expected))},indent=2))
subprocess.run(['systemctl','restart','bobtv.service'],check=True);time.sleep(4)
state=subprocess.run(['systemctl','is-active','bobtv.service'],capture_output=True,text=True).stdout.strip()
print(json.dumps({'backup':str(backup),'installed':installed,'service':state}))
'''

ROLLBACK = r'''
import json,os,shutil,subprocess,sys,time
from pathlib import Path
site,backup=Path(sys.argv[1]),Path(sys.argv[2])
m=json.loads((backup/'manifest.json').read_text())
for n in m['previous']:
 tmp=site/('.'+n+'.old');shutil.copy2(backup/'site'/n,tmp);os.replace(tmp,site/n)
for n in m['newFiles']:(site/n).unlink(missing_ok=True)
subprocess.run(['systemctl','restart','bobtv.service'],check=True);time.sleep(4)
print(json.dumps({'restored':sorted(m['previous']),'removed':m['newFiles'],
 'service':subprocess.run(['systemctl','is-active','bobtv.service'],capture_output=True,text=True).stdout.strip()}))
'''


def git_show(commit, path):
    return subprocess.run(['git', '-C', str(ROOT), 'show', f'{commit}:{path}'], check=True, capture_output=True).stdout


def build(commit):
    spec = importlib.util.spec_from_file_location('transform', ROOT / 'tools/accounts/admin_console_accounts.py')
    transform = importlib.util.module_from_spec(spec); spec.loader.exec_module(transform)
    files = {name: git_show(commit, 'website/' + name) for name in FROM_COMMIT}
    files['accounts.py'] = transform.transform(git_show(transform.LIVE_SOURCE_COMMIT, 'website/accounts.py').decode()).encode()
    return files


def ssh(key, command, data=None):
    return subprocess.run(['ssh', '-i', key, '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=15', HOST, command],
                          input=data, capture_output=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--key', required=True)
    parser.add_argument('--commit')
    parser.add_argument('--dry-run', action='store_true')
    parser.add_argument('--rollback')
    args = parser.parse_args()
    if args.rollback:
        result = ssh(args.key, 'python3 -c ' + shlex.quote(ROLLBACK) + ' ' + SITE + ' ' + shlex.quote(args.rollback))
    else:
        if not args.commit:
            parser.error('--commit is required')
        subprocess.run(['git', '-C', str(ROOT), 'merge-base', '--is-ancestor', args.commit, 'origin/main'], check=True)
        expected = {name: hashlib.sha256(git_show(commit, 'website/' + name)).hexdigest() for name, commit in PREVIOUS.items()}
        files = build(args.commit)
        archive = io.BytesIO()
        with tarfile.open(fileobj=archive, mode='w') as tar:
            for name, data in sorted(files.items()):
                info = tarfile.TarInfo(name); info.size = len(data); info.mode = 0o644
                tar.addfile(info, io.BytesIO(data))
        print(json.dumps({'commit': args.commit, 'files': {n: hashlib.sha256(d).hexdigest() for n, d in sorted(files.items())}}))
        result = ssh(args.key, 'python3 -c ' + shlex.quote(INSTALL) + ' ' + SITE + ' ' + shlex.quote(json.dumps(expected))
                     + (' 1' if args.dry_run else ' 0'), archive.getvalue())
    sys.stdout.write(result.stdout.decode()); sys.stderr.write(result.stderr.decode()[-2000:])
    sys.exit(result.returncode)


if __name__ == '__main__':
    main()
