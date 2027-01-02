"""Deploy the scheduled route and guide jobs to ccnode, with backup and rollback.

Every installed byte comes from COMMIT, which must already be on origin/main. The
deployment refuses unless the server still holds the files of --previous and none
of the new ones. accounts.py and app.py are not touched.

  python tools/deploy_route_maintenance.py --key KEY --commit COMMIT [--dry-run]
  python tools/deploy_route_maintenance.py --key KEY --rollback BACKUP_DIR
"""
import argparse
import hashlib
import io
import json
import shlex
import subprocess
import sys
import tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HOST = 'root@ccnode.briconbric.com'
PREVIOUS = '0dcee2f0'  # what the server runs now; raise it after each deployment
# Files the server took from another commit. Empty this after a deployment has replaced them.
LIVE = {}
CATALOG = ('route_liveness.py', 'process_channel_inventory.py', 'public_source_catalog.py', 'add_route_leads.py')
WEBSITE = ('admin_console.py', 'admin_console.html', 'admin_console.js', 'admin_console.css',
           'route_lead_review.py', 'route_lead_review.js', 'route_lead_review.css')
EPG = ('epg_catalog.py', 'epg_programme_pack.py', 'prune.py', 'snapshot_retention.py', 'epg_coverage.py', 'epg_coverage_gaps.py', 'epg_discovery.py', 'epg_guide_index.py', 'epg_guide_search.py', 'epg_pluto.py', 'epg_provider_auto.py',
       'epg_public_guides.py', 'epg_publish_worker.py', 'epg_rakuten.py', 'epg_rotation_observation.py', 'epg_route_binding.py',
       'epg_runtime_health.py', 'epg_schedule_worker.py', 'epg_site_guides.py', 'epg_ingest.py', 'epg_title_rules.py', 'epg_store.py')
GATED = ('source-discovery', 'discovery', 'provider-discovery', 'publisher', 'schedules', 'runtime-health')
RECORDED = ('public-sources', 'route-leads', 'route-liveness', 'catalog', 'epg-schedules', 'epg-publisher',
            'epg-provider-discovery', 'epg-source-discovery', 'epg-runtime-health')
# Path on the server: path in Git.
FILES = {**{f'/opt/bobtv/site/{n}': f'production/catalog/{n}' for n in CATALOG},
           **{f'/opt/bobtv/site/{n}': f'website/{n}' for n in WEBSITE + EPG},
         '/opt/bobtv/site/maintenance_log.py': 'website/maintenance_log.py',
       '/opt/bobtv/site/epg_subtitle_gate.py': 'website/epg_subtitle_gate.py',
       **{f'/etc/systemd/system/bobtv-epg-{job}.service.d/70-subtitle-gate.conf':
          f'website/deploy/bobtv-epg-{job}.service.d/70-subtitle-gate.conf' for job in GATED},
       '/opt/bobtv/site/route_supply.py': 'production/catalog/route_supply.py',
       **{f'/etc/systemd/system/bobtv-route-supply.{kind}': f'website/deploy/bobtv-route-supply.{kind}' for kind in ('service', 'timer')},
       **{f'/etc/systemd/system/bobtv-route-sample.{kind}': f'website/deploy/bobtv-route-sample.{kind}' for kind in ('service', 'path')},
       **{f'/etc/systemd/system/bobtv-epg-{job}.service': f'website/deploy/bobtv-epg-{job}.service' for job in ('publisher', 'runtime-health')},
       **{f'/etc/systemd/system/bobtv-epg-{job}.{kind}': f'website/deploy/bobtv-epg-{job}.{kind}'
          for job in ('public-guides', 'guide-index', 'guide-search', 'site-guides') for kind in ('service', 'timer')},
       **{f'/etc/systemd/system/bobtv-{job}.service.d/60-maintenance-log.conf':
          f'website/deploy/bobtv-{job}.service.d/60-maintenance-log.conf' for job in RECORDED}}

