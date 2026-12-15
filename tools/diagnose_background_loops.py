#!/usr/bin/env python3
"""Read-only output audit for the route, EPG and subtitle background loops.

Run on the production host as the service user:

    sudo -u bobtv /opt/bobtv/venv/bin/python diagnose_background_loops.py

It opens every SQLite database read-only, sends no network request, starts or
restarts nothing and writes nothing. Output is one JSON document whose
``verdicts`` section states, per loop, whether it is producing results and
the most likely blocking gate. Error strings are restricted to fixed codes.
"""
import argparse
import json
from pathlib import Path
import re
import sqlite3
import subprocess
import time

CODE = re.compile(r'[a-z0-9_:.-]{1,120}')
UNITS = ('bobtv-epg-validator', 'bobtv-epg-schedules', 'bobtv-epg-publisher', 'bobtv-epg-discovery',
         'bobtv-epg-source-discovery', 'bobtv-epg-provider-discovery', 'bobtv-epg-identity-search',
         'bobtv-epg-runtime-health', 'bobtv-route-recovery', 'bobtv-server-worker')
SERVICES = ('bobtv-epg-api', 'bobtv-live-subtitles', 'bobtv-client-subtitles')
DAY = 86400


def safe(value):
    return value if isinstance(value, str) and CODE.fullmatch(value) else ('redacted' if value else None)


def readonly(path):
    path = Path(path)
    if not path.is_file() or path.is_symlink():
        return None
    conn = sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True, timeout=5)
    conn.row_factory = sqlite3.Row
    return conn


def rows(conn, sql, args=()):
    try:
        return [dict(r) for r in conn.execute(sql, args)]
    except sqlite3.Error as exc:
        return [{'queryError': type(exc).__name__}]


def checkpoint(conn, name):
    found = rows(conn, 'SELECT value FROM epg_checkpoints WHERE name=?', (name,))
    try:
        return json.loads(found[0]['value']) if found and 'value' in found[0] else {}
    except (TypeError, ValueError):
        return {}


