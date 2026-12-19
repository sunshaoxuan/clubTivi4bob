"""When each scheduled catalogue and guide job ran, and what it changed.

The existing jobs stay as they are. Their units start through this wrapper, which
runs the job unchanged, passes its output and exit code on, and stores the figures
from its last JSON line:

  python maintenance_log.py run JOB -- python job.py --options

/admin reads ``overview``. Recording never fails a job.
"""
import json
import os
import signal
import sqlite3
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path

DAY = 86400
KEEP = 30 * DAY
COUNTS = ('routesAdded', 'routesRemoved', 'channelsAdded', 'channelsRemoved')
# Order on the page: (job, label, usual seconds between runs, schedule shown).
JOBS = (
    ('public-sources', '抓取公开播放列表', 3600, '每小时检查，每个来源 6 小时更新一次'),
    ('route-supply', '搜寻新线路和新频道', 2 * 3600, '每 2 小时'),
    ('route-leads', '已核准线路入库', 120, '每 2 分钟'),
    ('route-liveness', '检测线路信号', 1800, '每 30 分钟一批，约 6 小时一轮'),
    ('catalog', '复核并发布目录', 1800, '每 30 分钟'),
    ('epg-schedules', '更新节目单', 60, '每分钟一批'),
    ('epg-publisher', '发布节目单', 60, '每分钟检查，最多 30 分钟发布一次'),
    ('epg-public-guides', '更新公开节目单', 300, '每 5 分钟读到期的来源并逐台比对，每个来源 3 至 24 小时更新一次'),
    ('epg-guide-index', '搜寻公开节目单来源和台名对照', DAY, '每天一次'),
    ('epg-guide-search', '在 GitHub 搜寻新的节目单来源', 3600, '每小时搜一组关键词，通过比对的自动导入，两周后复查'),
    ('epg-site-guides', '读取电视台和运营商网站的节目表', 3600, '每小时检查，每个网站 10 小时读一次'),
    ('epg-provider-discovery', '匹配节目单（官方服务）', 60, '每分钟一批'),
    ('epg-source-discovery', '搜寻节目单来源', 120, '每 2 分钟一批'),
    ('epg-runtime-health', '节目单健康检查', 600, '每 10 分钟'),
)


def data_dir():
    return Path(os.environ.get('BOBTV_DATA_DIR', '/var/lib/bobtv'))


@contextmanager
def database(directory=None):
    # Its own directory, so units limited to the guide folder need only this one added.
    folder = Path(directory or data_dir()) / 'maintenance'
    folder.mkdir(mode=0o750, parents=True, exist_ok=True)
    conn = sqlite3.connect(folder / 'runs.sqlite3', timeout=10)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute('PRAGMA journal_mode=WAL')
        conn.execute('''CREATE TABLE IF NOT EXISTS runs (id INTEGER PRIMARY KEY, job TEXT NOT NULL,
            started INTEGER NOT NULL, finished INTEGER, state TEXT NOT NULL, figures TEXT NOT NULL DEFAULT '{}')''')
        conn.execute('CREATE INDEX IF NOT EXISTS runs_job ON runs(job,started)')
        # Channels with a published schedule, at the end of each day and for each country.
        conn.execute('''CREATE TABLE IF NOT EXISTS guide_coverage (day TEXT NOT NULL, country TEXT NOT NULL,
            covered INTEGER NOT NULL, listed INTEGER NOT NULL, PRIMARY KEY(day,country))''')
        with conn:
            yield conn
    finally:
        conn.close()


