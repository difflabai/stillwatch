"""Passive agent hooks. Never share a prompt, command, response, or credential.

Only a Claude Code question is kept, for its card. Paired devices get it only
with the share_questions setting. See asked().
"""
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
import time
import unicodedata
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
# Tools whose permission dialog asks the user something else.
DIALOGS = {'AskUserQuestion': 'question', 'ExitPlanMode': 'decision'}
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
SENSITIVE = (r'\b(?:password|passcode|secret|token|api[ _-]?key|'
             r'authorization|bearer|sudo|ssh|curl|wget|powershell)\b')
NOT_PUBLIC = re.compile(
    SENSITIVE + r'|\S{25}|\d{6}|\w://|\bwww\.|\bmailto:|\w\.[a-z]{2,}/\w'
    r'|(?:^|\s)--?[a-z]|\$\(|`|\||&&', re.I)
LINK = re.compile(
    r"https://((?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+(?:[a-z]{2,63}|xn--[a-z0-9-]{1,58}[a-z0-9]))"
    r"(?:/[a-z0-9._~!$&'()*+,;=:@%/-]*)?", re.I | re.ASCII)
DETAIL, STEP, MAX_STEPS, OPTION, MAX_OPTIONS = 240, 140, 5, 40, 4
CHOICES = ('done', 'cannot', 'option')
QUESTION, CHOICE = 360, 60


def public_label(text, limit=96):
    """Accept a deliberately written, display-only label, never a hook payload."""
    if not isinstance(text, str) or len(text) > limit or not re.fullmatch(
            r"[^\W\d_][\w ,’'?!()–-]*[.!?]?", text):
        return ''
    if re.search(r'\d{4}|[\w-]{25}|--| -[a-z]|' + SENSITIVE, text, re.I):
        return ''
    return ' '.join(text.split())


def public_text(text, limit):
    """Accept a sentence written for the card. Digits and punctuation are fine, secrets aren't."""
    text = _line(text, limit)
    if not text or NOT_PUBLIC.search(unicodedata.normalize('NFKC', text)):
        return ''
    return text


def _line(text, limit):
    if not isinstance(text, str) or len(text) > limit or not text.isprintable():
        return ''
    return ' '.join(text.split())


def link_host(link):
    """The host of a plain https page, or '' for anything we won't put on a button."""
    match = LINK.fullmatch(link) if isinstance(link, str) and len(link) <= 300 else None
    host = match[1].lower() if match else ''
    return '' if len(host) > 253 or host.endswith(('.localhost', '.localdomain')) else host


def request_kind(title):
    return next((kind for kind, value in KINDS.items() if value == title), None)


def clean_request(kind, value):
    """Validate shared request details. Return None when they are empty or malformed."""
    if kind not in KINDS or not isinstance(value, dict):
        return None
    detail, link, reply = value.get('detail', ''), value.get('link', ''), value.get('reply', False)
    steps, options = value.get('steps', []), value.get('options', [])
    if (not all(isinstance(item, str) for item in (detail, link)) or not isinstance(reply, bool)
            or not all(isinstance(item, list) for item in (steps, options))
            or len(steps) > MAX_STEPS or len(options) not in (0, *range(2, MAX_OPTIONS + 1))):
        return None
    result = dict(detail=_line(detail, DETAIL), steps=[_line(step, STEP) for step in steps], link=link,
                  options=[_line(option, OPTION) for option in options], reply=reply)
    if (detail and not result['detail'] or link and not link_host(link)
            or not all(result['steps'] + result['options'])
            or len({option.casefold() for option in result['options']}) != len(options)
            or options and kind not in ('question', 'decision')
            or reply and kind in ('approval', 'test')):
        return None
    return result if any(result.values()) else None


def clean_response(value, events):
    """Check the shape of an answer. The stored request decides whether it applies."""
    if not isinstance(value, dict) or value.get('event') not in events:
        return None
    choice, option, at = value.get('choice'), value.get('option'), value.get('at')
    if (choice not in CHOICES or (type(option) is not int if choice == 'option' else option is not None)
            or type(at) not in (int, float) or not 0 <= at < 1e12):
        return None
    return dict(event=value['event'], choice=choice, option=option, at=at)


