"""Use the installed server AI transport and shared budget for pending routes."""
import argparse
import fcntl
import json
import time

from catalog_inventory import DATA, database
from channel_ai_matching import run_batch
from channel_matching import migrate
from process_channel_inventory import process


def needs_replay(data_dir):
    with database(data_dir) as conn:
        migrate(conn)
        return conn.execute(
            "SELECT 1 FROM catalog_ai_decisions a JOIN catalog_channel_routes m ON m.digest=a.digest "
            "JOIN catalog_channels c ON c.id=m.channel_id "
            "JOIN routes r ON r.digest=a.digest WHERE a.state='accepted' AND (m.state='pending' OR c.group_name LIKE '其他%') "
            "AND a.signature=m.signature AND r.blocked=0 AND r.deleted=0 "
            "AND r.manual_name=0 AND r.manual_category=0 AND r.merge_id IS NULL AND r.transferred=0 LIMIT 1"
        ).fetchone() is not None


def run(batches=4):
    # Production already provides this transport, config and shared request budget.
    from server_worker import ai, config, write_state, error_code
    DATA.mkdir(parents=True, exist_ok=True)
    with (DATA / 'pending-channel-ai.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return {'state': 'busy'}
        results = []
        status = {'state': 'running', 'startedAt': int(time.time()), 'batches': results}
        path = DATA / 'pending-channel-ai-status.json'
        try:
            settings = config()
            model = settings['model']
            status['model'] = model
            # Retry publication after a prior process stopped after committing AI hints.
            if needs_replay(DATA):
                process(DATA, limit=0)
            write_state(path, status)
            for _ in range(batches):
                result = run_batch(DATA, model, lambda content, task: ai(content, task, settings))
                results.append(result)
                if result['accepted']:
                    result['publication'] = process(DATA, limit=0)
                write_state(path, status)
                if not result['groups'] or result.get('errorCode'):
                    break
            status['state'] = 'waiting' if results and results[-1].get('errorCode') else 'idle'
        except Exception as exc:
            status.update(state='error', errorCode=error_code(exc))
        status['finishedAt'] = int(time.time())
        write_state(path, status)
        return status


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--batches', type=int, default=4)
    options = parser.parse_args()
    print(json.dumps(run(max(1, min(options.batches, 8))), ensure_ascii=False))
