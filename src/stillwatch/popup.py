#!/usr/bin/python3
"""Persistent, explicit-dismissal attention cards for model-approved alerts."""
import sys
import os
import time
from pathlib import Path

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Adw, Gio, GLib, Gtk, Gdk, Gsk, Pango
from .history import active_cards, connect, snooze
from . import agent_cards, mesh
from .card_widgets import AgentCard, install_style, later_menu, save

SEVERE_DEMO = '--demo-severe' in sys.argv
DEMO = '--demo' in sys.argv or SEVERE_DEMO
SMOKE = '--smoke-test' in sys.argv
CAPTURE = '--capture' in sys.argv

GATE = 'io.github.difflabai.Stillwatch.Gate'
CARDS = 'io.github.difflabai.Stillwatch.Cards'
WIDTH = 620
# A window that appears while the user types must not take their Enter or Space
# as an answer.
SETTLE = 0.7

class Attention(Adw.Application):
    def __init__(self):
        super().__init__(application_id=('io.github.difflabai.Stillwatch.Demo.Severe' if SEVERE_DEMO else 'io.github.difflabai.Stillwatch.Demo') if DEMO else 'io.github.difflabai.Stillwatch.Attention', flags=Gio.ApplicationFlags.DEFAULT_FLAGS)
        self.window = None
        self.db = connect()
        self.current = []
        self.destinations = agent_cards.Destinations(self.render)
        self.requests = {}
        self.cards = {}
        self.arriving = False
        self.ready_at = 0
        self.transferring = False
        self.owned = {}
        if not DEMO:
            def owner_changed(connection, sender, path, interface, signal, parameters, _data=None):
                name, _, owner = parameters.deep_unpack()
                self.owned[name] = bool(owner)
                self.reroute()
            self.bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
            def watch(name):
                subscription = self.bus.signal_subscribe('org.freedesktop.DBus', 'org.freedesktop.DBus', 'NameOwnerChanged', '/org/freedesktop/DBus', name, Gio.DBusSignalFlags.NONE, owner_changed, None)
                self.owned[name] = self.bus.call_sync('org.freedesktop.DBus', '/org/freedesktop/DBus', 'org.freedesktop.DBus', 'NameHasOwner', GLib.Variant('(s)', (name,)), None, Gio.DBusCallFlags.NONE, 1000, None).unpack()[0]
                return subscription
            self.gate_subscription = watch(GATE)
            self.cards_subscription = watch(CARDS)

    def rows(self):
        """Only the cards GNOME Shell isn't already showing."""
        rows = active_cards(self.db, newest=True)
        gate = self.owned.get(GATE)
        requests = {row[0]: agent_cards.read(self.db, row[0]) for row in rows} if gate else {}
        return agent_cards.fallback_rows(rows, requests, gate, gate and self.owned.get(CARDS))

    def reroute(self):
        if self.owned.get(GATE) and self.owned.get(CARDS):
            self.transferring = True
            self.quit()
        elif self.window:
            self.render()
            if not self.current:
                self.quit()

    def do_activate(self):
        Adw.StyleManager.get_default().set_color_scheme(Adw.ColorScheme.FORCE_DARK)
        if not self.window:
            self.window = Adw.ApplicationWindow(application=self, title='Stillwatch — Example' if DEMO else 'Stillwatch — Attention', default_width=WIDTH)
            self.window.connect('close-request', self.close_requested)
            self.window.connect('notify::is-active', self.activated)
            keys = Gtk.EventControllerKey(propagation_phase=Gtk.PropagationPhase.CAPTURE)
            keys.connect('key-pressed', self.key_pressed)
            self.window.add_controller(keys)
            install_style('''
                .attention-root { background: #171b22; color: #e9edf3; }
                .attention-content { border: 3px solid #f6c556; border-radius: 10px; background: #25221a; }
                .attention-content.severe { border-color: #ff6b6b; background: #24191d; }
                .attention-content.agent { border: 2px solid #dca84b; border-radius: 18px; background: #242220; }
                .attention-tag { color: #ffdb85; font-size: 11px; font-weight: bold; letter-spacing: 1px; }
                .severe .attention-tag { color: #ff8b8b; }
                .attention-title { color: #fff3f3; font-size: 19px; font-weight: bold; }
                .attention-body { color: #eadfe1; font-size: 14px; }
                .attention-dismiss { background: #9d7819; color: white; padding: 10px 24px; font-weight: bold; }
                .severe .attention-dismiss { background: #cf4254; }
                .attention-closing { color: #bcc3cd; font-size: 12px; }
            ''')
            # Leave room for the panel, the title bar and a card's own buttons.
            monitors = self.window.get_display().get_monitors()
            self.height = min((monitors.get_item(i).get_geometry().height for i in range(monitors.get_n_items())), default=800)
            self.toolbar = Adw.ToolbarView()
            self.toolbar.add_css_class('attention-root')
            self.window.set_content(self.toolbar)
            header = Adw.HeaderBar()
            self.heading = Adw.WindowTitle(title='Stillwatch', subtitle='Example preview' if DEMO else 'Needs your attention')
            header.set_title_widget(self.heading)
            if not DEMO:
                history = Gtk.Button(label='History', tooltip_text='Show past notifications and answers')
                history.connect('clicked', lambda *_: Gio.DesktopAppInfo.new('io.github.difflabai.Stillwatch.desktop').launch([], self.window.get_display().get_app_launch_context()))
                header.pack_start(history)
            self.toolbar.add_top_bar(header)
            self.scroller = Gtk.ScrolledWindow(vexpand=True, hscrollbar_policy=Gtk.PolicyType.NEVER,
                                               propagate_natural_height=True, max_content_height=max(300, self.height - 130))
            self.toolbar.set_content(self.scroller)
            page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, margin_start=18, margin_end=18, margin_top=6, margin_bottom=16)
            self.list = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
            page.append(self.list)
            clicks = Gtk.GestureClick(propagation_phase=Gtk.PropagationPhase.CAPTURE)
            clicks.connect('pressed', self.pressed)
            self.list.add_controller(clicks)
            self.closing = Gtk.Label(label='Close this window to see agent requests again in 15 minutes.', wrap=True, justify=Gtk.Justification.CENTER, visible=False)
            self.closing.add_css_class('attention-closing')
            page.append(self.closing)
            # Give cards the height they ask for, not the least they can shrink to.
            self.scroller.set_child(Gtk.Viewport(child=page, vscroll_policy=Gtk.ScrollablePolicy.NATURAL))
            if not DEMO:
                GLib.timeout_add_seconds(1, self.sync)
        self.render()
        if not self.current and not DEMO:
            self.quit()
            return
        self.present()
        self.focus_first()
        if SMOKE:
            GLib.timeout_add(1200, lambda: (self.quit(), GLib.SOURCE_REMOVE)[1])
        if CAPTURE:
            GLib.timeout_add(600, self.capture)

    def sync(self):
        active = {row[0] for row in self.rows()}
        if active != set(self.current):
            added = active - set(self.current)
            self.render()
            if not self.current:
                self.quit()
            elif added and not self.window.is_active():
                # GNOME only shows "window is ready" when a window behind others
                # asks for attention. Opening it again brings it forward.
                self.window.set_visible(False)
                self.present()
        else:
            self.destinations.update(self.requests.values())
        for card in self.cards.values():
            if card.agent:
                card.agent.tick()
        return GLib.SOURCE_CONTINUE

    def present(self):
        self.arriving = True
        self.window.present()

    def activated(self, *_):
        if self.arriving and self.window.is_active():
            self.arriving = False
            self.settle()

    def settle(self):
        """Ignore input meant for whatever was here a moment ago."""
        self.ready_at = time.monotonic() + SETTLE

    def unsettled(self):
        if time.monotonic() >= self.ready_at:
            return False
        self.settle()  # Still typing or clicking. Wait for a pause.
        return True

    def key_pressed(self, _controller, keyval, _keycode, _state):
        if keyval in (Gdk.KEY_Return, Gdk.KEY_KP_Enter, Gdk.KEY_ISO_Enter, Gdk.KEY_space):
            return self.unsettled()
        if Gdk.keyval_to_unicode(keyval) > 32:
            self.settle()  # Text meant for another window. The next Space is part of it.
        return False

    def pressed(self, gesture, *_):
        if self.unsettled():
            gesture.set_state(Gtk.EventSequenceState.CLAIMED)

    def focus_first(self):
        if self.current:
            self.cards[self.current[0]].focus()

    def leading(self):
        """The top card and its main button. A new one needs a moment to be read."""
        if not self.current:
            return None
        card = self.cards[self.current[0]]
        return self.current[0], next((role for role, button in card.buttons.items() if button is card.primary), '')

    def demo_row(self):
        if SEVERE_DEMO:
            return (-1, 'Service Monitor · Example', 'Production is down', 'The service is unavailable and needs immediate intervention.\n\nThis is a demonstration; no outage is happening.', 'severe')
        self.requests = {-1: agent_cards.Request(
            '', 'Coding Agent', 'manual', 'Laptop', 'garden-app', '', 'Garden planner',
            'Turn on the nightly backup', 'The new version can’t go out until backups run. This is only an example.',
            ('Open the backup page and sign in', 'Switch “Nightly backup” on', 'Check that it says “Next run: tonight”'),
            'https://backups.example.com/garden', (), True, int(time.time()))}
        return (-1, 'Coding Agent · Example', '', '', 'attention')

    def render(self):
        if DEMO:
            rows = [self.demo_row()]
        else:
            rows = self.rows()
            self.requests = {row[0]: agent_cards.read(self.db, row[0]) for row in rows}
            self.destinations.update(self.requests.values())
            # Nothing should move under the pointer. New cards go below the
            # ones on screen, except severe ones.
            order = {ident: index for index, ident in enumerate(self.current)}
            rows.sort(key=lambda row: (row[4] != 'severe', order.get(row[0], len(order))))
        focused = next(((ident, card.focused()) for ident, card in self.cards.items() if card.focused()), None)
        changed = [row[0] for row in rows] != self.current
        before = self.leading()
        self.current = [row[0] for row in rows]
        old, self.cards = self.cards, {}
        for row in rows:
            ident, *_ = row
            request = self.requests.get(ident)
            item = self.destinations.card(request) if request else None
            key = (row, item)
            card = old.get(ident)
            if not card or card.key != key:
                changed = True
                card = Card(self, row, request, item, key)
            self.cards[ident] = card
        for ident, card in old.items():
            if self.cards.get(ident) is not card:
                self.list.remove(card)
        previous = None
        for ident in self.current:
            card = self.cards[ident]
            if card.get_parent():
                self.list.reorder_child_after(card, previous)
            else:
                self.list.insert_child_after(card, previous)
            previous = card
        count = len(rows)
        if not DEMO:
            self.heading.set_subtitle(f'{count} things need your attention' if count > 1 else 'Needs your attention')
        self.closing.set_visible(not DEMO and any(
            request and not request.bare for request in map(self.requests.get, self.current)))
        self.window.set_default_widget(self.cards[self.current[0]].primary if self.current else None)
        if focused:
            ident, role = focused
            card, before = self.cards.get(ident), old[ident]
            if not card:
                self.focus_first()
            elif card is not before:
                # Follow the main button if it changed, else stay on the same one.
                card.focus('' if before.buttons.get(role) is before.primary else role)
        if before and self.leading() != before:
            self.settle()
        if changed and self.window.get_mapped() and not self.window.is_maximized():
            self.window.set_default_size(self.window.get_width(), -1)

    def act(self, ident, action, value=None):
        """Save one choice from a card. Return whether it was saved."""
        if DEMO:
            self.quit()
            return True
        if save(self.db, ident, action, value) or ident not in {row[0] for row in self.rows()}:
            self.render()
            if not self.current:
                self.quit()
            return True
        return False

    def opened(self, ident, request, role):
        """The page or the conversation is in front. Keep a request that takes an answer."""
        if DEMO or ident not in self.current or request != agent_cards.read(self.db, ident):
            return
        if role == 'open' and not request.can_reply:
            self.act(ident, 'dismiss')

    def close_requested(self, *_):
        if not DEMO and not self.transferring:
            for ident in self.current:
                # Closing the window isn't an answer, so an agent's request comes back.
                if not agent_cards.read(self.db, ident):
                    mesh.dismiss(self.db, ident)
                elif not snooze(self.db, ident, 15):
                    print('A request could not be put off. It stays open.', file=sys.stderr)
        return False

    def capture(self):
        # Render our own widget, without capturing the user's desktop or other apps.
        widget = self.window.get_content()
        paintable = Gtk.WidgetPaintable.new(widget)
        snapshot = Gtk.Snapshot()
        width, height = widget.get_width(), widget.get_height()
        paintable.snapshot(snapshot, width, height)
        node = snapshot.to_node()
        if node:
            renderer = Gsk.Renderer.new_for_surface(self.window.get_surface())
            texture = renderer.render_texture(node, None)
            name = os.environ.get('STILLWATCH_SCREENSHOT_NAME') or ('severe' if SEVERE_DEMO else 'attention')
            texture.save_to_png(str(Path(os.environ.get('STILLWATCH_SCREENSHOT_DIR', '.')) / (name + '.png')))
            renderer.unrealize()
        return GLib.SOURCE_REMOVE

