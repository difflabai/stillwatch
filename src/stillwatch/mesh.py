"""Idempotent event/state replication; transport never carries credentials."""
import hashlib
import json
import math
import time
import unicodedata
import uuid

WINDOW = 300
KINDS = {'event', 'decision', 'dismiss'}
DECISIONS = {'quiet', 'immediate', 'immediate_delayed', 'immediate_repeat', 'unavailable', 'excluded', 'busy'}

def app_name(app):
    name = ' '.join(unicodedata.normalize('NFKC', app).casefold().split()).removesuffix('.desktop')
    return {
        'com.slack.slack': 'slack', 'org.gnome.nautilus': 'files',
        'brave browser': 'brave', 'com.brave.browser': 'brave', 'brave-browser': 'brave',
        'brave_brave': 'brave', 'google-chrome': 'google chrome', 'com.google.chrome': 'google chrome',
        'chromium-browser': 'chromium', 'chromium_chromium': 'chromium', 'org.chromium.chromium': 'chromium',
    }.get(name, name)


def fingerprint(app, title, body):
    def normal(value):
        return ' '.join(unicodedata.normalize('NFKC', value).casefold().split())
    app = app_name(app)
    # Preserve numbers, URLs, names and bodies: separate events must stay separate.
    return hashlib.sha256('\0'.join((app, normal(title), normal(body))).encode()).hexdigest()

def initialize(db):
    columns = {row[1] for row in db.execute('PRAGMA table_info(notifications)')}
    if 'fingerprint' not in columns:
        db.execute("ALTER TABLE notifications ADD COLUMN fingerprint TEXT NOT NULL DEFAULT ''")
    db.execute('CREATE INDEX IF NOT EXISTS fingerprint_idx ON notifications(fingerprint,received)')
    db.execute('CREATE TABLE IF NOT EXISTS mesh_identity (id INTEGER PRIMARY KEY CHECK(id=1), device TEXT NOT NULL, label TEXT NOT NULL)')
    db.execute('INSERT OR IGNORE INTO mesh_identity VALUES (1,?,?)', (str(uuid.uuid4()), 'This device'))
    db.execute('CREATE TABLE IF NOT EXISTS mesh_events (event TEXT PRIMARY KEY, notification INTEGER NOT NULL, device TEXT NOT NULL, label TEXT NOT NULL)')
    db.execute('CREATE INDEX IF NOT EXISTS mesh_notification_idx ON mesh_events(notification)')
    # A session key is local deduplication state. Peers need only the fact
    # that this is a pending request, never the agent's session identifier.
    db.execute('CREATE TABLE IF NOT EXISTS agent_requests (event TEXT PRIMARY KEY, scope TEXT)')
    columns = {row[1] for row in db.execute('PRAGMA table_info(agent_requests)')}
    # hook, resolved and closed are local. Only extra and answer hold shared data.
    for name, declaration in {'extra': 'TEXT', 'answer': 'TEXT', 'hook': 'INTEGER NOT NULL DEFAULT 0',
                              'resolved': 'INTEGER NOT NULL DEFAULT 0', 'closed': 'REAL'}.items():
        if name not in columns:
            db.execute(f'ALTER TABLE agent_requests ADD COLUMN {name} {declaration}')
    db.execute('CREATE TABLE IF NOT EXISTS mesh_operations (seq INTEGER PRIMARY KEY AUTOINCREMENT, operation TEXT UNIQUE NOT NULL, kind TEXT NOT NULL, payload TEXT NOT NULL)')
    # What an agent asked. It enters an operation only when share_questions is
    # on, and leaves both places as soon as the card is closed or removed.
    db.execute('CREATE TABLE IF NOT EXISTS local_questions '
               '(notification INTEGER PRIMARY KEY, question TEXT NOT NULL, choices TEXT NOT NULL)')
    db.execute('DROP TRIGGER IF EXISTS local_question_closed')  # Without the sync log.
    db.execute('CREATE TRIGGER IF NOT EXISTS question_closed AFTER UPDATE OF attention_dismissed ON notifications '
               'WHEN NEW.attention_dismissed=1 AND EXISTS (SELECT 1 FROM local_questions WHERE notification=NEW.id) '
               "BEGIN UPDATE mesh_operations SET payload=json_remove(payload,'$.asked') WHERE kind='event' "
               "AND json_extract(payload,'$.event') IN (SELECT event FROM mesh_events WHERE notification=NEW.id); "
               'DELETE FROM local_questions WHERE notification=NEW.id; END')
    db.execute('CREATE TRIGGER IF NOT EXISTS local_question_removed AFTER DELETE ON notifications '
               'BEGIN DELETE FROM local_questions WHERE notification=OLD.id; END')
    db.execute('CREATE TABLE IF NOT EXISTS mesh_tombstones (event TEXT PRIMARY KEY)')
    db.execute('CREATE TABLE IF NOT EXISTS mesh_peers (peer TEXT PRIMARY KEY, sent INTEGER NOT NULL DEFAULT 0, received INTEGER NOT NULL DEFAULT 0)')
    db.execute('CREATE TABLE IF NOT EXISTS mesh_contacts (device TEXT PRIMARY KEY, last_sync REAL NOT NULL)')
    db.execute('CREATE TABLE IF NOT EXISTS mesh_authority (id INTEGER PRIMARY KEY CHECK(id=1), device TEXT NOT NULL)')
    # Old local history is not broadcast automatically when pairing.
    for ident, app, title, body in db.execute("SELECT id,app,title,body FROM notifications WHERE fingerprint='' ").fetchall():
        db.execute('UPDATE notifications SET fingerprint=? WHERE id=?', (fingerprint(app,title,body),ident))