def systemd():
    names = [u + s for u in UNITS for s in ('.timer', '.service')] + [s + '.service' for s in SERVICES]
    try:
        out = subprocess.run(['systemctl', 'show', *names, '-p', 'Id', '-p', 'LoadState', '-p', 'ActiveState',
                              '-p', 'UnitFileState', '-p', 'Result'], capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return {'error': 'systemctl_unavailable'}
    units = {}
    for block in out.strip().split('\n\n'):
        row = dict(line.split('=', 1) for line in block.splitlines() if '=' in line)
        if 'Id' in row:
            units[row.pop('Id')] = row
    return units


def epg(directory, now):
    conn = readonly(Path(directory) / 'epg.sqlite3')
    if conn is None:
        return {'error': 'epg_database_missing'}, 'unknown: EPG database not found'
    with conn:
        control = checkpoint(conn, 'channel_auto_search_control')
        last = checkpoint(conn, 'channel_auto_search_last_execution')
        report = {
            'approvedMappingsByPolicy': {(r.get('policy') or 'manual_review'): r.get('n') for r in rows(conn,
                "SELECT json_extract(evidence,'$.automaticAdmission') AS policy,count(*) AS n "
                'FROM epg_mapping_approvals WHERE revoked=0 GROUP BY policy')},
            'mappingsApprovedLast7Days': rows(conn, 'SELECT count(*) AS n FROM epg_mapping_approvals '
                                                    'WHERE revoked=0 AND approved_at>?', (now - 7 * DAY,)),
            'channelsWithCurrentProgramme': rows(conn, 'SELECT count(DISTINCT channel_id) AS n FROM epg_programmes '
                                                       'WHERE starts<=? AND stops>?', (now, now)),
            'researchJobsByState': rows(conn, 'SELECT state,count(*) AS n FROM epg_channel_research_jobs '
                                              'WHERE active=1 GROUP BY state ORDER BY n DESC'),
            'researchLastErrors': [{**r, 'last_error': safe(r.get('last_error'))} for r in rows(conn,
                'SELECT last_error,count(*) AS n FROM epg_channel_research_jobs WHERE active=1 '
                'GROUP BY last_error ORDER BY n DESC LIMIT 10')],
            'providerAutoJobs': [{**r, 'last_error': safe(r.get('last_error'))} for r in rows(conn,
                'SELECT state,last_error,count(*) AS n FROM epg_provider_auto_jobs '
                'GROUP BY state,last_error ORDER BY n DESC LIMIT 15')],
            'sourceHealthErrors': [{**r, 'last_error': safe(r.get('last_error'))} for r in rows(conn,
                'SELECT last_error,count(*) AS n FROM source_health WHERE last_error IS NOT NULL '
                'GROUP BY last_error ORDER BY n DESC LIMIT 10')],
            'autoSearchControl': {'safeError': safe(control.get('safeError')),
                                  'upstreamHttpStatus': control.get('upstreamHttpStatus'),
                                  'pausedSinceUtc': control.get('pausedSinceUtc'),
                                  'retryAtUtc': control.get('retryAtUtc'),
                                  'requiresManualAction': control.get('requiresManualAction')},
            'autoSearchLastExecution': {k: last.get(k) for k in ('state', 'checkedAtUtc', 'claimedChannels',
                                        'aiRequestsAttempted', 'newMappings', 'identitiesConfirmedThisRun')},
        }
    paused = bool(control.get('requiresManualAction')) or (control.get('retryAtUtc') or 0) > now
    recent = (report['mappingsApprovedLast7Days'][0] or {}).get('n', 0)
    if paused:
        verdict = ('blocked: AI identity search paused by ' + str(report['autoSearchControl']['safeError'])
                   + ' (HTTP ' + str(control.get('upstreamHttpStatus')) + '); identity search, evidence review '
                   'and publisher admission all depend on it')
    elif not recent:
        verdict = 'idle: no new mapping in 7 days; check researchLastErrors and providerAutoJobs'
    else:
        verdict = f'producing: {recent} mappings approved in 7 days'
    return report, verdict


def routes(data_dir, site_dir, now):
    profiles_path = Path(site_dir) / 'channel_route_recovery_profiles.json'
    try:
        profiles = json.loads(profiles_path.read_text())['channels']
    except (OSError, ValueError, KeyError, TypeError):
        profiles = None
    publishable = None if profiles is None else sum(
        1 for p in profiles if p.get('identityVerified') is True and p.get('publicationAllowed') is True
        and p.get('approvedDocuments') and p.get('mediaHosts'))
    conn = readonly(Path(data_dir) / 'server_tasks.sqlite3')
    report = {'profiles': None if profiles is None else len(profiles), 'publishableProfiles': publishable}
    if conn is not None:
        with conn:
            report['recoverJobsByState'] = rows(conn, "SELECT state,count(*) AS n FROM jobs WHERE kind='recover' "
                                                      'GROUP BY state ORDER BY n DESC')
            report['recoverErrorCodes'] = [{**r, 'error_code': safe(r.get('error_code'))} for r in rows(conn,
                "SELECT error_code,count(*) AS n FROM jobs WHERE kind='recover' AND updated>? "
                'GROUP BY error_code ORDER BY n DESC LIMIT 10', (now - 7 * DAY,))]
            added = rows(conn, "SELECT count(*) AS n FROM jobs WHERE kind='recover' AND updated>? "
                               "AND json_extract(result,'$.added')>0", (now - 7 * DAY,))
            report['recoveriesWithAddedRoutesLast7Days'] = added[0].get('n') if added else None
    if not publishable:
        verdict = ('blocked: no channel profile has identityVerified+publicationAllowed+approvedDocuments+'
                   'mediaHosts, so can_publish() rejects every candidate')
    elif not report.get('recoveriesWithAddedRoutesLast7Days'):
        verdict = 'idle: publishable profiles exist but no route added in 7 days'
    else:
        verdict = 'producing'
    return report, verdict


def subtitles(epg_directory, now):
    conn = readonly(Path(epg_directory) / 'epg.sqlite3')
    if conn is None:
        return {'error': 'epg_database_missing'}, 'unknown'
    with conn:
        current = rows(conn, """SELECT p.source_id,count(DISTINCT p.channel_id) AS channels,
              sum(json_extract(p.provenance,'$.movieId') IS NOT NULL) AS with_movie_id
            FROM epg_programmes p JOIN epg_mapping_approvals a ON a.channel_id=p.channel_id AND a.revoked=0
            WHERE p.starts<=? AND p.stops>? GROUP BY p.source_id ORDER BY channels DESC LIMIT 40""", (now, now))
    report = {'currentProgrammesBySource': current,
              'note': 'Subtitles follow EPG: only a current programme with a resolvable film identity can be '
                      'searched. The 8922 live service is fixed to Action Movies UK service 6065.'}
    official = sum(r.get('channels', 0) or 0 for r in current if str(r.get('source_id', '')).startswith('rakuten-'))
    verdict = (f'limited by EPG: {official} channel(s) currently carry an official Rakuten movie identity; '
               'other channels rely on unique-title IMDb lookup')
    return report, verdict


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--data-dir', default='/var/lib/bobtv')
    parser.add_argument('--site-dir', default='/opt/bobtv/site')
    args = parser.parse_args()
    now = int(time.time())
    epg_report, epg_verdict = epg(Path(args.data_dir) / 'epg', now)
    route_report, route_verdict = routes(args.data_dir, args.site_dir, now)
    subtitle_report, subtitle_verdict = subtitles(Path(args.data_dir) / 'epg', now)
    print(json.dumps({'checkedAtUtc': now, 'units': systemd(),
                      'verdicts': {'epg': epg_verdict, 'routes': route_verdict, 'subtitles': subtitle_verdict},
                      'epg': epg_report, 'routes': route_report, 'subtitles': subtitle_report},
                     ensure_ascii=False, indent=2, default=str))


if __name__ == '__main__':
    main()
