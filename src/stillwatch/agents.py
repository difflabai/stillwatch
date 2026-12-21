"""Passive agent hooks. Never relay a prompt, command, response, or credential."""
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
import uuid

from . import mesh, routing

CLIENTS = {'codex': 'Codex', 'claude': 'Claude Code', 'grok': 'Grok Build',
           'cursor': 'Cursor', 'opencode': 'OpenCode'}
SOURCES = {**CLIENTS, 'chatgpt': 'ChatGPT', 'grok-bot': 'Grok Bot', 'other': 'Coding Agent'}
KINDS = {
    'approval': 'Approval requested', 'question': 'Input needed',
    'decision': 'Decision needed', 'sign-in': 'Input needed · Sign in',
    'manual': 'Input needed · Manual step', 'test': 'Stillwatch delivery test',
}
STEPS = {
    'approval': 'Review the pending action and choose whether to allow it.',
    'question': 'Read the latest question and reply in the conversation.',
    'decision': 'Review the options and reply with your choice.',
    'sign-in': 'Check which account is needed, sign in there and return to the conversation.',
    'manual': 'Check the latest message for the steps. Reply there when you’re done.',
    'test': 'No action needed. This is a delivery test.',
}
SESSION_VARS = {
    'codex': 'CODEX_THREAD_ID', 'claude': 'CLAUDE_CODE_SESSION_ID',
    'opencode': 'OPENCODE_SESSION_ID', 'grok': 'GROK_SESSION_ID',
    'cursor': 'CURSOR_CONVERSATION_ID',
}
NOTIFICATIONS = {
    'permission_prompt': 'approval', 'agent_needs_input': 'question',
    'elicitation_dialog': 'question', 'elicitation_url_dialog': 'question',
}
# Cursor emits afterAgentResponse for routine progress too. Match a request
# addressed to the user, never a generic question mark or a quoted command.
CURSOR_REQUEST = re.compile(
    r'^(?:i (?:still )?need (?:your (?:approval|permission|input|decision|confirmation)'
    r'|you to (?:approve|confirm|choose|decide|sign in|log in|run sudo))'
    r'|(?:please|can you|could you) (?:approve|confirm|choose|decide|sign in|log in|run sudo)'
    r'|(?:which (?:option|approach|target|environment) (?:should|do|would) '
    r'|should i (?:proceed|continue|deploy|use)\b).{1,400}\?$)',
    re.IGNORECASE,
)
MAX_HOOK = 1_000_000


def public_label(text, limit=96):
    """Accept a deliberately written, display-only label, never a hook payload."""
    if not isinstance(text, str) or len(text) > limit or not re.fullmatch(
            r"[^\W\d_][\w ,’'?!()–-]*[.!?]?", text):
        return ''
    if re.search(r'\d{4}|[\w-]{25}|--| -[a-z]|\b(?:password|passcode|secret|token|api[ _-]?key|'
                 r'authorization|bearer|sudo|ssh|curl|wget|powershell)\b', text, re.I):
        return ''
    return ' '.join(text.split())


def digest(*parts):
    return hashlib.sha256('\0'.join(parts).encode()).hexdigest()


def event_kind(client, data):
    event = data.get('hook_event_name') or data.get('hookEventName')
    if client in ('claude', 'grok') and event in ('Notification', 'notification'):
        kind = data.get('notification_type') or data.get('notificationType')
        return NOTIFICATIONS.get(kind)
    if client == 'opencode':
        return {'permission.asked': 'approval', 'question.asked': 'question'}.get(event)
    if client == 'cursor' and event == 'afterAgentResponse':
        text = data.get('text')
        if isinstance(text, str) and text.strip():
            last = text.strip().splitlines()[-1].strip().strip('*').strip()
            if CURSOR_REQUEST.match(last):
                return 'question'
    return None


def record_request(db, policy, client, kind, session, request, cwd='', pane='', *, scope='',
                   action='', task=''):
    """Store only a short locator. Never put the agent's JSON on D-Bus or in argv."""
    from .history import record
    if 'agent' not in policy.get('attention_rules', routing.DEFAULT_RULES):
        return None
    app = SOURCES[client]
    if routing.excluded(app, policy):
        return None
    locator = [mesh.identity(db)[1]]
    project = Path(cwd).name if isinstance(cwd, str) else ''
    if re.fullmatch(r'[\w][\w .-]{0,55}', project):
        locator.append(project)
    if re.fullmatch(r'%[0-9]{1,9}', pane):
        locator.append('tmux ' + pane)
    # Keep simultaneous waits distinct without publishing native identifiers.
    locator.append('request ' + digest(client, session, request)[:8])
    # Keep the fixed title and locator compatible with existing authority,
    # cooldown and retry logic. Never infer a summary from an agent's text.
    lines = [' · '.join(locator)]
    task, action = public_label(task, 64), public_label(action)
    if task and kind != 'test':
        lines.append('Task: ' + task)
    lines.append('Next: ' + action if action and kind != 'test' else STEPS[kind])
    body = '\n'.join(lines)
    return record(db, app, KINDS[kind], body, policy, agent_scope=scope)