class Card(Gtk.Box):
    """A framed card: an agent request, or the plain alert for everything else."""

    def __init__(self, app, row, request, item, key):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.key = key
        self.agent = None
        self.buttons = {}
        ident, source, title, body, severity = row
        self.add_css_class('attention-content')
        frame = dict(margin_start=22, margin_end=22, margin_top=20, margin_bottom=20)
        if item:
            self.add_css_class('agent')
            self.agent = AgentCard(
                app.destinations, request, item, lambda action, value: app.act(ident, action, value),
                lambda role: app.opened(ident, request, role), prefix='Example  ·  ' if DEMO else '',
                screen_height=app.height)
            for name, value in frame.items():
                self.agent.set_property(name, value)
            self.append(self.agent)
            if DEMO:
                self.agent.open_link = app.quit
            self.buttons, self.primary = self.agent.buttons, self.agent.primary
            # With several equal choices none is preselected, so a stray Enter
            # never picks one. Tab goes from the top of the card to the first.
            self.agent.start.set_focusable(not self.primary)
            return
        if severity == 'severe':
            self.add_css_class('severe')
        inside = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, **frame)
        self.append(inside)
        tag = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        tag.append(Gtk.Image(icon_name='dialog-warning-symbolic', pixel_size=22))
        text = 'DROP EVERYTHING · SEVERE' if severity == 'severe' else 'NEEDS YOUR ATTENTION'
        label = Gtk.Label(label=('EXAMPLE · ' if DEMO else '') + text, xalign=0)
        label.add_css_class('attention-tag')
        tag.append(label)
        inside.append(tag)
        origin = Gtk.Label(label=source, xalign=0, ellipsize=Pango.EllipsizeMode.END)
        origin.add_css_class('dim-label')
        inside.append(origin)
        for text, style in ((title, 'attention-title'), (body, 'attention-body')):
            label = Gtk.Label(label=text, xalign=0, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR, selectable=True)
            label.add_css_class(style)
            inside.append(label)
        bottom = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=14)
        stays = Gtk.Label(label='Stays here until you dismiss it', xalign=0, hexpand=True, wrap=True)
        stays.add_css_class('dim-label')
        stays.add_css_class('caption')
        bottom.append(stays)
        if severity != 'severe' and not DEMO:
            later = later_menu(self, lambda minutes: app.act(ident, 'snooze', minutes))
            self.buttons['later'] = later
            bottom.append(later)
        dismiss = Gtk.Button(label='Dismiss Example' if DEMO else 'Dismiss')
        dismiss.add_css_class('attention-dismiss')
        dismiss.connect('clicked', lambda *_: app.act(ident, 'dismiss'))
        bottom.append(dismiss)
        self.buttons['dismiss'] = self.primary = dismiss
        inside.append(bottom)

    focused = AgentCard.focused

    def focus(self, role=''):
        (self.buttons.get(role) or self.primary or self.agent.start).grab_focus()

def run(demo=False, severe=False, smoke=False, capture=False):
    global DEMO, SEVERE_DEMO, SMOKE, CAPTURE
    DEMO, SEVERE_DEMO, SMOKE, CAPTURE = demo, severe, smoke, capture
    Attention().run([sys.argv[0]])
