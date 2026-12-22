"""The agent card shared by the attention window and the history browser."""
import sqlite3
import sys
import time

import gi
gi.require_version('Gtk', '4.0')
from gi.repository import Gdk, Gio, GLib, Gtk, Pango

from . import agents, mesh
from .agent_cards import age
from .agents import link_host
from .history import snooze

STYLE = '''
    .agent-tag { color: #ffd886; font-size: 13px; font-weight: bold; }
    .agent-age { color: #c9c5bf; font-size: 12px; }
    .agent-title { color: #fffaf3; font-size: 21px; font-weight: bold; }
    .agent-start:focus { outline: none; }
    .agent-text { color: #ede9e2; font-size: 15px; }
    .agent-number { color: #ffd886; font-size: 15px; font-weight: bold; }
    .agent-place { background-color: #343230; color: #f1ede6; font-size: 13px; padding: 10px 12px; border-radius: 8px; }
    .agent-outcome { color: #ffd886; font-size: 14px; font-weight: bold; }
    .agent-problem { color: #ffb4a8; font-size: 14px; }
    .agent-footnote { color: #c9c5bf; font-size: 12px; }
    .agent-card button.primary, .agent-card button.secondary { border-radius: 10px; padding: 11px 16px; font-size: 14px; font-weight: bold; }
    .agent-card button.primary { background-color: #f8c65d; color: #251c0a; }
    .agent-card button.primary:hover { background-color: #ffd987; }
    .agent-card button.primary:focus-visible { outline: 3px solid #fffaf3; outline-offset: -4px; }
    .agent-card button.secondary { background-color: #403d39; color: #fbf8f3; }
    .agent-card button.secondary:hover { background-color: #54504a; }
    .agent-card .quiet { margin-left: -10px; }
    .agent-card .quiet > button, .agent-card .quiet > menubutton > button { color: #e4dfd7; font-size: 13px; font-weight: normal; padding: 6px 10px; }
    .history-root .agent-title { font-size: 17px; }
    .history-root .agent-text, .history-root .agent-number { font-size: 14px; }
    .history-root .agent-place { background-color: #303742; }
    .history-root .agent-card button.secondary { background-color: #3a424e; }
    .history-root .agent-card button.secondary:hover { background-color: #4a5462; }
'''


def label(text, *classes, **properties):
    widget = Gtk.Label(label=text, xalign=0, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR, **properties)
    for name in classes:
        widget.add_css_class(name)
    return widget


def save(db, ident, action, value=None):
    """Store one choice from a card. Return whether it was saved."""
    try:
        if action == 'snooze':
            return snooze(db, ident, value)
        if action != 'dismiss':
            return agents.answer(db, ident, action, value)
        mesh.dismiss(db, ident)
        return True
    except sqlite3.OperationalError as error:
        db.rollback()
        print('Card action failed:', type(error).__name__, file=sys.stderr, flush=True)
        return False


def later_menu(owner, choose):
    """A Later menu. The actions live on the card, so they go away with it."""
    group = Gio.SimpleActionGroup()
    snooze = Gio.SimpleAction.new('later', GLib.VariantType.new('i'))
    snooze.connect('activate', lambda _, minutes: choose(minutes.unpack()))
    group.add_action(snooze)
    owner.insert_action_group('card', group)
    menu = Gio.Menu()
    menu.append('In 15 minutes', 'card.later(15)')
    menu.append('In 1 hour', 'card.later(60)')
    return Gtk.MenuButton(label='Later', menu_model=menu)


def columns(options):
    """Side by side when the choices are short, otherwise stacked so nothing is cut off."""
    longest = max(map(len, options))
    return 3 if len(options) == 3 and longest <= 16 else 2 if len(options) != 3 and longest <= 28 else 1


