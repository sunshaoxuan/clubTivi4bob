"""Run daily to enforce diagnostic retention without relying on new uploads."""

import time

from app import _database, _prune
from source_registry import DATA, REPORT_DB, REPORT_TTL
from source_candidates import DATABASE as CANDIDATE_DB, prune as prune_candidates
import sqlite3

with _database() as connection:
    _prune(connection, int(time.time()))

with sqlite3.connect(DATA / REPORT_DB) as connection:
    connection.execute("DELETE FROM reports WHERE received <= ?", (int(time.time()) - REPORT_TTL,))
    connection.execute("DELETE FROM rate_limits WHERE window < ?", (int(time.time()) // 3600 - 1,))

with sqlite3.connect(DATA / CANDIDATE_DB) as connection:
    prune_candidates(connection, int(time.time()))

# Hold the publication lease while resolving the authoritative active version.
from contextlib import closing
import json

from epg_store import active_manifest
from snapshot_retention import collect


def active_channel_digest():
    manifest = DATA / 'channel-catalog' / 'manifest.json'
    if manifest.is_file():
        return json.loads(manifest.read_bytes())['sha256']
    return None


def active_epg_digest():
    database = DATA / 'epg' / 'epg.sqlite3'
    if not database.is_file():
        return None
    with closing(sqlite3.connect(database.resolve().as_uri() + '?mode=ro', uri=True)) as conn:
        manifest = active_manifest(conn)
    if not manifest:
        return None
    listed = manifest.get('channelList')
    return (manifest['sha256'], *([listed['sha256']] if listed else []))


print(json.dumps({
    'channelCatalog': collect(DATA / 'channel-catalog', active_channel_digest),
    'epg': collect(DATA / 'epg' / 'public', active_epg_digest),
}, sort_keys=True))
