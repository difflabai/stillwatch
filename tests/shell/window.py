"""A full-screen window that records what is typed into it, for the shell check.

With an address it stands in for the browser that a card opened.
"""
import os
import sys
from pathlib import Path

import gi
gi.require_version('Gtk', '4.0')
from gi.repository import Gtk

if os.environ.get('WAYLAND_DISPLAY') != 'stillwatch-test':
    raise SystemExit('Refusing to open windows outside the test session')
SITE = sys.argv[1:]
ROOT = Path(os.environ['TEST_ROOT'])
app = Gtk.Application(application_id='org.example.StillwatchBrowser' if SITE else 'org.example.StillwatchTest')


def activate(application):
    window = Gtk.ApplicationWindow(application=application, title='Example site' if SITE else 'Example editor')
    entry = Gtk.Entry(text=SITE[0] if SITE else '', placeholder_text='Example work in progress', margin_start=60, margin_end=60,
                      valign=Gtk.Align.CENTER)
    entry.connect('changed', lambda *_: (ROOT / 'typed').write_text(entry.get_text()))
    window.set_child(entry)
    window.fullscreen()
    window.present()
    entry.grab_focus()
    entry.set_position(-1)
    if SITE:
        (ROOT / 'typed').write_text(SITE[0])


app.connect('activate', activate)
app.run()
