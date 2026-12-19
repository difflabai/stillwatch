"""Read-only listener for Codex's existing local app-server. Never resume a thread."""
import json
import os
from pathlib import Path
import threading
import time
import uuid

from . import agents, mesh, routing


def socket_path():
    home = Path(os.environ.get('CODEX_HOME') or Path.home() / '.codex')
    return home / 'app-server-control/app-server-control.sock'


def waiting(status):
    if status.get('type') == 'active':
        flags = status.get('activeFlags', [])
        if 'waitingOnApproval' in flags:
            return 'approval'
        if 'waitingOnUserInput' in flags:
            return 'question'
    return None


class Tracker:
    """One card per wait. Reconnection must not resurrect a dismissed prompt."""
    def __init__(self, db, policy):
        self.db = db
        self.policy = policy
        self.pending = {}
        db.execute('CREATE TABLE IF NOT EXISTS codex_waits '
                   '(thread_key TEXT PRIMARY KEY, kind TEXT NOT NULL, event TEXT, native INTEGER NOT NULL)')
        self.active = {key: (kind, event, native) for key, kind, event, native in
                       db.execute('SELECT thread_key,kind,event,native FROM codex_waits')}

    def update(self, thread, status, project=''):
        key = agents.digest(thread)
        kind = waiting(status)
        if key in self.active:
            if self.active[key][0] == kind:
                return
            self.resolve(key)
        if not kind:
            self.pending.pop(key, None)
        elif key not in self.pending or self.pending[key][0] != kind:
            self.pending[key] = (kind, time.time(), project)

    def resolve(self, key):
        # Only withdraw our own synthetic card. A terminal notification may
        # have come from another session, so leave its handling to the user.
        _, event, native = self.active[key]
        row = self.db.execute('SELECT n.id FROM mesh_events e JOIN notifications n '
                              'ON e.notification=n.id WHERE e.event=? AND n.attention_dismissed=0',
                              (event,)).fetchone()
        if row and not native:
            mesh.dismiss(self.db, row[0])
        with self.db:
            self.db.execute('DELETE FROM codex_waits WHERE thread_key=?', (key,))
        del self.active[key]

    def reconcile(self, loaded):
        for key in self.active.keys() - {agents.digest(t) for t in loaded}:
            self.resolve(key)

    def flush(self):
        for key, (kind, started, project) in list(self.pending.items()):
            # Prefer the richer native notification when it is already here.
            # A question answered immediately shouldn't interrupt the user.
            if time.time() - started < 2:
                continue
            event = self.native_prompt(kind, started)
            native = bool(event)
            if not native:
                ident = agents.record_request(self.db, self.policy, 'codex', kind, key,
                                              uuid.uuid4().hex, project)
                if ident is not None:
                    row = self.db.execute('SELECT event FROM mesh_events WHERE notification=?',
                                          (ident,)).fetchone()
                    event = row[0] if row else None
            with self.db:
                self.db.execute('INSERT OR REPLACE INTO codex_waits VALUES (?,?,?,?)',
                                (key, kind, event, native))
            self.active[key] = (kind, event, native)
            del self.pending[key]

    def native_prompt(self, kind, started):
        device = mesh.identity(self.db)[0]
        rows = self.db.execute(
            "SELECT n.app,n.title,MIN(e.event) FROM notifications n JOIN mesh_events e ON e.notification=n.id "
            "WHERE n.category='agent' AND n.received>=? AND e.device=? GROUP BY n.id ORDER BY n.id DESC",
            (started - 1, device))
        linked = {event for _, event, native in self.active.values() if native}
        for app, title, event in rows:
            if event in linked or mesh.app_name(app) not in routing.TERMINALS:
                continue
            title = routing.normalized(title)
            if kind == 'question' and title.startswith(('question:', 'plan mode prompt:')):
                return event
            if kind == 'approval' and title.startswith(('approval requested', 'codex wants to edit ')):
                return event
        return None


def listen(ws, tracker, connected):
    """Bootstrap with metadata-only reads, then consume status broadcasts."""
    sequence = 0
    updates = []

    def receive(timeout):
        message = json.loads(ws.recv(timeout=timeout))
        if message.get('method') == 'thread/status/changed':
            params = message['params']
            updates.append((params['threadId'], params['status']))
        return message

    def rpc(method, params):
        nonlocal sequence
        sequence += 1
        ws.send(json.dumps({'method': method, 'id': sequence, 'params': params}))
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            message = receive(max(0, deadline - time.monotonic()))
            if message.get('id') == sequence and 'method' not in message:
                if 'error' in message:
                    raise RuntimeError('codex_metadata_unavailable')
                return message['result']
        raise TimeoutError

    rpc('initialize', {'clientInfo': {'name': 'stillwatch', 'version': '1'}})
    ws.send(json.dumps({'method': 'initialized', 'params': {}}))
    loaded = set()
    cursor = None
    while True:
        page = rpc('thread/loaded/list', {'limit': 100, 'cursor': cursor})
        loaded.update(page['data'])
        cursor = page.get('nextCursor')
        if not cursor:
            break
    tracker.reconcile(loaded)
    projects = {}
    for thread in loaded:
        try:
            metadata = rpc('thread/read', {'threadId': thread, 'includeTurns': False})['thread']
        except RuntimeError:
            # An ephemeral thread may disappear during enumeration.
            continue
        projects[thread] = Path(metadata.get('cwd') or '').name
        tracker.update(thread, metadata['status'], projects[thread])
        del metadata
    connected.set()
    print(f'Codex status connected ({len(loaded)} loaded sessions).', flush=True)
    while True:
        for thread, status in updates:
            if thread not in projects and waiting(status):
                try:
                    metadata = rpc('thread/read', {'threadId': thread, 'includeTurns': False})['thread']
                    projects[thread] = Path(metadata.get('cwd') or '').name
                    del metadata
                except RuntimeError:
                    projects[thread] = ''
            if status.get('type') == 'notLoaded':
                projects.pop(thread, None)
            tracker.update(thread, status, projects.get(thread, ''))
        updates.clear()
        tracker.flush()
        try:
            receive(0.5 if tracker.pending else 30)
        except TimeoutError:
            pass  # websockets handles ping and connection timeouts


def start(policy):
    """Run off the recorder's UI loop. No new daemon or public port is created."""
    connected = threading.Event()

    def run():
        from .history import connect
        try:
            from websockets.sync.client import unix_connect
        except ImportError:
            print('Codex status needs the optional websockets package.', flush=True)
            return
        reported = None
        while True:
            db = None
            try:
                with unix_connect(str(socket_path()), open_timeout=4, close_timeout=2,
                                  proxy=None) as ws:
                    db = connect()
                    listen(ws, Tracker(db, policy), connected)
            except Exception as error:
                name = type(error).__name__
                if connected.is_set() or name != reported:
                    print('Codex status unavailable:', name, 'will retry.', flush=True)
                    reported = name
            finally:
                connected.clear()
                if db:
                    db.close()
            time.sleep(10)

    threading.Thread(target=run, name='codex-status', daemon=True).start()
    return connected