def digest(*parts):
    return hashlib.sha256('\0'.join(parts).encode()).hexdigest()


def event_kind(client, data):
    event = data.get('hook_event_name') or data.get('hookEventName')
    if client in ('claude', 'grok') and event in ('Notification', 'notification'):
        kind = data.get('notification_type') or data.get('notificationType')
        return NOTIFICATIONS.get(kind)
    if client == 'claude' and event == 'PermissionRequest':
        return DIALOGS.get(data.get('tool_name'), 'approval')
    if client == 'opencode':
        return {'permission.asked': 'approval', 'question.asked': 'question'}.get(event)
    if client == 'cursor' and event == 'afterAgentResponse':
        text = data.get('text')
        if isinstance(text, str) and text.strip():
            last = text.strip().splitlines()[-1].strip().strip('*').strip()
            if CURSOR_REQUEST.match(last):
                return 'question'
    return None


def asked(client, data):
    """The question and choices Claude Code is showing, or None. Never a command or a plan."""
    if (client != 'claude' or data.get('hook_event_name') != 'PermissionRequest'
            or data.get('tool_name') != 'AskUserQuestion'):
        return None
    value = data.get('tool_input')
    questions = value.get('questions') if isinstance(value, dict) else None
    if not isinstance(questions, list) or not questions or not isinstance(questions[0], dict):
        return None

    def short(text, limit):
        text = ' '.join(''.join(c if c.isprintable() else ' ' for c in text).split()) if isinstance(text, str) else ''
        return text if len(text) <= limit else text[:limit - 1].rstrip() + '…'

    question = short(questions[0].get('question'), QUESTION)
    if not question:
        return None
    if len(questions) > 1:
        question += f' (+{len(questions) - 1} more)'
    options = questions[0].get('options')
    choices = [short(option.get('label'), CHOICE) for option in options[:MAX_OPTIONS]
               if isinstance(option, dict)] if isinstance(options, list) else []
    return question, [choice for choice in choices if choice]


def clean_question(value):
    """Check the shape of a question from a paired device."""
    if not isinstance(value, dict):
        return None
    question, choices = _line(value.get('question'), QUESTION + 20), value.get('choices')
    if not question or not isinstance(choices, list) or len(choices) > MAX_OPTIONS:
        return None
    choices = [_line(choice, CHOICE) for choice in choices]
    return dict(question=question, choices=choices) if all(choices) else None


def keep_question(db, ident, question):
    """Store it beside the card, outside everything the shared log, search or model reads."""
    with db:
        db.execute('INSERT OR REPLACE INTO local_questions SELECT n.id,?,? FROM notifications n '
                   'JOIN mesh_events e ON e.notification=n.id JOIN agent_requests r ON r.event=e.event '
                   'WHERE n.id=? AND n.attention_dismissed=0 LIMIT 1',
                   (question[0], json.dumps(question[1]), ident))


def record_request(db, policy, client, kind, session, request, cwd='', pane='', *, scope='',
                   action='', task='', details=None, hook=False, question=None):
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
    body = '\n'.join(lines + _labels(kind, action, task))
    return record(db, app, KINDS[kind], body, policy, agent_scope=scope,
                  agent_details=details, agent_hook=hook,
                  agent_asked=dict(question=question[0], choices=question[1])
                  if question and policy.get('share_questions') else None)


def _labels(kind, action, task):
    task, action = public_label(task, 64), public_label(action)
    lines = ['Task: ' + task] if task and kind != 'test' else []
    return lines + ['Next: ' + action if action and kind != 'test' else STEPS[kind]]


