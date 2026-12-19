"""Passive agent hooks. Never relay a prompt, command, response, or credential."""
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import sys

from . import mesh, routing

CLIENTS = {'codex': 'Codex', 'claude': 'Claude Code', 'grok': 'Grok Build',
           'cursor': 'Cursor', 'opencode': 'OpenCode'}
KINDS = {'approval': 'Approval requested', 'question': 'Input needed'}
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


def record_request(db, policy, client, kind, session, request, cwd='', pane=''):
    """Store only a short locator. Never put the agent's JSON on D-Bus or in argv."""
    from .history import record
    if 'agent' not in policy.get('attention_rules', routing.DEFAULT_RULES):
        return None
    app = CLIENTS[client]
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
    body = ' · '.join(locator) + '\nReturn to ' + app + ' to respond.'
    return record(db, app, KINDS[kind], body, policy)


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
        policy = config()
        db = connect()
        try:
            record_request(db, policy, client, kind, session, request, cwd, os.environ.get('TMUX_PANE', ''))
        finally:
            db.close()
    except (ValueError, TypeError, OSError, RecursionError, sqlite3.Error):
        print('Stillwatch could not record an agent notification.', file=sys.stderr)