def figures(job, result):
    """The numbers worth keeping from one job's result."""
    def number(key, source=result):
        value = source.get(key)
        return int(value) if isinstance(value, (int, float)) else 0

    if job == 'public-sources':
        sources = [s for s in result.get('sources') or [] if isinstance(s, dict)]
        return {'refreshed': sum(s.get('status') == 'ok' for s in sources), 'failed': sum(s.get('status') == 'failed' for s in sources),
                'newRoutes': sum(number('new', s) for s in sources)}
    if job == 'route-supply':
        return {k: number(k) for k in ('repositories', 'candidates', 'tested', 'playing', 'routesOnline', 'channelsOnline', 'toReview')}
    if job == 'route-leads':
        return {k: number(k) for k in ('added', 'withdrawn', 'skipped')}
    if job == 'route-liveness':
        failing = ('gone', 'no_host', 'no_signal', 'unreachable')
        return {'checked': number('checked'), 'ok': number('ok'), 'failing': sum(number(k) for k in failing),
                'denied': number('denied'), **({} if result.get('state') == 'checked' else {'note': str(result.get('state'))[:60]})}
    if job == 'catalog':
        changes = result.get('changes') if isinstance(result.get('changes'), dict) else {}
        return {'checked': number('checked'), 'withheld': number('withheld'), 'published': int(result.get('published') is True),
                'channels': number('channelCount'), 'routes': number('routeCount'), **changes}
    if job == 'epg-schedules':
        coverage = result.get('coverage') if isinstance(result.get('coverage'), dict) else {}
        return {'updated': number('changedChannels'), 'failed': number('failedChannels'), 'covered': number('currentAndFutureChannels', coverage)}
    if job == 'epg-publisher':
        # Without the count the publisher could not read its own state; do not show that as a loss.
        known = {'channels': number('lastPublishedChannelCount')} if 'lastPublishedChannelCount' in result else {}
        waiting = result.get('state') in ('failed', 'held', 'deferred')
        return {'published': int(result.get('published') is True), **known, **({'note': str(result.get('error'))[:60]} if waiting else {})}
    if job == 'epg-public-guides':
        return {'covered': number('coveredChannels'), 'failed': number('failedGuides'),
                **{k: number(k) for k in ('guidesRead', 'matched', 'newChannels', 'updatedChannels', 'disputed', 'unconfirmed')},
                **({'note': str(result.get('sourceId'))[:60] + ' ' + str(result['error'])[:60]} if result.get('error') else {})}
    if job == 'epg-guide-index':
        errors = result.get('errors') or []
        return {k: number(k) for k in ('guides', 'newGuides', 'newNames')} | ({'note': '、'.join(map(str, errors))[:60]} if errors else {})
    if job == 'epg-guide-search':
        return {**{k: number(k) for k in ('repositories', 'filesRead', 'added', 'dropped', 'guides')},
                **({'note': str(result['error'])[:60]} if result.get('error') else {})}
    if job == 'epg-site-guides':
        return {**{k: number(k) for k in ('pages', 'channels', 'programmes')},
                **({'note': str(result.get('site'))[:30] + ' ' + str(result['error'])[:60]} if result.get('error') else {})}
    if job == 'epg-provider-discovery':
        return {'examined': number('examined'), 'newMappings': number('newMappings')}
    if job == 'epg-source-discovery':
        return {'searched': len(result.get('processedChannels') or []), 'sourcesRead': number('sourceBodiesRead')}
    if job == 'epg-runtime-health':
        return {'issues': len(result.get('issues') or []), **({} if result.get('state') == 'healthy' else {'note': str(result.get('state'))[:60]})}
    return {}


def record_coverage(coverage, directory=None, now=None):
    """Keep today's figures: {country: [channels with a schedule, channels in the catalogue]}."""
    day = time.strftime('%Y-%m-%d', time.gmtime(now))
    try:
        rows = [(day, str(country)[:2], int(covered), int(listed)) for country, (covered, listed) in coverage.items()]
        with database(directory) as conn:
            conn.execute('DELETE FROM guide_coverage WHERE day=?', (day,))
            conn.executemany('INSERT INTO guide_coverage VALUES(?,?,?,?)', rows)
    except (OSError, sqlite3.Error, TypeError, ValueError, AttributeError) as error:
        print(f'maintenance_log: not recorded ({type(error).__name__})', file=sys.stderr)


def guide_coverage(conn, now):
    """Coverage by day, and by country compared with a week ago or the first day known."""
    days = [dict(row) for row in conn.execute('''SELECT day,sum(covered) AS covered,sum(listed) AS listed FROM guide_coverage
        GROUP BY day ORDER BY day DESC LIMIT 30''')][::-1]
    if not days:
        return {'days': [], 'countries': [], 'since': None}
    week = time.strftime('%Y-%m-%d', time.gmtime(now - 7 * DAY))
    since = max((d['day'] for d in days if d['day'] <= week), default=days[0]['day'])
    before = dict(tuple(r) for r in conn.execute('SELECT country,covered FROM guide_coverage WHERE day=?', (since,)))
    return {'days': days, 'since': since, 'countries': [{**dict(row), 'before': before.get(row['country'], 0)} for row in conn.execute(
        'SELECT country,covered,listed FROM guide_coverage WHERE day=? ORDER BY listed DESC,country', (days[-1]['day'],))]}


def last_json(text):
    for line in reversed(text.splitlines()):
        if line.startswith('{'):
            try:
                value = json.loads(line)
            except ValueError:
                continue
            return value if isinstance(value, dict) else {}
    return {}


def _write(directory, query, values):
    try:
        with database(directory) as conn:
            return conn.execute(query, values).lastrowid
    except (OSError, sqlite3.Error) as error:
        print(f'maintenance_log: not recorded ({type(error).__name__})', file=sys.stderr)
        return None