class AgentCard(Gtk.Box):
    """One request, from who is asking down to the ways to finish it.

    act(action, value) handles done, cannot, option, snooze and dismiss, and
    returns whether it was saved. opened(role) runs once the user reaches the
    link's page or the conversation.
    """

    def __init__(self, destinations, request, item, act, opened, *, prefix='', clock='', outcome='',
                 pending=True, later=True, screen_height=0):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        self.add_css_class('agent-card')
        self.agent = agent = item['agent']
        self.act, self.opened = act, opened
        self.buttons = {}
        self.primary = None
        who = agent['who']

        top = Gtk.Box(spacing=8)
        icon = Gtk.Image(icon_name='chat-message-new-symbolic', pixel_size=18, valign=Gtk.Align.START)
        icon.add_css_class('agent-tag')
        icon.add_css_class('agent-start')
        icon.update_property([Gtk.AccessibleProperty.LABEL], [f'{who} needs you: {item["title"]}'])
        self.start = icon
        top.append(icon)
        reason = agent['tag'].partition('·')[2].strip()
        top.append(label(f'{prefix}{who} {"needs you" if pending else "asked"}  ·  {reason}', 'agent-tag', hexpand=True))
        self.clock = Gtk.Label(label=clock, valign=Gtk.Align.START)
        self.clock.add_css_class('agent-age')
        self.fixed_clock = bool(clock)
        top.append(self.clock)
        self.append(top)
        self.tick()

        self.append(self._text(item['title'], 'agent-title'))
        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        if screen_height:
            # A long request scrolls by itself, so its buttons stay in view.
            # Allow for the rest of the card and the window around it.
            taken = 430 + len(item['title']) // 42 * 28
            if agent['options'] and agent['canReply']:
                taken += 54 * -(-len(agent['options']) // columns(agent['options']))
            scroller = Gtk.ScrolledWindow(child=body, hscrollbar_policy=Gtk.PolicyType.NEVER, can_focus=False,
                                          vscrollbar_policy=Gtk.PolicyType.EXTERNAL, overlay_scrolling=False,
                                          propagate_natural_height=True,
                                          max_content_height=max(120, screen_height - taken))

            def scrolls():
                scroller.set_can_focus(True)
                scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
                return GLib.SOURCE_REMOVE

            def resized(view):
                # Only with something to scroll: a Tab stop and a lasting
                # scrollbar. GTK is still placing widgets here, so wait.
                if view.get_upper() > scroller.get_max_content_height() and not scroller.get_can_focus():
                    GLib.idle_add(scrolls)
            scroller.get_vadjustment().connect('changed', resized)
            self.append(scroller)
        else:
            self.append(body)
        if agent['why']:
            body.append(self._text(agent['why'], 'agent-text'))
        if agent['steps']:
            body.append(self._steps(agent['steps']))
        elif agent['bare'] and pending:
            if agent['choices']:  # Otherwise the heading and the place say all there is.
                body.append(self._text('Choices: ' + ', '.join(agent['choices']), 'agent-text'))
        elif agent['missing'] and pending:
            body.append(self._text(f'{who} didn’t include the steps. Open the conversation to see them.', 'agent-text'))
            if not (agent['canOpen'] or agent['shortcut']):
                body.append(self._text(agent['detail'], 'agent-text'))  # Where to find it.
        elif not (agent['why'] or agent['link'] or agent['options']):
            body.append(self._text(agent['detail'], 'agent-text'))
        if agent['options'] and not (agent['canReply'] and pending):
            body.append(self._text('Choices: ' + ', '.join(agent['options']), 'agent-text'))
        place = Gtk.Box(spacing=8)
        place.add_css_class('agent-place')
        place.append(Gtk.Image(icon_name='computer-symbolic', pixel_size=16, valign=Gtk.Align.START))
        task = agent['task'] if agent['task'] not in item['title'] else ''
        place.append(self._text('  ·  '.join(filter(None, (task, agent['location']))), hexpand=True))
        body.append(place)
        if agent['shortcut'] and not agent['canOpen']:
            body.append(self._text(agent['shortcut'], 'agent-text'))
        if outcome:
            self.append(label(outcome, 'agent-outcome'))

        self.problem = label('', 'agent-problem', visible=False, selectable=True, can_focus=False)
        self.problem.connect('notify::label', lambda widget, _: widget.set_visible(bool(widget.get_label())))
        self.append(self.problem)
        self._actions(destinations, request, pending, later)

    @staticmethod
    def _text(text, *classes, **properties):
        # The mouse can select it, but Tab goes from button to button.
        return label(text, *classes, selectable=True, can_focus=False, **properties)

    def _steps(self, steps):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        for number, step in enumerate(steps, 1):
            row = Gtk.Box(spacing=8)
            count = Gtk.Label(label=f'{number}.', width_chars=2, xalign=0, valign=Gtk.Align.START)
            count.add_css_class('agent-number')
            row.append(count)
            row.append(self._text(step, 'agent-text', hexpand=True))
            box.append(row)
        return box

    def _button(self, role, text, action):
        button = Gtk.Button(label=text)
        button.connect('clicked', lambda *_: action())
        return self._register(role, button)

    def _register(self, role, button):
        inside = button.get_child()
        if isinstance(inside, Gtk.Label):
            inside.set_wrap(True)
            inside.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
            inside.set_justify(Gtk.Justification.CENTER)
        self.buttons[role] = button
        return button

    def _actions(self, destinations, request, pending, later):
        agent = self.agent
        replies = agent['canReply'] and pending
        # In order of how directly each one finishes the request.
        ways = []
        host = link_host(agent['link'])
        if host:
            button = self._button('link', 'Open ' + host, lambda: self.open_link())
            button.set_tooltip_text(agent['link'])
            ways.append(button)
        choices = None
        if replies and agent['options']:
            choices = self._choices(agent['options'], primary=not ways and pending)
        if agent['canOpen']:
            ways.append(self._register('open', destinations.gtk_button(request, self.problem, self.opened)))
        if replies:
            ways.append(self._button('done', 'Done', lambda: self._do('done')))
        quiet_dismiss = bool(ways or choices)
        if pending and not quiet_dismiss:
            ways.append(self._button('dismiss', 'Dismiss', lambda: self._do('dismiss')))
        if pending and ways and not (choices and not host):
            self.primary = ways.pop(0)
            self.primary.add_css_class('primary')
            self.append(self.primary)
        if choices:
            self.append(choices)
        if ways:
            row = Gtk.Box(spacing=10, homogeneous=True)
            for button in ways:
                button.add_css_class('secondary')
                row.append(button)
            if not pending:
                row.set_halign(Gtk.Align.START)
            self.append(row)
        if not pending:
            return

        quiet = Gtk.Box(spacing=6)
        quiet.add_css_class('quiet')
        if later:
            menu = later_menu(self, lambda minutes: self._do('snooze', minutes))
            self.buttons['later'] = menu
            quiet.append(menu)
        if replies:
            quiet.append(self._button('cannot', 'Can’t do this', lambda: self._do('cannot')))
        if quiet_dismiss:
            quiet.append(self._button('dismiss', 'Dismiss', lambda: self._do('dismiss')))
        for role in ('later', 'cannot', 'dismiss'):
            if role in self.buttons and self.buttons[role] is not self.primary:
                self.buttons[role].add_css_class('flat')
        if quiet.get_first_child():
            self.append(quiet)
        if agent['bare']:
            return
        who = agent['who']
        self.append(label(f'{who} gets your answer.' if replies else
                          f'Closing this doesn’t notify {who}. Reply in the conversation.', 'agent-footnote'))

    def _choices(self, options, primary):
        across = columns(options)
        grid = Gtk.Grid(column_spacing=10, row_spacing=8, column_homogeneous=True)
        for index, text in enumerate(options):
            button = self._button(f'option{index}', text, lambda index=index: self._do('option', index))
            button.set_hexpand(True)
            button.add_css_class('primary' if primary else 'secondary')
            grid.attach(button, index % across, index // across, 1, 1)
        return grid

    def _do(self, action, value=None):
        if not self.act(action, value):
            self.problem.set_text('That wasn’t saved. Please try again.')

    def open_link(self):
        link = self.agent['link']
        if not link_host(link):
            return

        def launched(launcher, result):
            try:
                launcher.launch_finish(result)
            except GLib.Error:
                self.problem.set_text('Couldn’t open the page. Its address is ' + link)
            else:
                self.problem.set_text('')
                self.opened('link')

        Gtk.UriLauncher.new(link).launch(self.get_root(), None, launched)

    def tick(self):
        """Keep the age current without rebuilding the card or moving focus."""
        if not self.fixed_clock:
            self.clock.set_text(age(self.agent['received'], time.time()))

    def focused(self):
        """The button with the keyboard, or '' when it is elsewhere."""
        root = self.get_root()
        focus = root and root.get_focus()
        return next((role for role, button in self.buttons.items()
                     if focus and (focus is button or focus.is_ancestor(button))), '')


def install_style(extra):
    provider = Gtk.CssProvider()
    provider.load_from_string(extra + STYLE)
    Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), provider,
                                              Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
