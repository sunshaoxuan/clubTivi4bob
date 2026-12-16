"""Keep one idle connection to the EPG database open.

SQLite removes the -wal and -shm files when the last connection closes. The EPG
API and the subtitle service see the directory read-only and cannot recreate
them, so every open fails until a writer returns. One idle connection keeps the
files in place. It holds no transaction, so checkpoints and writers proceed.
"""
import sqlite3
import time

URI = 'file:/var/lib/bobtv/epg/epg.sqlite3?mode=rw'
held = None
while True:
    try:
        fresh = sqlite3.connect(URI, uri=True, timeout=10, isolation_level=None)
        fresh.execute('SELECT count(*) FROM sqlite_master').fetchone()
    except sqlite3.Error as error:
        print('open failed:', error, flush=True)
        time.sleep(5)
        continue
    # Open before closing, so the files never lose their last holder. Reopening
    # also follows a database file that was replaced by a restore.
    if held is not None:
        held.close()
    held = fresh
    time.sleep(60)