COMMON = r'''
import datetime,hashlib,json,os,shutil,sqlite3,subprocess,sys,tarfile,time
from pathlib import Path
def call(*a):subprocess.run(a,check=True)
def place(data,target):
 target.parent.mkdir(mode=0o755,exist_ok=True)
 tmp=target.with_name('.'+target.name+'.new');tmp.write_bytes(data);os.chown(tmp,0,0);os.chmod(tmp,0o644);os.replace(tmp,target)
def state(*units):return {u:subprocess.run(['systemctl','is-active',u],capture_output=True,text=True).stdout.strip() for u in units}
def undo(backup):
 m=json.loads((backup/'manifest.json').read_text())
 # A later deployment only replaced these units; only undoing the first one removes them.
 units=[Path(n).name for n in m['new'] if Path(n).name.startswith('bobtv-') and n.endswith(('.timer','.path'))]
 if units:
  subprocess.run(['systemctl','disable','--now',*units],capture_output=True)
  subprocess.run(['systemctl','stop',*[u.rsplit('.',1)[0]+'.service' for u in units]],capture_output=True)
 for n in m['changed']:place((backup/'files'/n.lstrip('/')).read_bytes(),Path(n))
 # The units stop using the wrapper before it is removed.
 for n in sorted(m['new'],key=lambda n:n.startswith('/opt/')):
  if n.startswith('/opt/'):call('systemctl','daemon-reload')
  Path(n).unlink(missing_ok=True)
  if n.endswith('.conf') and not any(Path(n).parent.iterdir()):Path(n).parent.rmdir()
 call('systemctl','daemon-reload');call('systemctl','restart','bobtv.service','bobtv-epg-api.service')
'''

INSTALL = COMMON + r'''
dry=sys.argv[1]=='1'
with tarfile.open(fileobj=sys.stdin.buffer,mode='r|') as t:files={'/'+i.name:t.extractfile(i).read() for i in t}
changed,new=json.loads(files.pop('/expected.json'))
drift=[n for n,h in changed.items() if hashlib.sha256(Path(n).read_bytes()).hexdigest()!=h]
present=[n for n in new if Path(n).exists()]
if drift or present:print(json.dumps({'refused':True,'differs':drift,'alreadyPresent':present}));sys.exit(2)
assert set(files)==set(changed)|set(new)
for n,d in files.items():
 if n.endswith('.py'):compile(d,n,'exec')
if dry:print(json.dumps({'dryRun':True,'previousVerified':len(changed),'new':len(new)}));sys.exit()
backup=Path('/var/lib/bobtv/deployment-backups/route-maintenance-'+datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%dT%H%M%SZ'))
backup.mkdir(mode=0o700,parents=True)
for n in changed:
 (backup/'files'/n.lstrip('/')).parent.mkdir(parents=True,exist_ok=True);shutil.copy2(n,backup/'files'/n.lstrip('/'))
for path in ('channel_inventory.sqlite3','route_lead_review.sqlite3','epg/epg.sqlite3'):
 db=Path(path).name;src=sqlite3.connect(f'file:/var/lib/bobtv/{path}?mode=ro',uri=True,timeout=60);dst=sqlite3.connect(backup/db);src.backup(dst)
 assert dst.execute('PRAGMA quick_check').fetchone()[0]=='ok';dst.close();src.close();os.chmod(backup/db,0o600)
(backup/'manifest.json').write_text(json.dumps({'changed':sorted(changed),'new':sorted(new),
 'installed':{n:hashlib.sha256(d).hexdigest() for n,d in files.items()}},indent=2))
try:
 folder=Path('/var/lib/bobtv/maintenance');folder.mkdir(mode=0o750,exist_ok=True);shutil.chown(folder,'bobtv','bobtv')
 # Modules first, units last: a job that starts meanwhile finds everything it imports.
 for n in sorted(files,key=lambda n:(n.startswith('/etc/'),n not in new,n)):place(files[n],Path(n))
 call('systemd-analyze','verify','/etc/systemd/system/bobtv-route-supply.service','/etc/systemd/system/bobtv-route-supply.timer',
  '/etc/systemd/system/bobtv-route-sample.service','/etc/systemd/system/bobtv-route-sample.path',
  '/etc/systemd/system/bobtv-epg-public-guides.service','/etc/systemd/system/bobtv-epg-public-guides.timer',
  *[f'/etc/systemd/system/bobtv-epg-{j}.service' for j in ('source-discovery','discovery','provider-discovery','publisher','schedules','runtime-health')],
  *[f'/etc/systemd/system/bobtv-epg-{j}.{k}' for j in ('guide-index','guide-search','site-guides') for k in ('service','timer')])
 # A temporary limit set by hand would override the unit's own.
 Path('/run/systemd/system.control/bobtv-epg-publisher.service.d/50-CPUQuota.conf').unlink(missing_ok=True)
 call('systemctl','daemon-reload');call('systemctl','enable','--now','bobtv-route-supply.timer','bobtv-route-sample.path','bobtv-epg-public-guides.timer','bobtv-epg-guide-index.timer','bobtv-epg-guide-search.timer','bobtv-epg-site-guides.timer')
 call('systemctl','restart','bobtv.service','bobtv-epg-api.service');time.sleep(5)
 now=state('bobtv.service','bobtv-epg-api.service','bobtv-route-supply.timer','bobtv-route-sample.path','bobtv-epg-public-guides.timer','bobtv-epg-guide-index.timer','bobtv-epg-guide-search.timer','bobtv-epg-site-guides.timer')
 assert set(now.values())=={'active'},now
except BaseException:
 undo(backup);print(json.dumps({'rolledBack':str(backup)}));raise
print(json.dumps({'backup':str(backup),'files':len(files),**now}))
'''

