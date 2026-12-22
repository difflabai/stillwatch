"""Withdraw a Claude Code card once its session stops waiting. Never open a transcript."""
import json
import os
from pathlib import Path
import sqlite3
import threading
import time

from . import mesh

POLL = 2
MAX_RECORD = 65536


def directory():
    return Path(os.environ.get('CLAUDE_CONFIG_DIR') or Path.home() / '.claude') / 'sessions'


def live(record, proc=Path('/proc')):
    """Records outlive crashed sessions, and process IDs are reused."""
    try:
        stat = (proc / str(int(record['pid'])) / 'stat').read_text()
        return stat.rsplit(')', 1)[1].split()[19] == str(record['procStart'])
    except (OSError, KeyError, ValueError, TypeError, IndexError):
        return False


def load(path):
    if path.stat().st_size > MAX_RECORD:
        raise ValueError('oversized_session_record')
    record = json.loads(path.read_bytes())
    if not isinstance(record, dict):
        raise ValueError('invalid_session_record')
    return record


def find(session):
    """The wait this hook announced: (record path, time it began), or None."""
    for path in directory().glob('*.json'):
        try:
            record = load(path)
        except (OSError, ValueError):
            continue
        if (record.get('sessionId') == session and record.get('status') == 'waiting'
                and type(record.get('statusUpdatedAt')) is int and live(record)):
            return str(path), record['statusUpdatedAt']
    return None


def initialize(db):
    # Local bookkeeping. This table never enters the shared event stream.
    db.execute('CREATE TABLE IF NOT EXISTS claude_waits '
               '(event TEXT PRIMARY KEY, record TEXT NOT NULL, since INTEGER NOT NULL)')


def announced(db, wait):
    with db:
        initialize(db)
    return db.execute('SELECT 1 FROM claude_waits WHERE record=? AND since=?', wait).fetchone() is not None


def remember(db, ident, wait):
    row = db.execute('SELECT event FROM mesh_events WHERE notification=? AND device=?',
                     (ident, mesh.identity(db)[0])).fetchone()
    if row:
        with db:
            initialize(db)
            db.execute('INSERT OR IGNORE INTO claude_waits VALUES (?,?,?)', (row[0], *wait))


def waiting(path, since):
    try:
        record = load(Path(path))
    except FileNotFoundError:
        return False
    except (OSError, ValueError):
        return True  # Possibly mid-write. Decide on a later poll.
    return record.get('status') == 'waiting' and record.get('statusUpdatedAt') == since and live(record)


def withdraw(db):
    """Dismiss our own cards for waits that have ended, here and on paired devices."""
    for event, path, since in db.execute('SELECT event,record,since FROM claude_waits').fetchall():
        if waiting(path, since):
            continue
        row = db.execute('SELECT n.id FROM mesh_events e JOIN notifications n ON e.notification=n.id '
                         'WHERE e.event=? AND n.attention_dismissed=0', (event,)).fetchone()
        if row:
            mesh.dismiss(db, row[0])
        with db:
            db.execute('DELETE FROM claude_waits WHERE event=?', (event,))


def start():
    """Run beside the recorder. An idle poll is one query on an empty table."""
    def run():
        from .history import connect
        while True:
            db = None
            try:
                db = connect()
                with db:
                    initialize(db)
                while True:
                    withdraw(db)
                    time.sleep(POLL)
            except sqlite3.Error as error:
                print('Claude Code status unavailable:', type(error).__name__, 'will retry.', flush=True)
            finally:
                if db:
                    db.close()
            time.sleep(10)

    threading.Thread(target=run, name='claude-status', daemon=True).start()
