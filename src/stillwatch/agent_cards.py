"""Turn known synthetic requests into directions for a person at this desktop."""
from dataclasses import dataclass
import json
import re
import time

from . import go_mode
from .agents import KINDS, SOURCES, STEPS, digest, link_host, public_label, request_kind


REASONS = {'approval': 'Approval request', 'question': 'Question', 'decision': 'Decision',
           'sign-in': 'Sign in', 'manual': 'Manual step', 'test': 'Delivery test'}
HEADINGS = {'approval': 'Review a request', 'question': 'Answer a question',
            'decision': 'Choose an option', 'sign-in': 'Sign in to continue',
            'manual': 'Check the next step', 'test': KINDS['test']}


@dataclass(frozen=True)
class Request:
    ref: str
    app: str
    kind: str
    device: str
    project: str
    pane: str
    task: str
    action: str
    why: str = ''
    steps: tuple = ()
    link: str = ''
    options: tuple = ()
    reply: bool = False
    received: int = 0
    asked: str = ''  # From local_questions, so only on the device where it was asked.
    choices: tuple = ()

    @property
    def can_reply(self):
        return self.reply and self.kind not in ('approval', 'test')

    @property
    def bare(self):
        """The agent only signalled that it waits. Nothing here is worth interrupting for."""
        return self.kind != 'test' and not (self.action or self.why or self.steps or self.link
                                            or self.options or self.can_reply)

    def card(self, target=None):
        """The normal fields also work in a shell loaded before this update."""
        task = self.task
        detail = STEPS[self.kind]
        place = [self.device, self.project, self.pane]
        shortcut = ''
        if target:
            # The task name is local presentation data, never shared history.
            task = target['task']
            place = [target['destination'], 'pane ' + target['position'], self.project]
            shortcut = f'In Go Mode, press Ctrl+Shift+Space, search for “{task}” and press Enter.'
        location = '  ·  '.join(part for part in place if part)
        title = self.asked or self.action or task or HEADINGS[self.kind]
        if self.action:
            detail = f'Open “{task}” for details.' if task else f'Reply in {self.app} when you’re ready.'
        if not target and self.kind != 'test' and (not self.action or not task):
            where = f'Open {self.app}' + (f' on {self.device}' if self.device != 'This device' else '')
            if self.pane:
                where += f' in tmux pane {self.pane.split()[-1]}'
            elif self.project:
                where += f' in the “{self.project}” project'
            detail = where + '. ' + detail
        tag = self.app + '  ·  ' + REASONS[self.kind]
        # Older GNOME sessions have a blocking Dismiss-only dialog. Tell
        # the user how to release it before using the task picker.
        body = detail
        if shortcut:
            body = ('' if self.action else detail + '\n') + 'Press Esc to dismiss. ' + shortcut
        return dict(app=tag + '  ·  ' + location, title=title, body=body,
                    agent=dict(tag=tag, location=location, detail=detail, shortcut=shortcut,
                               canOpen=bool(target and target.get('id')),
                               who=self.app, why=self.why, steps=list(self.steps), link=self.link,
                               linkHost=link_host(self.link), options=list(self.options),
                               canReply=self.can_reply, received=self.received, task=task, kind=self.kind,
                               bare=self.bare, choices=list(self.choices),
                               missing=not (self.steps or self.link or self.options)
                               and self.kind in ('manual', 'sign-in', 'question', 'decision')))


def read(db, ident):
    return read_requests(db, ident).get(ident)


def read_requests(db, ident=None):
    # Only tagged captures qualify. Neither desktop text nor a project name
    # can identify a target or grant the right to navigate. A client can repeat
    # one notification, so use its first event. Never mix devices.
    where = ' AND n.id=?' if ident is not None else ''
    rows = db.execute(
        'SELECT n.id,e.event,e.label,n.app,n.title,n.body,r.extra,n.received,'
        'q.question,q.choices,min(e.rowid) FROM notifications n '
        'LEFT JOIN local_questions q ON q.notification=n.id '
        'JOIN mesh_events e ON e.notification=n.id JOIN agent_requests r ON r.event=e.event '
        f"WHERE n.category='agent' AND n.severity='attention'{where} "
        'GROUP BY n.id HAVING count(DISTINCT e.device)=1', (ident,) if where else ())
    return {key: request for key, *row, _ in rows if (request := _parse(*row))}


def fallback_rows(rows, requests, gate, actionable):
    """Which active rows belong in the GTK window instead of GNOME Shell.

    An extension loaded before this update still owns the gate but can only
    dismiss. It keeps ordinary cards; agent cards need the window's actions.
    A bare request has none, so it never opens a window over the user's work.
    """
    if actionable:
        return []
    if not gate:
        return list(rows)
    return [row for row in rows if (request := requests.get(row[0])) and not request.bare]