def identity(db, label=None):
    if label is not None:
        if not isinstance(label, str) or not label.strip() or len(label)>80:
            raise ValueError('invalid_device_label')
        db.execute('UPDATE mesh_identity SET label=? WHERE id=1', (label.strip(),))
    return db.execute('SELECT device,label FROM mesh_identity WHERE id=1').fetchone()

def operation(db, kind, payload):
    db.execute('INSERT INTO mesh_operations(operation,kind,payload) VALUES (?,?,?)', (str(uuid.uuid4()),kind,json.dumps(payload,separators=(',',':'))))

def authority(db):
    row = db.execute('SELECT device FROM mesh_authority WHERE id=1').fetchone()
    return row[0] if row else None

def set_authority(db, device):
    _uuid(device)
    db.execute('INSERT OR REPLACE INTO mesh_authority VALUES (1,?)', (device,))

def can_classify(db):
    owner = authority(db)
    return owner is None or owner == identity(db)[0]

def keep_local(db, app, title, body, received):
    """Archive a private notification without queuing it for a future peer or model."""
    digest = fingerprint(app, title, body)
    row = db.execute("SELECT id FROM notifications WHERE fingerprint=? AND decision='local' "
                     "AND ABS(received-?) <= ? ORDER BY id LIMIT 1", (digest, received, WINDOW)).fetchone()
    if row:
        return row[0]
    return db.execute("INSERT INTO notifications(received,app,title,body,fingerprint,decision) "
                      "VALUES (?,?,?,?,?,'local')", (received, app, title, body, digest)).lastrowid


def protect_unpaired_history(db):
    """Upgrade an old local-only installation before enabling its first integration."""
    if (authority(db) or db.execute('SELECT 1 FROM mesh_peers LIMIT 1').fetchone() or
            db.execute('SELECT 1 FROM mesh_events WHERE device<>? LIMIT 1', (identity(db)[0],)).fetchone()):
        return
    # Older recorders queued even unpaired local-only captures. Preserve the
    # inbox, but detach these rows from the pending outbox before first sync.
    db.execute("UPDATE notifications SET decision='local' WHERE decision='unclassified'")
    db.execute("DELETE FROM mesh_events WHERE notification IN (SELECT id FROM notifications WHERE decision='local')")
    prune(db)


def _request(payload):
    """Usable details of an agent request. They never identify or classify an event."""
    from .agents import SOURCES, clean_request, request_kind
    if payload.get('agent_wait') is not True or payload['app'] not in SOURCES.values():
        return None
    return clean_request(request_kind(payload['title']), payload.get('request'))

def _asked(payload):
    """A shared question that fits its card, or None. Like details, it never classifies an event."""
    from .agents import KINDS as REQUESTS, SOURCES, clean_question
    if (payload.get('agent_wait') is not True or payload['app'] not in SOURCES.values()
            or payload['title'] != REQUESTS['question']):
        return None
    return clean_question(payload.get('asked'))