ROLLBACK = COMMON + r'''
undo(Path(sys.argv[1]));time.sleep(5)
print(json.dumps({'restored':sys.argv[1],**state('bobtv.service')}))
'''


def git_show(commit, path):
    return subprocess.run(['git', '-C', str(ROOT), 'show', f'{commit}:{path}'], check=True, capture_output=True).stdout


def compare(previous):
    """Hashes the server must still hold, and the files it must not have yet."""
    known = set(subprocess.run(['git', '-C', str(ROOT), 'ls-tree', '-r', '--name-only', previous], check=True,
                               capture_output=True, text=True).stdout.splitlines())
    return ({name: hashlib.sha256(git_show(LIVE.get(path, previous), path)).hexdigest() for name, path in FILES.items() if path in known},
            sorted(name for name, path in FILES.items() if path not in known))


def archive(files):
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode='w') as tar:
        for name, data in sorted(files.items()):
            info = tarfile.TarInfo(name.lstrip('/'))
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


def ssh(key, script, *values, data=None):
    # Windows cuts the command off at 8 KB, so anything that grows goes through data.
    command = ' '.join(['python3 -c', shlex.quote(script), *map(shlex.quote, values)])
    return subprocess.run(['ssh', '-i', key, '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=15', HOST, command],
                          input=data, capture_output=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--key', required=True)
    parser.add_argument('--commit')
    parser.add_argument('--previous', default=PREVIOUS)
    parser.add_argument('--dry-run', action='store_true')
    parser.add_argument('--rollback')
    args = parser.parse_args()
    if args.rollback:
        result = ssh(args.key, ROLLBACK, args.rollback)
    else:
        if not args.commit:
            parser.error('--commit is required')
        subprocess.run(['git', '-C', str(ROOT), 'merge-base', '--is-ancestor', args.commit, 'origin/main'], check=True)
        expected, new = compare(args.previous)
        files = {name: git_show(args.commit, path) for name, path in FILES.items()}
        result = ssh(args.key, INSTALL, '1' if args.dry_run else '0',
                     data=archive({**files, 'expected.json': json.dumps([expected, new]).encode()}))
    sys.stdout.write(result.stdout.decode())
    sys.stderr.write(result.stderr.decode()[-2000:])
    sys.exit(result.returncode)


if __name__ == '__main__':
    main()
