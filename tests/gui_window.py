"""Check the attention window in a private, headless GNOME Shell.

Usage: /usr/bin/python3 tests/gui_window.py [directory for desktop captures]
It starts its own bus, compositor and home directory, uses fictional data and
never reaches the real desktop. The window is started the way the recorder
does it: from the background, without an activation token.
"""
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
DISPLAY = 'stillwatch-test'
ENTER, TAB, SPACE = 0xff0d, 0xff09, 0x20


def outer():
    with tempfile.TemporaryDirectory(prefix='stillwatch-window-', dir=os.environ.get('XDG_RUNTIME_DIR')) as tmp:
        base = Path(tmp)
        env = {key: value for key, value in os.environ.items() if key in ('PATH', 'LANG', 'USER', 'LOGNAME')}
        env.update(HOME=str(base / 'home'), XDG_RUNTIME_DIR=str(base / 'run'), TEST_ROOT=tmp,
                   GSETTINGS_BACKEND='keyfile', LIBGL_ALWAYS_SOFTWARE='true', GDK_BACKEND='wayland',
                   XDG_CURRENT_DESKTOP='GNOME', XDG_SESSION_TYPE='wayland', GSK_RENDERER='cairo', GIO_USE_VFS='local',
                   GDK_DISABLE='portals', STILLWATCH_WINDOW_TEST='private', PYTHONPATH=str(ROOT / 'src'))
        for name in ('CONFIG', 'STATE', 'CACHE', 'DATA'):
            env[f'XDG_{name}_HOME'] = str(base / name.lower())
        for name in ('home', 'run', 'config', 'state', 'cache', 'data'):
            (base / name).mkdir(mode=0o700)
        extension = base / 'data/gnome-shell/extensions/probe@stillwatch.test'
        extension.mkdir(parents=True)
        shutil.copy(ROOT / 'tests/fixtures/window_probe.js', extension / 'extension.js')
        version = subprocess.check_output(['gnome-shell', '--version'], text=True).split()[2].split('.')[0]
        (extension / 'metadata.json').write_text(json.dumps({
            'name': 'Probe', 'description': 'Private test', 'uuid': 'probe@stillwatch.test', 'shell-version': [version]}))
        # A pretend browser records the address instead of opening it.
        browser = base / 'browser'
        browser.write_text(f'#!/bin/sh\necho "$1" >> {base}/opened\n')
        browser.chmod(0o700)
        apps = base / 'data/applications'
        apps.mkdir()
        (apps / 'test-browser.desktop').write_text(
            '[Desktop Entry]\nType=Application\nName=Test browser\nMimeType=x-scheme-handler/https;\n'
            f'Exec={browser} %u\n')
        (base / 'config/mimeapps.list').write_text('[Default Applications]\nx-scheme-handler/https=test-browser.desktop\n')
        try:
            return subprocess.run(['dbus-run-session', '--', sys.executable, __file__, '--private', *sys.argv[1:]],
                                  env=env, timeout=110).returncode
        finally:
            # The private bus can start a document portal, which mounts a folder here.
            subprocess.run(['fusermount3', '-uq', str(base / 'run/doc')], stderr=subprocess.DEVNULL)