def _event(db, payload):
    existing = db.execute('SELECT notification FROM mesh_events WHERE event=?', (payload['event'],)).fetchone()
    if existing:
        return existing[0], False
    digest = payload.get('occurrence_key') or fingerprint(payload['app'],payload['title'],payload['body'])
    existing = db.execute('SELECT id FROM notifications WHERE fingerprint=? AND ABS(received-?) <= ? '
                          'AND EXISTS (SELECT 1 FROM mesh_events WHERE notification=notifications.id) '
                          'ORDER BY id LIMIT 1', (digest,payload['received'],WINDOW)).fetchone()
    created = not existing
    if existing:
        ident = existing[0]
    else:
        ident = db.execute('INSERT INTO notifications(received,app,title,body,fingerprint) VALUES (?,?,?,?,?)', (payload['received'],payload['app'],payload['title'],payload['body'],digest)).lastrowid
    db.execute('INSERT INTO mesh_events VALUES (?,?,?,?)', (payload['event'],ident,payload['device'],payload['label']))
    if payload.get('agent_wait'):
        details = _request(payload)
        db.execute('INSERT INTO agent_requests(event,extra) VALUES (?,?)',
                   (payload['event'], json.dumps(details, separators=(',', ':')) if details else None))
        if asked := _asked(payload):
            db.execute('INSERT OR REPLACE INTO local_questions SELECT id,?,? FROM notifications '
                       'WHERE id=? AND attention_dismissed=0',
                       (asked['question'], json.dumps(asked['choices']), ident))
    if db.execute('SELECT 1 FROM mesh_tombstones WHERE event=?', (payload['event'],)).fetchone():
        _dismiss(db, [payload['event']])
    return ident, created

def capture(db, app, title, body, received=None, *, agent_scope=None, agent_details=None, agent_hook=False, agent_asked=None):
    device,label=identity(db)
    payload={'event':str(uuid.uuid4()),'device':device,'label':label,'received':time.time() if received is None else received,'app':app,'title':title,'body':body}
    if agent_scope is not None:
        payload['agent_wait'] = True
        if agent_details:
            payload['request'] = agent_details
        if agent_asked:
            payload['asked'] = agent_asked
    ident,created=_event(db,payload)
    if agent_scope:
        db.execute('UPDATE agent_requests SET scope=?,hook=? WHERE event=?', (agent_scope, agent_hook, payload['event']))
    operation(db,'event',payload)
    return ident,created

def pending_request(db, ident):
    return db.execute('SELECT 1 FROM mesh_events e JOIN agent_requests r ON e.event=r.event '
                      'WHERE e.notification=? LIMIT 1', (ident,)).fetchone() is not None

def _dismiss(db, events):
    db.executemany('INSERT OR IGNORE INTO mesh_tombstones VALUES (?)', ((event,) for event in events))
    for event in events:
        row=db.execute('SELECT notification FROM mesh_events WHERE event=?',(event,)).fetchone()
        if row:
            db.execute('UPDATE notifications SET attention_dismissed=1 WHERE id=?',(row[0],))
            db.execute('INSERT OR IGNORE INTO mesh_tombstones SELECT event FROM mesh_events WHERE notification=?',(row[0],))
            db.execute('UPDATE agent_requests SET closed=? WHERE closed IS NULL AND event IN '
                       '(SELECT event FROM mesh_events WHERE notification=?)', (time.time(), row[0]))

def store_response(db, response):
    """Keep the first answer that fits its request. Everything else is ignored."""
    row = db.execute('SELECT extra FROM agent_requests WHERE event=? AND answer IS NULL', (response['event'],)).fetchone()
    details = json.loads(row[0]) if row and row[0] else {}
    if not details.get('reply') or (response['choice'] == 'option' and
                                    not 0 <= response['option'] < len(details['options'])):
        return False
    db.execute('UPDATE agent_requests SET answer=? WHERE event=?', (json.dumps(
        {key: response[key] for key in ('choice', 'option', 'at')}, separators=(',', ':')), response['event']))
    return True

def dismiss(db, ident, *, explicit=True, response=None, commit=True):
    events=[row[0] for row in db.execute('SELECT event FROM mesh_events WHERE notification=?',(ident,))]
    db.execute('UPDATE notifications SET attention_dismissed=1 WHERE id=?',(ident,))
    if events:
        _dismiss(db,events)
        payload = {'events': events}
        # A reminder-aware authority distinguishes a card action from a
        # desktop banner going away. Older peers ignore this optional flag.
        if explicit and db.execute("SELECT 1 FROM notifications WHERE id=? AND category='meeting'", (ident,)).fetchone():
            payload['explicit_reminder'] = True
        if response:
            payload['response'] = response
        operation(db, 'dismiss', payload)
    if commit:
        db.commit()

def publish_decision(db, ident, decision, probability, category, severity, issue_key, commit=True):
    if not can_classify(db):
        raise RuntimeError('only_the_authority_can_classify')
    db.execute('UPDATE notifications SET decision=?,probability=?,category=?,severity=?,issue_key=? WHERE id=?',(decision,probability,category,severity,issue_key,ident))
    event=db.execute('SELECT event FROM mesh_events WHERE notification=? LIMIT 1',(ident,)).fetchone()
    if event:
        operation(db,'decision',{'event':event[0],'producer':identity(db)[0],'decision':decision,'probability':probability,'category':category,'severity':severity,'issue_key':issue_key})
    if commit:
        db.commit()