def _parse(event, device, app, title, body, extra, received, asked, choices):
    kind = request_kind(title)
    if app not in SOURCES.values() or not kind:
        return None
    lines = body.split('\n')
    locator = lines[0].removeprefix(device + ' · ').split(' · ')
    if not lines[0].startswith(device + ' · ') or not re.fullmatch('request [a-f0-9]{8}', locator[-1]):
        return None
    pane = project = task = action = ''
    for part in locator[:-1]:
        if re.fullmatch(r'tmux %[0-9]{1,9}', part):
            pane = part
        elif re.fullmatch(r'[\w][\w .-]{0,55}', part):
            project = part
    for line in lines[1:]:
        if line.startswith('Next: '):
            action = public_label(line[6:])
        elif line.startswith('Task: '):
            task = public_label(line[6:], 64)
    ref = digest(event)[:32] if app in ('Codex', 'Claude Code') and kind != 'test' else ''
    details = json.loads(extra) if extra else {}
    return Request(ref, app, kind, ' '.join(device.split()), project, pane, task, action,
                   details.get('detail', ''), tuple(details.get('steps', ())), details.get('link', ''),
                   tuple(details.get('options', ())), details.get('reply', False), int(received),
                   asked or '', tuple(json.loads(choices or '[]')))


def age(received, now):
    minutes = int((now - received) // 60)
    if minutes < 1:
        return 'Just now'
    if minutes < 60:
        return f'{minutes} min ago'
    count, unit = (minutes // 60, 'hour') if minutes < 1440 else (minutes // 1440, 'day')
    return f'{count} {unit}{"" if count == 1 else "s"} ago'


def outcomes(db, idents):
    """How each finished request ended, in words for its history card."""
    result = {}
    for ident in idents:
        row = db.execute('SELECT r.extra,r.answer,r.resolved,n.app FROM mesh_events e '
                         'JOIN agent_requests r ON r.event=e.event JOIN notifications n ON n.id=e.notification '
                         'WHERE n.id=? AND n.attention_dismissed=1 ORDER BY r.answer IS NULL,e.rowid LIMIT 1',
                         (ident,)).fetchone()
        if not row:
            continue
        details, answer = json.loads(row[0] or '{}'), json.loads(row[1] or 'null')
        if answer:
            result[ident] = 'You answered: ' + (details['options'][answer['option']] if answer['choice'] == 'option'
                                                else {'done': 'Done', 'cannot': 'Can’t do this'}[answer['choice']])
        elif row[2]:
            result[ident] = f'Closed by {row[3]}'
        elif details.get('reply'):
            result[ident] = 'Closed without an answer'
    return result


class Destinations:
    """Batch lookups for the current page or a search of retained requests."""

    def __init__(self, changed):
        self.changed = changed
        self.refs = set()
        self.targets = {}
        self.busy = False
        self.next_check = 0
        self.fast_until = 0

    def update(self, requests):
        refs = {request.ref for request in requests if request and request.ref}
        if refs != self.refs:
            self.refs = refs
            self.targets = {k: v for k, v in self.targets.items() if k in refs}
            self.next_check = 0
            self.fast_until = time.monotonic() + 8
        if not refs or self.busy or time.monotonic() < self.next_check:
            return
        self.busy = True

        def receive(values):
            self.busy = False
            if refs != self.refs:
                self.next_check = 0
                return
            # A paired event can arrive just before Go Mode's peer scan.
            now = time.monotonic()
            self.next_check = now + (0.5 if now < self.fast_until and refs - values.keys() else 3)
            # A desktop focus change alone mustn't rebuild a modal or move
            # keyboard focus. Only the click path needs to check 'here'.
            for target in values.values():
                target.pop('here', None)
            if values != self.targets:
                self.targets = values
                self.changed()

        go_mode.background(lambda: go_mode.targets(refs), receive)

    def card(self, request):
        return request.card(self.targets.get(request.ref))

    def matching(self, requests, query):
        """Search live task names and locations without storing them in history."""
        query = query.casefold()
        matches = []
        for ident, request in requests.items():
            target = self.targets.get(request.ref)
            if target and any(query in value.casefold() for value in
                              (target['task'], target['destination'], 'pane ' + target['position'])):
                matches.append(ident)
        return matches

    def visit(self, request, finished):
        token = self.targets.get(request.ref, {}).get('id') if request else None
        if token:
            go_mode.background(lambda: go_mode.visit(request.ref, token), finished)
        else:
            finished(False)

    def gtk_button(self, request, status, opened):
        """Show a manual route on failure. Never consume a failed visit."""
        from gi.repository import Gtk
        button = Gtk.Button(label='Open conversation')
        shortcut = self.card(request)['agent']['shortcut']

        def finished(ok):
            button.set_sensitive(True)
            button.set_label('Open conversation')
            if ok:
                status.set_text('')
                opened('open')
            else:
                status.set_text('Couldn’t open the conversation. ' + shortcut)

        def clicked(*_):
            button.set_sensitive(False)
            button.set_label('Opening…')
            self.visit(request, finished)

        button.connect('clicked', clicked)
        return button
