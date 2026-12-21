#!/usr/bin/python3
"""Persistent, explicit-dismissal attention cards for model-approved alerts."""
import datetime as dt
import sys
import os
from pathlib import Path

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Adw, Gio, GLib, Gtk, Gdk, Gsk, Pango
from .history import active_cards, connect
from . import agent_cards, mesh

SEVERE_DEMO = '--demo-severe' in sys.argv
DEMO = '--demo' in sys.argv or SEVERE_DEMO
SMOKE = '--smoke-test' in sys.argv
CAPTURE = '--capture' in sys.argv

GATE = 'io.github.difflabai.Stillwatch.Gate'
CARDS = 'io.github.difflabai.Stillwatch.Cards'

class Attention(Adw.Application):
    def __init__(self):
        super().__init__(application_id=('io.github.difflabai.Stillwatch.Demo.Severe' if SEVERE_DEMO else 'io.github.difflabai.Stillwatch.Demo') if DEMO else 'io.github.difflabai.Stillwatch.Attention', flags=Gio.ApplicationFlags.DEFAULT_FLAGS)
        self.window = None
        self.db = connect()
        self.current = []
        self.destinations = agent_cards.Destinations(self.render)
        self.requests = {}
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
            self.window = Adw.ApplicationWindow(application=self, title='Stillwatch — Example' if DEMO else 'Stillwatch — Attention', default_width=620, default_height=380)
            self.window.set_modal(True)
            self.window.connect('close-request', self.close_requested)
            provider = Gtk.CssProvider()
            provider.load_from_string('''
                .attention-root { background: #171b22; color: #e9edf3; }
                .attention-content { border: 3px solid #f6c556; border-radius: 10px; background: #25221a; }
                .attention-content.severe { border-color: #ff6b6b; background: #24191d; }
                .attention-tag { color: #ffdb85; font-size: 11px; font-weight: bold; letter-spacing: 1px; }
                .severe .attention-tag { color: #ff8b8b; }
                .attention-title { color: #fff3f3; font-size: 19px; font-weight: bold; }
                .attention-body { color: #eadfe1; font-size: 14px; }
                .attention-dismiss { background: #9d7819; color: white; padding: 10px 24px; font-weight: bold; }
                .severe .attention-dismiss { background: #cf4254; }
                .agent .attention-dismiss { background: #403d39; color: #fbf8f3; }
                .agent .suggested-action { background: #f8c65d; color: #251c0a; font-weight: bold; }
                .agent .attention-place { background: #36332e; color: #f1ede6; padding: 10px; border-radius: 8px; }
            ''')
            Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
            self.toolbar = Adw.ToolbarView()
            self.toolbar.add_css_class('attention-root')
            self.window.set_content(self.toolbar)
            header = Adw.HeaderBar()
            header.set_title_widget(Adw.WindowTitle(title='Stillwatch', subtitle='Example preview' if DEMO else 'Needs your attention'))
            self.toolbar.add_top_bar(header)
            self.scroller = Gtk.ScrolledWindow(vexpand=True, hscrollbar_policy=Gtk.PolicyType.NEVER)
            self.toolbar.set_content(self.scroller)
            self.list = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14, margin_start=18, margin_end=18, margin_top=12, margin_bottom=18)
            self.scroller.set_child(self.list)
            if not DEMO:
                def sync():
                    active = [row[0] for row in self.rows()]
                    if active != self.current:
                        self.render()
                        if not self.current:
                            self.quit()
                    else:
                        self.destinations.update(self.requests.values())
                    return GLib.SOURCE_CONTINUE
                GLib.timeout_add_seconds(1, sync)
        self.render()
        if not self.current and not DEMO:
            self.quit()
            return
        self.window.present()
        default = self.window.get_default_widget()
        if default:
            default.grab_focus()
        if SMOKE:
            GLib.timeout_add(1200, lambda: (self.quit(), GLib.SOURCE_REMOVE)[1])
        if CAPTURE:
            GLib.timeout_add(600, self.capture)

    def render(self):
        self.window.set_default_widget(None)
        child = self.list.get_first_child()
        while child:
            after = child.get_next_sibling()
            self.list.remove(child)
            child = after
        if DEMO:
            if SEVERE_DEMO:
                rows = [(-1, 'Service Monitor · Example', 'Production is down', 'The service is unavailable and needs immediate intervention.\n\nThis is a demonstration; no outage is happening.', 'severe')]
            else:
                rows = [(-1, 'Coding Agent · Example', 'The agent needs your sudo approval', 'The agent is waiting for you to run a sudo command before it can continue.\n\nThis is a demonstration; no command needs to be run.', 'attention')]
        else:
            rows = self.rows()
            self.requests = {row[0]: agent_cards.read(self.db, row[0]) for row in rows}
            self.destinations.update(self.requests.values())
        self.current = [row[0] for row in rows]
        for ident, app, title, body, severity in rows:
            request = self.requests.get(ident)
            agent = None
            if request:
                item = self.destinations.card(request)
                agent, title = item['agent'], item['title']
                body = agent['detail']
                if agent['shortcut'] and not agent['canOpen']:
                    body += '\n' + agent['shortcut']
            card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
            card.add_css_class('attention-content')
            if agent:
                card.add_css_class('agent')
            if severity == 'severe':
                card.add_css_class('severe')
            inside = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, margin_start=22, margin_end=22, margin_top=20, margin_bottom=20)
            card.append(inside)
            tag = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            tag.append(Gtk.Image(icon_name='chat-message-new-symbolic' if agent else 'dialog-warning-symbolic', pixel_size=22))
            text = 'DROP EVERYTHING · SEVERE' if severity == 'severe' else 'NEEDS YOUR ATTENTION'
            if agent:
                text = agent['tag']
            label = Gtk.Label(label=('EXAMPLE · ' if DEMO else '') + text, xalign=0)
            label.add_css_class('attention-tag')
            tag.append(label)
            inside.append(tag)
            if not agent:
                source = Gtk.Label(label=app, xalign=0, ellipsize=Pango.EllipsizeMode.END)
                source.add_css_class('dim-label')
                inside.append(source)
            heading = Gtk.Label(label=title, xalign=0, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR, selectable=True)
            heading.add_css_class('attention-title')
            inside.append(heading)
            content = Gtk.Label(label=body, xalign=0, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR, selectable=True)
            content.add_css_class('attention-body')
            inside.append(content)
            if agent:
                location = Gtk.Label(label=agent['location'], xalign=0, wrap=True,
                                     wrap_mode=Pango.WrapMode.WORD_CHAR, selectable=True)
                location.add_css_class('attention-place')
                inside.append(location)
            bottom = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=14)
            hint = 'Dismiss closes the alert without sending a reply.' if agent else 'Stays here until you dismiss it'
            stays = Gtk.Label(label=hint, xalign=0, hexpand=True, wrap=True)
            stays.add_css_class('dim-label')
            stays.add_css_class('caption')
            bottom.append(stays)
            if not DEMO:
                history = Gtk.Button(label='History')
                history.connect('clicked', lambda *_: Gio.DesktopAppInfo.new('io.github.difflabai.Stillwatch.desktop').launch([], None))
                bottom.append(history)
            dismiss = Gtk.Button(label='Dismiss Example' if DEMO else 'Dismiss')
            dismiss.set_receives_default(True)
            dismiss.add_css_class('attention-dismiss')
            dismiss.connect('clicked', lambda _, item=ident: self.dismiss(item))
            bottom.append(dismiss)
            primary = dismiss
            if agent and agent['canOpen']:
                def opened(row_id=ident, original=request):
                    # The agent still expects an answer to a request that takes one.
                    if not original.can_reply and original == agent_cards.read(self.db, row_id) and row_id in self.current:
                        self.dismiss(row_id)
                primary = self.destinations.gtk_button(request, content, opened)
                bottom.append(primary)
            inside.append(bottom)
            self.list.append(card)
            if ident == self.current[0]:
                self.window.set_default_widget(primary)
                primary.grab_focus()

    def dismiss(self, ident):
        if DEMO:
            self.quit()
            return
        mesh.dismiss(self.db, ident)
        self.render()
        if not self.current:
            self.quit()

    def close_requested(self, *_):
        if not DEMO and not self.transferring:
            for ident in self.current:
                mesh.dismiss(self.db, ident)
        return False

    def capture(self):
        # Render our own widget, without capturing the user's desktop or other apps.
        paintable = Gtk.WidgetPaintable.new(self.list)
        snapshot = Gtk.Snapshot()
        width, height = self.list.get_width(), self.list.get_height()
        paintable.snapshot(snapshot, width, height)
        node = snapshot.to_node()
        if node:
            renderer = Gsk.Renderer.new_for_surface(self.window.get_surface())
            texture = renderer.render_texture(node, None)
            texture.save_to_png(str(Path(os.environ.get('STILLWATCH_SCREENSHOT_DIR', '.')) / ('severe.png' if SEVERE_DEMO else 'attention.png')))
            renderer.unrealize()
        return GLib.SOURCE_REMOVE

def run(demo=False, severe=False, smoke=False, capture=False):
    global DEMO, SEVERE_DEMO, SMOKE, CAPTURE
    DEMO, SEVERE_DEMO, SMOKE, CAPTURE = demo, severe, smoke, capture
    Attention().run([sys.argv[0]])