def ping(db, policy, client, kind, *, session=None, action='', task=''):
    """Queue one outstanding explicit request per agent, session and reason."""
    if not (policy.get('enabled') or policy.get('present_attention')):
        return None
    if 'agent' not in policy.get('attention_rules', routing.DEFAULT_RULES) or routing.excluded(SOURCES[client], policy):
        return None
    pane = os.environ.get('TMUX_PANE', '')
    cwd = os.getcwd()
    session = session or os.environ.get(SESSION_VARS.get(client, '')) or pane or cwd
    scope = digest(client, kind, session)
    with db:
        # Serialize simultaneous retries, including calls from separate shells.
        if not db.in_transaction:
            db.execute('BEGIN IMMEDIATE')
        row = db.execute(
            'SELECT e.event FROM agent_requests r JOIN mesh_events e ON r.event=e.event '
            'JOIN notifications n ON n.id=e.notification WHERE r.scope=? AND n.attention_dismissed=0 '
            'AND e.device=? LIMIT 1', (scope, mesh.identity(db)[0])).fetchone()
        if row:
            return row[0]
        ident = record_request(db, policy, client, kind, session, uuid.uuid4().hex,
                               cwd, pane, scope=scope, action=action, task=task)
        return db.execute('SELECT e.event FROM mesh_events e JOIN agent_requests r ON r.event=e.event '
                          'WHERE e.notification=? AND r.scope=?', (ident, scope)).fetchone()[0]


def resolve(db, receipt):
    """Withdraw an explicit ping from this machine. Never act on the underlying request."""
    with db:
        if not db.in_transaction:
            db.execute('BEGIN IMMEDIATE')
        row = db.execute(
            'SELECT e.notification,n.attention_dismissed FROM agent_requests r '
            'JOIN mesh_events e ON e.event=r.event JOIN notifications n ON n.id=e.notification '
            'WHERE e.event=? AND r.scope IS NOT NULL AND e.device=?',
            (receipt, mesh.identity(db)[0])).fetchone()
        if row is None:
            return False
        if not row[1]:
            mesh.dismiss(db, row[0])
        return True


def command(args):
    from .decision import config
    from .history import connect
    db = connect()
    try:
        if args.command == 'resolve':
            if not resolve(db, args.receipt):
                print('No matching local agent ping.', file=sys.stderr)
                return 1
            print('Ping closed.')
        else:
            if (args.action and not public_label(args.action)) or (args.task and not public_label(args.task, 64)):
                print('Use a short, non-sensitive phrase for the task or action. '
                      'Omit commands, links, codes and private details.', file=sys.stderr)
                return 1
            receipt = ping(db, config(), args.client, args.reason, session=args.session,
                           action=args.action, task=args.task)
            if not receipt:
                print('Ping disabled. Check the agent rule, app exclusions and presentation mode.', file=sys.stderr)
                return 1
            # A receipt proves local capture only. The peer may be offline.
            print(receipt)
        return 0
    finally:
        db.close()


def hook(client, stream=None):
    """Observe only. Empty stdout and success leave all approval decisions to the client."""
    try:
        raw = (stream or sys.stdin.buffer).read(MAX_HOOK + 1)
        if len(raw) > MAX_HOOK:
            return
        data = json.loads(raw)
        if not isinstance(data, dict):
            return
        # Grok also imports Claude's hooks. The native Grok hook owns these.
        if client != 'grok' and os.environ.get('GROK_HOOK_EVENT'):
            return
        kind = event_kind(client, data)
        if not kind:
            return
        session = data.get('session_id') or data.get('sessionId') or data.get('conversation_id')
        if not isinstance(session, str) or not session:
            return
        request = (data.get('request_id') or data.get('tool_use_id') or data.get('toolUseId')
                   or data.get('generation_id') or data.get('message') or kind)
        if not isinstance(request, str):
            return
        # Absorb repetitive notifications about the same pending question.
        cwd = data.get('cwd')
        if client == 'cursor' and isinstance(data.get('workspace_roots'), list) and data['workspace_roots']:
            cwd = data['workspace_roots'][0]
        from .decision import config
        from .history import connect
        wait = None
        if client == 'claude':
            from . import claude_status
            wait = claude_status.find(session)
            if wait:
                # Successive prompts can share a message. Keep each wait distinct
                # so a new one never merges into a card we already withdrew.
                request += f'\0{wait[1]}'
        policy = config()
        db = connect()
        try:
            ident = record_request(db, policy, client, kind, session, request, cwd, os.environ.get('TMUX_PANE', ''))
            if wait and ident is not None:
                claude_status.remember(db, ident, wait)
        finally:
            db.close()
    except (ValueError, TypeError, OSError, RecursionError, sqlite3.Error):
        print('Stillwatch could not record an agent notification.', file=sys.stderr)