def run(job, command, directory=None):
    started = int(time.time())
    _write(directory, "UPDATE runs SET state='interrupted',finished=started WHERE job=? AND state='running'", (job,))
    row = _write(directory, "INSERT INTO runs(job,started,state) VALUES(?,?,'running')", (job, started))
    stopped = []
    child = subprocess.Popen(command, stdout=subprocess.PIPE)

    def stop(number, _):
        stopped.append(number)
        child.send_signal(number)
    signal.signal(signal.SIGTERM, stop)
    output = child.stdout.read().decode('utf-8', 'replace')
    code = child.wait()
    sys.stdout.write(output)
    sys.stdout.flush()
    result = last_json(output)
    state = 'interrupted' if stopped else 'failed' if code else 'ok'
    # A run that only found another one working says nothing new; keep the earlier one visible.
    if state == 'ok' and result.get('state') in ('already_running', 'busy', 'waiting_for_lock'):
        _write(directory, 'DELETE FROM runs WHERE id=?', (row,))
    else:
        _write(directory, 'UPDATE runs SET finished=?,state=?,figures=? WHERE id=?',
               (int(time.time()), state, json.dumps(figures(job, result), ensure_ascii=False), row))
        _write(directory, 'DELETE FROM runs WHERE job=? AND started<?', (job, started - KEEP))
    if job == 'epg-publisher' and result.get('coverage'):
        record_coverage(result['coverage'], directory)
    return 128 + stopped[0] if stopped else code if code >= 0 else 128 - code


def published(changes, directory=None):
    """Keep one catalogue publication that changed something, whichever job or page made it."""
    if any(changes.get(k) for k in COUNTS):
        now = int(time.time())
        _write(directory, "INSERT INTO runs(job,started,finished,state,figures) VALUES('publication',?,?,'ok',?)",
               (now, now, json.dumps(changes, ensure_ascii=False)))
        _write(directory, "DELETE FROM runs WHERE job='publication' AND started<?", (now - KEEP,))


def overview(directory=None, now=None):
    """Each job's latest runs and its totals over 24 hours, then what was published."""
    now = int(time.time()) if now is None else now
    if not (Path(directory or data_dir()) / 'maintenance' / 'runs.sqlite3').is_file():
        return {'jobs': [], 'changes': [], 'day': {}, 'guide': None, 'coverage': None}
    jobs = []
    with database(directory) as conn:
        for job, label, interval, schedule in JOBS:
            last = conn.execute("SELECT * FROM runs WHERE job=? AND state<>'running' ORDER BY started DESC LIMIT 1", (job,)).fetchone()
            rows = conn.execute("SELECT state,figures FROM runs WHERE job=? AND started>=? AND state<>'running'", (job, now - DAY)).fetchall()
            recent = conn.execute("SELECT * FROM runs WHERE job=? AND state<>'running' ORDER BY started DESC LIMIT 20", (job,)).fetchall()
            totals = {}
            for row in rows:
                for key, value in json.loads(row['figures']).items():
                    if isinstance(value, int):
                        totals[key] = totals.get(key, 0) + value
            jobs.append({'job': job, 'label': label, 'schedule': schedule,
                         'started': last['started'] if last else None, 'finished': last['finished'] if last else None,
                         'state': last['state'] if last else None, 'figures': json.loads(last['figures']) if last else {},
                         'recent': [{'started': r['started'], 'finished': r['finished'], 'state': r['state'],
                                     'figures': json.loads(r['figures'])} for r in recent],
                         'runs': len(rows), 'failures': sum(row['state'] != 'ok' for row in rows), 'totals': totals,
                         # Three missed turns, with room for a run that takes long.
                         'late': bool(last) and now - (last['finished'] or last['started']) > 3 * interval + 1800})
        changes = [{'finished': row['finished'], **json.loads(row['figures'])} for row in
                   conn.execute("SELECT finished,figures FROM runs WHERE job='publication' ORDER BY started DESC,id DESC LIMIT 12")]
        day = [json.loads(row[0]) for row in conn.execute("SELECT figures FROM runs WHERE job='publication' AND started>=?", (now - DAY,))]
        counts = [value['channels'] for row in conn.execute(
            "SELECT figures FROM runs WHERE job='epg-publisher' AND started>=? AND state='ok' ORDER BY started,id", (now - DAY,))
            if 'channels' in (value := json.loads(row[0]))]
        coverage = guide_coverage(conn, now)
    return {'jobs': jobs, 'changes': changes, 'day': {k: sum(value.get(k, 0) for value in day) for k in COUNTS},
            'coverage': coverage,
            # Channels with a schedule in the guide that clients download, now and over 24 hours.
            'guide': {'channels': counts[-1], 'dayHigh': max(counts), 'dayLow': min(counts)} if counts else None}


if __name__ == '__main__':
    if len(sys.argv) < 5 or sys.argv[1] != 'run' or sys.argv[3] != '--':
        sys.exit(__doc__)
    sys.exit(run(sys.argv[2], sys.argv[4:]))