def ping(db, policy, client, kind, *, session=None, action='', task='', detail='', steps=(),
         link='', options=(), reply=False):
    """Queue one outstanding explicit request per agent, session and reason."""
    # Consent happens only in the agent's own UI, so an approval has no reply.
    details = dict(detail=detail, steps=list(steps), link=link, options=list(options),
                   reply=reply and kind not in ('approval', 'test'))
    if any(details.values()):
        details = clean_request(kind, details)
        if not details:
            raise ValueError('invalid_request_details')
    else:
        details = None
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
            'SELECT e.event,n.id,n.body,r.extra FROM agent_requests r JOIN mesh_events e ON r.event=e.event '
            'JOIN notifications n ON n.id=e.notification WHERE r.scope=? AND n.attention_dismissed=0 '
            'AND e.device=? LIMIT 1', (scope, mesh.identity(db)[0])).fetchone()
        if row:
            same = (row[2].split('\n')[1:] == _labels(kind, action, task)
                    and json.loads(row[3] or 'null') == details)
            if same or not (details or action or task):
                return row[0]
            # The agent now asks for something else. Reusing this receipt
            # could hand it the answer to its previous question.
            _withdraw(db, *row[:2])
        ident = record_request(db, policy, client, kind, session, uuid.uuid4().hex,
                               cwd, pane, scope=scope, action=action, task=task, details=details)
        return db.execute('SELECT e.event FROM mesh_events e JOIN agent_requests r ON r.event=e.event '
                          'WHERE e.notification=? AND r.scope=?', (ident, scope)).fetchone()[0]


def _withdraw(db, event, ident):
    db.execute('UPDATE agent_requests SET resolved=1 WHERE event=?', (event,))
    mesh.dismiss(db, ident, commit=False)


def resolve(db, receipt):
    """Withdraw an explicit ping from this machine. Never act on the underlying request."""
    with db:
        if not db.in_transaction:
            db.execute('BEGIN IMMEDIATE')
        row = db.execute(
            'SELECT e.notification,n.attention_dismissed FROM agent_requests r '
            'JOIN mesh_events e ON e.event=r.event JOIN notifications n ON n.id=e.notification '
            'WHERE e.event=? AND r.scope IS NOT NULL AND r.hook=0 AND e.device=?',
            (receipt, mesh.identity(db)[0])).fetchone()
        if row is None:
            return False
        if not row[1]:
            _withdraw(db, receipt, row[0])
        return True


def answer(db, ident, choice, option=None):
    """Record what the user clicked and close the card everywhere. Never an approval."""
    with db:
        if not db.in_transaction:
            db.execute('BEGIN IMMEDIATE')
        rows = db.execute('SELECT r.event FROM agent_requests r JOIN mesh_events e ON e.event=r.event '
                          'WHERE e.notification=? AND r.extra IS NOT NULL', (ident,)).fetchall()
        if len(rows) != 1:
            return False
        response = clean_response(dict(event=rows[0][0], choice=choice, option=option, at=time.time()), rows[0])
        if not response or not mesh.store_response(db, response):
            return False
        mesh.dismiss(db, ident, response=response, commit=False)
        return True


def outcome(db, receipt):
    """None for an unknown local ping, '' while it is open, then the line for the agent."""
    rows = db.execute(
        'SELECT n.attention_dismissed,r.extra,r.answer,r.resolved FROM agent_requests r '
        'JOIN mesh_events e ON e.event=r.event JOIN notifications n ON n.id=e.notification '
        'WHERE e.event=? AND r.scope IS NOT NULL AND r.hook=0 AND e.device=?',
        (receipt, mesh.identity(db)[0])).fetchall()
    if not rows:
        return None
    dismissed, extra, reply, resolved = rows[0]
    if reply:
        reply = json.loads(reply)
        if reply['choice'] == 'option':
            return 'option: ' + json.loads(extra)['options'][reply['option']]
        return reply['choice']
    return ('resolved' if resolved else 'dismissed') if dismissed else ''


def wait(db, receipt, timeout=None):
    """Block until the user responds. Print one line and return the exit status."""
    deadline = None if timeout is None else time.monotonic() + timeout
    known = False
    while True:
        try:
            result = outcome(db, receipt)
            if result is None:
                if not known:
                    print('No matching local agent ping.', file=sys.stderr)
                    return 1
                # A card has to be closed before its history can be cleared.
                result = 'dismissed'
            known = True
            if result:
                print(result, flush=True)
                return 0
        except sqlite3.OperationalError:
            pass  # Briefly locked. A long wait must survive that.
        remaining = 1 if deadline is None else deadline - time.monotonic()
        if remaining <= 0:
            print('timeout', flush=True)
            return 3
        time.sleep(min(1, remaining))


