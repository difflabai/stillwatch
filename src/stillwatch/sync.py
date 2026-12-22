"""Private, authenticated SSH pairing; no listener or third-party relay."""
import json
import re
import sqlite3
import subprocess
import sys
import threading
import time

from .paths import CONFIG_DIR, private_write
from . import mesh, routing

PAIRING=CONFIG_DIR/'pairing.json'
MAX_BYTES=2_000_000
SYNC_STALE_SECONDS = 60


def authority_age(db):
    """Age of a successful exchange with the pinned authority, independent of other peers."""
    row = db.execute('SELECT last_sync FROM mesh_contacts WHERE device=?', (mesh.authority(db),)).fetchone()
    return max(0, time.time() - row[0]) if row else None


def authority_recent():
    from .history import DATABASE
    try:
        db = sqlite3.connect(DATABASE.as_uri() + '?mode=ro', uri=True)
        try:
            age = authority_age(db)
            return age is not None and age <= SYNC_STALE_SECONDS
        finally:
            db.close()
    except sqlite3.Error:
        return False

def peers():
    value=json.loads(PAIRING.read_text()) if PAIRING.exists() else {'peers':[]}
    if not isinstance(value,dict) or not isinstance(value.get('peers'),list):
        raise ValueError('invalid_pairing')
    for peer in value['peers']:
        if not isinstance(peer,dict) or not isinstance(peer.get('host'),str) or not re.fullmatch(r'[A-Za-z0-9_][A-Za-z0-9_.@:-]*',peer['host']):
            raise ValueError('invalid_ssh_host')
        if 'source' in peer:
            mesh._uuid(peer['source'])
    return value['peers']

def label(value):
    from .history import connect
    with connect() as db:
        mesh.identity(db,value)
    print('Device label saved.')

def pair(host, device_label, adopt_authority=False):
    from .install import MANIFEST, session_environment
    if not MANIFEST.exists():
        raise RuntimeError('Install Stillwatch first.')
    if not re.fullmatch(r'[A-Za-z0-9_][A-Za-z0-9_.@:-]*',host):
        raise ValueError('invalid_ssh_host')
    label(device_label)
    configured=peers()
    if not any(peer['host']==host for peer in configured):
        configured.append({'host':host})
    private_write(PAIRING,json.dumps({'peers':configured},indent=2))
    from .history import connect
    db = connect()
    try:
        once(db, host, adopt_authority=adopt_authority)
    finally:
        db.close()
    session_environment()
    subprocess.run(['systemctl','--user','enable','--now','stillwatch-sync.service'],check=True)
    subprocess.run(['systemctl','--user','restart','stillwatch-sync.service'],check=True)
    print('SSH pairing enabled. Shared state remains on the paired devices.')

def _call(host, payload, cursor, received, invoke=None):
    if invoke:
        raw=invoke(payload)
    else:
        result=subprocess.run([
            'ssh','-T','-o','BatchMode=yes','-o','StrictHostKeyChecking=yes',
            '-o','ConnectTimeout=5','-o','ServerAliveInterval=5','-o','ServerAliveCountMax=1',
            host,'exec .local/bin/stillwatch exchange',
        ],input=payload,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,timeout=15,check=True)
        raw=result.stdout
    if len(raw)>MAX_BYTES:
        raise ValueError('oversized_response')
    response=json.loads(raw)
    remote_cursor=response.get('cursor')
    if response.get('version')!=1 or response.get('ack')!=cursor or isinstance(remote_cursor,bool) or not isinstance(remote_cursor,int) or remote_cursor<received:
        raise ValueError('invalid_sync_response')
    return response, remote_cursor