def inner(captures):
    base = Path(os.environ['TEST_ROOT'])
    assert os.environ['HOME'] == str(base / 'home') and os.environ['STILLWATCH_WINDOW_TEST'] == 'private'
    for schema, key, value in (('org.gnome.shell', 'disable-user-extensions', 'false'),
                               ('org.gnome.shell', 'welcome-dialog-last-shown-version', "'100.0'"),
                               ('org.gnome.shell', 'enabled-extensions', "['probe@stillwatch.test']"),
                               ('org.gnome.desktop.interface', 'enable-hot-corners', 'false')):
        subprocess.run(['gsettings', 'set', schema, key, value], check=True)
    log = open(base / 'shell.log', 'w')
    shell = subprocess.Popen(['gnome-shell', '--headless', '--virtual-monitor', '1280x800', '--no-x11', '--mode=user',
                              '--wayland-display=' + DISPLAY], stdout=log, stderr=log)
    children = [shell]
    os.environ['WAYLAND_DISPLAY'] = DISPLAY
    from gi.repository import Gio, GLib
    bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)

    def probe(method, signature='()', *args):
        return bus.call_sync('test.Probe', '/test/Probe', 'test.Probe', method, GLib.Variant(signature, args),
                             None, Gio.DBusCallFlags.NONE, 5000, None).unpack()

    def windows():
        return json.loads(probe('Windows')[0])

    def wait_for(check, message, limit=12):
        end = time.monotonic() + limit
        while time.monotonic() < end:
            try:
                if result := check():
                    return result
            except GLib.Error:
                pass
            time.sleep(0.05)
        raise AssertionError(f'{message}: {windows()}')

    def attention():
        return next((w for w in windows() if 'Attention' in w['title']), None)

    def focused():
        window = attention()
        return window if window and window['focus'] else None

    def capture(name):
        if captures:
            time.sleep(0.3)
            probe('Capture', '(s)', str(Path(captures).resolve() / (name + '.png')))

    from stillwatch import agents, history, install, mesh
    policy = {**install.default_config(), 'present_attention': True}
    db = history.connect()
    with db:
        mesh.identity(db, 'Laptop')

    def open_window():
        # The recorder has no window, so it has no activation token to pass on.
        env = {key: value for key, value in os.environ.items() if key != 'XDG_ACTIVATION_TOKEN'}
        window = subprocess.Popen([sys.executable, '-m', 'stillwatch', 'attention'], env=env)
        children.append(window)
        return window

    try:
        wait_for(lambda: probe('Windows'), 'The private shell did not start', 40)
        # Login ends in the overview, which would swallow the typing below.
        wait_for(lambda: not probe('Overview')[0], 'The overview stayed open', 30)
        # The user is busy in another window when the request arrives.
        editor = ('import gi; gi.require_version("Gtk", "4.0"); from gi.repository import Gtk\n'
                  'app = Gtk.Application()\n'
                  'def start(app):\n'
                  '    w = Gtk.ApplicationWindow(application=app, title="Editor", default_width=900, default_height=640)\n'
                  '    view = Gtk.TextView(); w.set_child(view); w.present(); view.grab_focus()\n'
                  'app.connect("activate", start); app.run()')
        children.append(subprocess.Popen([sys.executable, '-c', editor]))
        frame = wait_for(lambda: next((w for w in windows() if w['focus']), None), 'The editor has no focus')
        probe('Click', '(dd)', frame['x'] + 200, frame['y'] + 300)
        for key in b'typing':
            probe('Key', '(u)', key)

        receipt = agents.ping(db, policy, 'claude', 'manual', session='one', action='Turn on the nightly backup',
                              detail='The new version can’t go out until backups run.',
                              steps=['Open the backup page', 'Switch Nightly backup on'],
                              link='https://backups.example.com/garden', reply=True)
        chosen = Gio.AppInfo.get_default_for_uri_scheme('https').get_id()
        assert chosen == 'test-browser.desktop', chosen
        window = open_window()
        wait_for(focused, 'The window did not appear in front with the keyboard')
        # Someone still typing must not trigger the main button.
        probe('Key', '(u)', ENTER)
        time.sleep(0.9)
        assert not (base / 'opened').exists() and agents.outcome(db, receipt) == ''
        capture('desktop-window')

        for key in b'hello there friend':
            probe('Key', '(u)', key)
            time.sleep(0.12)
        assert not (base / 'opened').exists(), 'Typing pressed a button'
        time.sleep(0.9)

        # Enter opens the page. The request stays until the user answers it.
        probe('Key', '(u)', ENTER)
        wait_for(lambda: (base / 'opened').exists(), 'The page did not open')
        assert (base / 'opened').read_text() == 'https://backups.example.com/garden\n'
        time.sleep(0.5)
        assert attention() and agents.outcome(db, receipt) == ''
        capture('desktop-after-link')

        # A second request comes forward when the window is behind others.
        frame = next(w for w in windows() if w['title'] == 'Editor')
        probe('Click', '(dd)', frame['x'] + 5, frame['y'] + 300)
        wait_for(lambda: attention() and not focused(), 'The editor did not come back')
        second = agents.ping(db, policy, 'codex', 'question', session='two', action='Pick a label color',
                             options=['Red', 'Blue'], reply=True)
        wait_for(focused, 'A new request stayed behind the other window')
        time.sleep(1)
        assert focused()['height'] <= 800
        capture('desktop-two-requests')

        # The link keeps its place, so repeating Enter can't answer. Done is one Tab away.
        probe('Key', '(u)', TAB)
        time.sleep(0.2)
        probe('Key', '(u)', SPACE)
        wait_for(lambda: agents.outcome(db, receipt) == 'done', 'Done was not saved')
        probe('Key', '(u)', ENTER)
        assert agents.outcome(db, second) == ''
        time.sleep(0.9)
        # Equal choices have no default. Tab reaches the first one.
        probe('Key', '(u)', ENTER)
        time.sleep(0.5)
        assert agents.outcome(db, second) == ''
        capture('desktop-options')
        if captures:
            frame = attention()
            probe('Drag', '(ddd)', frame['x'] + 45, frame['y'] + 118, frame['x'] + 170)
            capture('desktop-selection')

        # The title bar puts an agent request off instead of dismissing it.
        plain = history.record(db, 'wezterm', 'Question: choose a target', 'Fictional.', {**policy, 'enabled': True})
        wait_for(lambda: len(history.active_cards(db)) == 2, 'The plain alert is missing')
        time.sleep(1.5)
        probe('Close', '(s)', 'Attention')
        assert window.wait(5) == 0
        assert agents.outcome(db, second) == '' and list(history.snoozes(db)) != []
        assert db.execute('SELECT attention_dismissed FROM notifications WHERE id=?', (plain,)).fetchone() == (1,)

        # It returns when due, and Tab then Space picks the first choice.
        with db:
            db.execute('UPDATE attention_snoozes SET until=1')
        window = open_window()
        wait_for(focused, 'The request did not come back')
        time.sleep(0.9)
        probe('Key', '(u)', TAB)
        time.sleep(0.2)
        probe('Key', '(u)', SPACE)
        wait_for(lambda: agents.outcome(db, second) == 'option: Red', 'The keyboard did not pick a choice')
        assert window.wait(5) == 0
        errors = [line for line in (base / 'shell.log').read_text().splitlines() if 'JS ERROR' in line]
        assert not errors, errors
    except BaseException:
        capture('failure')
        print('\n'.join((base / 'shell.log').read_text().splitlines()[-15:]), file=sys.stderr)
        raise
    finally:
        db.close()
        for child in reversed(children):
            child.send_signal(signal.SIGTERM)
        for child in children:
            try:
                child.wait(5)
            except subprocess.TimeoutExpired:
                child.kill()
    print('Private GNOME Shell: focus, safe Enter, link, answers, new requests and closing passed.')


if __name__ == '__main__':
    if '--private' in sys.argv:
        inner(sys.argv[2] if len(sys.argv) > 2 else '')
    else:
        sys.exit(outer())
