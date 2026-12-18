"""Point the live site's Firebase settings at BobTV's dedicated project.

The deployed accounts.py (commit 19f358a2) reads the public Firebase Web SDK
settings and the project ID it verifies ID tokens against from
/etc/bobtv/accounts.json. This tool replaces only those four values, keeps
every other field, owner and mode, and backs the file up first. No code,
service or administrator e-mail allowlist changes; config() rereads the file
on each request, so no restart is needed.
"""
import argparse
import json
import shlex
import subprocess
import sys

HOST = 'ccnode.briconbric.com'
# Public Web SDK identifiers of the dedicated project, not credentials.
FIREBASE = {
    'firebase_api_key': 'AIzaSyBpNnKAXfbgvQ9JrGoVRVl3kbEmn7mV1gU',
    'firebase_auth_domain': 'bobtv-8c79f.firebaseapp.com',
    'firebase_project_id': 'bobtv-8c79f',
    'firebase_app_id': '1:905968561683:web:fbb2e72f540d69a93f99e6',
}
EXPECTED_ADMINS = "ADMINS = frozenset({'sunsx@outlook.com', 'sunshaoxuan@gmail.com'})"

# Runs on the server as root: argv = config path, site dir, backup root, dry-run flag.
UPDATE = r'''
import datetime,hashlib,json,os,secrets,shutil,sys
from pathlib import Path
path,site,backups,dry=Path(sys.argv[1]),Path(sys.argv[2]),Path(sys.argv[3]),sys.argv[4]=='1'
payload=json.load(sys.stdin);incoming,admins=payload['fields'],payload['admins']
if set(incoming)!={'firebase_api_key','firebase_auth_domain','firebase_project_id','firebase_app_id'}:raise ValueError('unexpected fields')
source=(site/'accounts.py').read_text(encoding='utf-8')
if admins not in source or "c.get('firebase_project_id')" not in source:raise ValueError('unexpected live accounts.py')
raw=path.read_bytes();values=json.loads(raw);before={k:values.get(k) for k in incoming}
result={'before':before['firebase_project_id'],'after':incoming['firebase_project_id'],'changed':before!=incoming,'dryRun':dry}
if dry or before==incoming:print(json.dumps(result));sys.exit()
stamp=datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%dT%H%M%SZ')
folder=backups/('firebase-bobtv-8c79f-'+stamp);folder.mkdir(mode=0o700,parents=True)
backup=folder/'accounts.json';shutil.copy2(path,backup);os.chmod(backup,0o600)
files={n:hashlib.sha256((site/n).read_bytes()).hexdigest() for n in ('accounts.py','route_lead_review.py','route_lead_review.js','route_lead_review.html','admin_console.py','admin_console.html','admin_console.js') if (site/n).is_file()}
(folder/'manifest.json').write_text(json.dumps({'accountsJsonSha256':hashlib.sha256(raw).hexdigest(),'siteFiles':files,'before':before},indent=2),encoding='utf-8')
st=path.stat();values.update(incoming)
temporary=path.with_name('.accounts-firebase-'+secrets.token_hex(8))
fd=os.open(temporary,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
try:
 with os.fdopen(fd,'w',encoding='utf-8') as output:json.dump(values,output)
 hasattr(os,'chown') and os.chown(temporary,st.st_uid,st.st_gid);os.chmod(temporary,st.st_mode&0o777);os.replace(temporary,path)
finally:
 temporary.unlink(missing_ok=True)
result.update(backup=str(folder),restartRequired=False);print(json.dumps(result))
'''


def remote_command(config='/etc/bobtv/accounts.json', site='/opt/bobtv/site',
                   backups='/var/lib/bobtv/deployment-backups', dry_run=False):
    args = ' '.join(shlex.quote(a) for a in (config, site, backups, '1' if dry_run else '0'))
    return 'python3 -c ' + shlex.quote(UPDATE) + ' ' + args


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--key', required=True, help='SSH private key for root@' + HOST)
    parser.add_argument('--dry-run', action='store_true')
    args = parser.parse_args()
    payload = json.dumps({'fields': FIREBASE, 'admins': EXPECTED_ADMINS})
    result = subprocess.run(['ssh', '-i', args.key, '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=15',
                             'root@' + HOST, remote_command(dry_run=args.dry_run)],
                            input=payload, text=True, capture_output=True)
    if result.returncode:
        # The remote error never includes config contents; print only its last line.
        print('Firebase setup failed: ' + (result.stderr.strip().splitlines() or ['?'])[-1], file=sys.stderr)
        sys.exit(1)
    print(result.stdout.strip())


if __name__ == '__main__':
    main()