def _problem(args):
    """Name an unusable option without repeating its value."""
    if (args.action and not public_label(args.action)) or (args.task and not public_label(args.task, 64)):
        return ('Use a short, non-sensitive phrase for the task or action. '
                'Omit commands, links, codes and private details.')
    if args.option and args.reason not in ('question', 'decision'):
        return '--option works only with question or decision.'
    if len(args.step) > MAX_STEPS:
        return f'Use --step at most {MAX_STEPS} times.'
    if args.option and not 2 <= len(args.option) <= MAX_OPTIONS:
        return f'Give --option two to {MAX_OPTIONS} times.'
    for name, values, limit in (('--detail', [args.detail] if args.detail else [], DETAIL),
                                ('--step', args.step, STEP), ('--option', args.option, OPTION)):
        if not all(public_text(value, limit) for value in values):
            return (f'{name} was not accepted. Use one plain line of up to {limit} characters. '
                    'Omit commands, links, codes and secrets.')
    if len({' '.join(option.split()).casefold() for option in args.option}) != len(args.option):
        return 'Make each --option different.'
    if args.link and not link_host(args.link):
        return ('--link was not accepted. Use an https page address of up to 300 characters, '
                'without a sign-in, port, question mark or # part.')
    return ''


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
            result = outcome(db, args.receipt)
            if result not in (None, '', 'resolved', 'dismissed'):
                print(result)
        elif args.command == 'wait':
            return wait(db, args.receipt, args.timeout)
        else:
            problem = _problem(args)
            if problem:
                print(problem, file=sys.stderr)
                return 1
            receipt = ping(db, config(), args.client, args.reason, session=args.session,
                           action=args.action, task=args.task, detail=args.detail, steps=args.step,
                           link=args.link, options=args.option, reply=args.wait)
            if not receipt:
                print('Ping disabled. Check the agent rule, app exclusions and presentation mode.', file=sys.stderr)
                return 1
            # A receipt proves local capture only. The peer may be offline.
            print(receipt, flush=True)
            # A running Codex session may still have the old ping instructions.
            # Keep the receipt and answer on stdout usable by scripts.
            if args.client == 'codex' and args.wait and args.option and os.environ.get('CODEX_THREAD_ID'):
                print('Use this card as the only question. Confirm the returned choice in chat. '
                      'A separate Codex question would stay open.', file=sys.stderr, flush=True)
            if args.reason in ('manual', 'sign-in') and not args.step and not args.link:
                print('Tip: next time add --step, --link and --wait so the user can act from the card '
                      'and you get the answer.', file=sys.stderr, flush=True)
            if args.wait:
                return wait(db, receipt, args.timeout)
        return 0
    except KeyboardInterrupt:
        return 130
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
            elif data.get('hook_event_name') == 'PermissionRequest':
                # Something else already answered. If a dialog does stay open,
                # Claude Code's delayed notification still reports it.
                return
        policy = config()
        db = connect()
        try:
            if wait and claude_status.announced(db, wait):
                # The delayed notification repeats a prompt we already carded,
                # possibly one the user has dismissed since.
                return
            # The local scope lets Go Mode find this session. It is not a ping.
            scope = digest('claude', 'hook', session) if client == 'claude' else ''
            question = asked(client, data)
            ident = record_request(db, policy, client, kind, session, request, cwd,
                                   os.environ.get('TMUX_PANE', ''), scope=scope, hook=True,
                                   question=question)
            if question and ident is not None:
                keep_question(db, ident, question)
            if wait and ident is not None:
                claude_status.remember(db, ident, wait)
        finally:
            db.close()
    except (ValueError, TypeError, OSError, RecursionError, sqlite3.Error):
        print('Stillwatch could not record an agent notification.', file=sys.stderr)