def add_source(host, invoke=None):
    """Collect agent alerts from an account that never receives other notifications."""
    from .install import MANIFEST, session_environment
    from .history import connect
    if not MANIFEST.exists():
        raise RuntimeError('Install Stillwatch first.')
    if not re.fullmatch(r'[A-Za-z0-9_][A-Za-z0-9_.@:-]*', host):
        raise ValueError('invalid_ssh_host')
    configured = peers()
    if any(peer['host'] == host and 'source' not in peer for peer in configured):
        raise RuntimeError('already_fully_paired')
    # Ask who this is before sending or accepting anything.
    request = json.dumps({'version': 1, 'after': 0, 'sent': 0, 'operations': []}).encode()
    response, _ = _call(host, request, 0, 0, invoke)
    device = response.get('device')
    mesh._uuid(device)
    if response.get('agent_source') is not True:
        raise RuntimeError('not_an_agent_source')
    db = connect()
    try:
        if device in (mesh.identity(db)[0], mesh.authority(db)):
            raise RuntimeError('not_an_agent_source')
        with db:
            if not any(peer.get('source') == device for peer in configured if peer['host'] == host):
                db.execute('DELETE FROM mesh_peers WHERE peer=?', (host,))
            # Nothing from before this pairing is ever considered for it.
            db.execute('INSERT OR IGNORE INTO mesh_peers(peer,sent) '
                       'VALUES (?,(SELECT COALESCE(MAX(seq),0) FROM mesh_operations))', (host,))
    finally:
        db.close()
    configured = [peer for peer in configured if peer['host'] != host] + [{'host': host, 'source': device}]
    private_write(PAIRING, json.dumps({'peers': configured}, indent=2))
    session_environment()
    subprocess.run(['systemctl', '--user', 'enable', 'stillwatch-sync.service'], check=True)
    subprocess.run(['systemctl', '--user', 'restart', 'stillwatch-sync.service'], check=True)
    print('Collecting agent alerts from this account. It receives only their dismissals and answers.')


def collect(db, peer, policy, invoke=None):
    """Exchange only a source's own agent alerts, then treat new ones as captured here."""
    host, device = peer['host'], peer['source']
    sent, received = db.execute('SELECT sent,received FROM mesh_peers WHERE peer=?', (host,)).fetchone()
    cursor, items = mesh.own_dismissals(db, sent, device)
    payload = json.dumps({'version': 1, 'after': received, 'sent': cursor, 'operations': items},
                         separators=(',', ':')).encode()
    response, remote_cursor = _call(host, payload, cursor, received, invoke)
    if response.get('device') != device or response.get('agent_source') is not True:
        raise RuntimeError('agent_source_changed_pair_again')
    with db:
        kept = mesh.from_source(db, response.get('operations'), device)
        mesh.ingest(db, kept)
        if (sent, received) != (cursor, remote_cursor):
            db.execute('UPDATE mesh_peers SET sent=?,received=? WHERE peer=?', (cursor, remote_cursor, host))
        for item in kept:
            if item['kind'] == 'event':
                row = db.execute("SELECT n.id,n.app,n.title,n.body,n.received FROM notifications n "
                                 "JOIN mesh_events e ON e.notification=n.id WHERE e.event=? "
                                 "AND n.decision='unclassified' AND n.attention_dismissed=0",
                                 (item['payload']['event'],)).fetchone()
                if row:
                    routing.route(db, *row, policy, local=True)
    return len(items) + len(kept)


def watch_source(host):
    """Poll one source on its own, so an offline account never delays the others."""
    from .decision import config
    from .history import connect
    db, failures = connect(), 0
    try:
        while True:
            peer = next((p for p in peers() if p['host'] == host and 'source' in p), None)
            if not peer:
                return
            try:
                collect(db, peer, config())
                if failures:
                    print('Agent source reconnected.', flush=True)
                failures = 0
            except (OSError,ValueError,KeyError,TypeError,RuntimeError,sqlite3.Error,subprocess.SubprocessError) as error:
                db.rollback()
                if not failures:
                    print('Agent source unavailable:', type(error).__name__, '; will retry.', flush=True)
                failures = min(failures + 1, 5)
            time.sleep(min(30, 2 ** (failures or 1)))
    finally:
        db.close()