def _uuid(value):
    if not isinstance(value,str) or str(uuid.UUID(value)) != value:
        raise ValueError('invalid_event_identifier')

def validate(item):
    if not isinstance(item,dict) or item.get('kind') not in KINDS or not isinstance(item.get('payload'),dict):
        raise ValueError('invalid_operation')
    _uuid(item.get('operation'))
    payload=item['payload']
    if 'agent_handled' in item and (not isinstance(item['agent_handled'], bool) or not (
            (item['kind'] == 'event' and payload.get('agent_wait') is True) or
            (item['kind'] == 'decision' and payload.get('category') == 'agent'))):
        raise ValueError('invalid_agent_acknowledgement')
    if item['kind']=='event':
        if 'agent_wait' in payload and not isinstance(payload['agent_wait'], bool):
            raise ValueError('invalid_agent_wait')
        key = payload.get('occurrence_key')
        if 'occurrence_key' in payload and (not isinstance(key, str) or len(key) != 64 or
                any(char not in '0123456789abcdef' for char in key)):
            raise ValueError('invalid_occurrence_key')
        _uuid(payload.get('event'));_uuid(payload.get('device'))
        for key,limit in [('app',200),('title',10000),('body',10000),('label',80)]:
            if not isinstance(payload.get(key),str) or len(payload[key])>limit:
                raise ValueError('invalid_event_text')
        stamp=payload.get('received')
        if isinstance(stamp,bool) or not isinstance(stamp,(int,float)) or not math.isfinite(stamp) or stamp<0 or stamp>time.time()+300:
            raise ValueError('invalid_event_time')
    elif item['kind']=='decision':
        _uuid(payload.get('event'))
        if 'producer' in payload:
            _uuid(payload['producer'])
        if payload.get('decision') not in DECISIONS or payload.get('category') not in {'downtime','slack','agent','meeting','other'} or payload.get('severity') not in {'attention','severe'}:
            raise ValueError('invalid_event_decision')
        probability=payload.get('probability')
        if probability is not None and (isinstance(probability,bool) or not isinstance(probability,(int,float)) or not math.isfinite(probability) or not 0<=probability<=1):
            raise ValueError('invalid_event_probability')
        key=payload.get('issue_key')
        if not isinstance(key,str) or len(key)!=64 or any(c not in '0123456789abcdef' for c in key):
            raise ValueError('invalid_issue_key')
    else:
        if 'explicit_reminder' in payload and not isinstance(payload['explicit_reminder'], bool):
            raise ValueError('invalid_reminder_acknowledgement')
        if not isinstance(payload.get('events'),list) or not 1<=len(payload['events'])<=10000:
            raise ValueError('invalid_dismissal')
        for event in payload['events']:_uuid(event)

def ingest(db, items):
    if not isinstance(items,list) or len(items)>64:
        raise ValueError('invalid_batch')
    for item in items:validate(item)
    for item in items:
        if db.execute('SELECT 1 FROM mesh_operations WHERE operation=?',(item['operation'],)).fetchone():
            continue
        payload=item['payload']
        if item['kind']=='event':
            if 'request' in payload and not _request(payload):
                # Bad details never cost the event, nor travel any further.
                payload = {key: value for key, value in payload.items() if key != 'request'}
            if 'asked' in payload and not _asked(payload):
                payload = {key: value for key, value in payload.items() if key != 'asked'}
            ident, _ = _event(db,payload)
            if item.get('agent_handled') and db.execute(
                    'SELECT 1 FROM agent_requests WHERE event=?', (payload['event'],)).fetchone():
                _dismiss(db, [payload['event']])
            if 'asked' in payload and not db.execute(
                    'SELECT 1 FROM local_questions WHERE notification=?', (ident,)).fetchone():
                # Already handled here, so there is no card left to clear it later.
                payload = {key: value for key, value in payload.items() if key != 'asked'}
        elif item['kind']=='dismiss':
            if 'response' in payload:
                from .agents import clean_response
                response = clean_response(payload['response'], payload['events'])
                if response:
                    store_response(db, response)
                else:
                    payload = {key: value for key, value in payload.items() if key != 'response'}
            _dismiss(db,payload['events'])
        else:
            row=db.execute('SELECT notification FROM mesh_events WHERE event=?',(payload['event'],)).fetchone()
            owner = authority(db)
            if row and (owner is None or payload.get('producer') == owner):
                db.execute('UPDATE notifications SET decision=?,probability=?,category=?,severity=?,issue_key=? WHERE id=?',(payload['decision'],payload['probability'],payload['category'],payload['severity'],payload['issue_key'],row[0]))
                if item.get('agent_handled'):
                    _dismiss(db, [payload['event']])
        db.execute('INSERT INTO mesh_operations(operation,kind,payload) VALUES (?,?,?)',(item['operation'],item['kind'],json.dumps(payload,separators=(',',':'))))