def once(db, host, invoke=None, adopt_authority=False):
    db.execute('INSERT OR IGNORE INTO mesh_peers(peer) VALUES (?)',(host,))
    sent,received=db.execute('SELECT sent,received FROM mesh_peers WHERE peer=?',(host,)).fetchone()
    cursor,items=mesh.export(db,sent)
    request={'version':1,'after':received,'sent':cursor,'operations':items}
    db.commit()
    payload=json.dumps(request,separators=(',',':')).encode()
    response, remote_cursor = _call(host, payload, cursor, received, invoke)
    remote_authority = response.get('authority')
    if adopt_authority and (remote_authority is None or response.get('device') != remote_authority):
        raise RuntimeError('the_paired_host_is_not_an_authority')
    if remote_authority is not None:
        mesh._uuid(remote_authority)
        previous = mesh.authority(db)
        if previous is not None and previous != remote_authority and not adopt_authority:
            raise RuntimeError('paired_authority_changed_repair_explicitly')
    with db:
        if remote_authority is not None:
            mesh.set_authority(db, remote_authority)
        mesh.ingest(db,response.get('operations'))
        db.execute('UPDATE mesh_peers SET sent=?,received=? WHERE peer=?',(cursor,remote_cursor,host))
        if remote_authority is not None and remote_authority == response.get('device'):
            # A running SSH process is not proof of a completed exchange. Limit
            # heartbeat writes on idle devices while still detecting disconnects.
            db.execute('INSERT INTO mesh_contacts(device,last_sync) VALUES (?,?) '
                       'ON CONFLICT(device) DO UPDATE SET last_sync=excluded.last_sync '
                       'WHERE ABS(excluded.last_sync - last_sync) >= 10', (remote_authority, time.time()))
    return len(items)+len(response['operations'])

def exchange():
    from .history import connect
    raw=sys.stdin.buffer.read(MAX_BYTES+1)
    if len(raw)>MAX_BYTES:
        raise ValueError('oversized_request')
    from .decision import config
    source = config().get('agent_source') is True
    db=connect()
    try:
        if source:
            # No recorder runs here, so settle answered prompts on each visit.
            from . import claude_status
            with db:
                claude_status.initialize(db)
            claude_status.withdraw(db)
        response=mesh.exchange(db,json.loads(raw))
        if source:
            response['agent_source'] = True
        sys.stdout.write(json.dumps(response,separators=(',',':'))+'\n')
    finally:
        db.close()

def run():
    from .history import connect
    db=connect()
    previous_errors={}
    sources={}
    try:
        while True:
            for peer in peers():
                host=peer['host']
                if 'source' in peer:
                    if host not in sources or not sources[host].is_alive():
                        sources[host]=threading.Thread(target=watch_source,args=(host,),daemon=True)
                        sources[host].start()
                    continue
                try:
                    once(db,host)
                    if host in previous_errors:
                        print('Paired device reconnected.',flush=True)
                        previous_errors.pop(host)
                except (OSError,ValueError,KeyError,RuntimeError,sqlite3.OperationalError,subprocess.SubprocessError) as error:
                    db.rollback()
                    # No remote stderr, host details, credentials or notification text.
                    name=type(error).__name__
                    if previous_errors.get(host)!=name:
                        print('Paired device unavailable:',name,'; will retry.',flush=True)
                        previous_errors[host]=name
            time.sleep(2)
    finally:
        db.close()

def status():
    from .history import connect
    db=connect()
    try:
        print('Device label:',mesh.identity(db)[1])
        owner = mesh.authority(db)
        print('Authority:', 'this device' if owner == mesh.identity(db)[0] else ('paired server' if owner else 'not pinned'))
        if owner and not mesh.can_classify(db):
            age = authority_age(db)
            print('Last successful server exchange:', 'unknown' if age is None else f'{int(age)}s ago')
            if age is None or age > SYNC_STALE_SECONDS:
                print('Check stillwatch-sync.service and SSH connectivity.')
        configured = peers()
        print('Paired devices:',sum('source' not in peer for peer in configured))
        print('Agent alert sources:',sum('source' in peer for peer in configured))
        print('Unique notifications:',db.execute('SELECT count(*) FROM notifications').fetchone()[0])
        print('Recorded deliveries:',db.execute('SELECT count(*) FROM mesh_events').fetchone()[0])
    finally:
        db.close()