def export(db, after, limit=64):
    if isinstance(after,bool) or not isinstance(after,int) or after<0:
        raise ValueError('invalid_cursor')
    rows=db.execute("SELECT seq,operation,kind,payload,EXISTS (SELECT 1 FROM mesh_tombstones "
                    "WHERE event=json_extract(payload,'$.event')) FROM mesh_operations "
                    "WHERE seq>? ORDER BY seq LIMIT ?", (after,limit)).fetchall()
    cursor=rows[-1][0] if rows else after
    items = []
    for _, op, kind, data, handled in rows:
        payload = json.loads(data)
        item = {'operation': op, 'kind': kind, 'payload': payload}
        # An offline backlog can span many batches. Don't show a resolved
        # prompt while its later dismissal is still waiting in the outbox.
        if handled and ((kind == 'event' and payload.get('agent_wait')) or
                        (kind == 'decision' and payload.get('category') == 'agent')):
            item['agent_handled'] = True
        items.append(item)
    return cursor, items

def own_dismissals(db, after, device, limit=64):
    """The only state a prompt source may receive: handled alerts it sent itself."""
    rows = db.execute('SELECT seq,operation,kind,payload FROM mesh_operations WHERE seq>? ORDER BY seq LIMIT ?',
                      (after, limit)).fetchall()
    items = []
    for _, operation_id, kind, data in rows:
        if kind != 'dismiss':
            continue
        payload = json.loads(data)
        events = [event for event in payload['events'] if db.execute(
            'SELECT 1 FROM mesh_events WHERE event=? AND device=?', (event, device)).fetchone()]
        if events:
            item = {'events': events}
            if payload.get('response', {}).get('event') in events:
                item['response'] = payload['response']
            items.append({'operation': operation_id, 'kind': kind, 'payload': item})
    return rows[-1][0] if rows else after, items


def from_source(db, items, device):
    """Keep only agent requests from this device, and dismissals of those requests."""
    from .agents import KINDS as REQUESTS, SOURCES
    if not isinstance(items, list) or len(items) > 64:
        raise ValueError('invalid_batch')
    kept, known = [], set()
    for item in items:
        validate(item)
        payload = item['payload']
        if item['kind'] == 'event':
            if (payload['device'] == device and payload.get('agent_wait') is True and 'occurrence_key' not in payload
                    and payload['app'] in SOURCES.values() and payload['title'] in REQUESTS.values()
                    and not db.execute('SELECT 1 FROM mesh_events WHERE event=? AND device<>?',
                                       (payload['event'], device)).fetchone()):
                known.add(payload['event'])
                kept.append(item)
        elif item['kind'] == 'dismiss':
            events = [event for event in payload['events'] if event in known or db.execute(
                'SELECT 1 FROM mesh_events WHERE event=? AND device=?', (event, device)).fetchone()]
            if events:
                kept.append({**item, 'payload': {'events': events}})
    return kept


def exchange(db, request):
    if not isinstance(request,dict) or request.get('version')!=1:
        raise ValueError('invalid_protocol')
    after=request.get('after'); sent=request.get('sent')
    for value in (after,sent):
        if isinstance(value,bool) or not isinstance(value,int) or value<0:
            raise ValueError('invalid_cursor')
    with db:
        ingest(db,request.get('operations'))
        cursor,items=export(db,after)
    return {'version':1,'ack':sent,'cursor':cursor,'operations':items,'authority':authority(db),'device':identity(db)[0]}

def prune(db):
    # Retain tiny dismissal tombstones so offline devices cannot revive handled events.
    db.execute('DELETE FROM mesh_events WHERE notification NOT IN (SELECT id FROM notifications)')
    db.execute('DELETE FROM agent_requests WHERE event NOT IN (SELECT event FROM mesh_events)')
    db.execute("DELETE FROM mesh_operations WHERE kind IN ('event','decision') AND json_extract(payload,'$.event') NOT IN (SELECT event FROM mesh_events)")

def sources(db, ident):
    return [row[0] for row in db.execute('SELECT DISTINCT label FROM mesh_events WHERE notification=? ORDER BY label',(ident,))]
