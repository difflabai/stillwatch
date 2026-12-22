"""Run the real recorder against a pretend GNOME extension on an isolated bus.

Usage: dbus-run-session -- /usr/bin/python3 tests/bus_recorder.py
No window, model call, real history or real session is involved.
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

SOURCE = str(Path(__file__).resolve().parents[1] / 'src')
sys.path.insert(0, SOURCE)
PREFIX = 'io.github.difflabai.Stillwatch.'
RECORDER = '''
import subprocess, sys
from stillwatch import go_mode, history
launches = open(sys.argv[1], 'a', buffering=1)
class Window:
    def __init__(self, *args, **kwargs):
        launches.write('window\\n')
    def poll(self):
        return 0
history.subprocess.Popen = Window
target = dict(id='a' * 20, task='Example', destination='alex@studio', position='1.0')
go_mode.targets = lambda refs: {ref: dict(target) for ref in refs}
go_mode.visit = lambda ref, expected: True
history.recorder()
'''

with tempfile.TemporaryDirectory(prefix='stillwatch-bus-') as tmp:
    os.environ.update(HOME=tmp, XDG_STATE_HOME=tmp, XDG_CONFIG_HOME=tmp, CLAUDE_CONFIG_DIR=tmp, TMUX_PANE='',
                      PYTHONPATH=SOURCE, DISPLAY=':pretend')
    os.environ.pop('WAYLAND_DISPLAY', None)
    import dbus
    import dbus.service
    from dbus.mainloop.glib import DBusGMainLoop
    from gi.repository import GLib
    from stillwatch import agents, history, install, mesh
    DBusGMainLoop(set_as_default=True)
    policy = {**install.default_config(), 'present_attention': True}
    (Path(tmp) / 'stillwatch').mkdir(exist_ok=True)
    (Path(tmp) / 'stillwatch/config.json').write_text(json.dumps(policy))
    launches = Path(tmp) / 'launches'
    launches.touch()

    class Gate(dbus.service.Object):
        @dbus.service.signal(PREFIX + 'Gate', signature='s')
        def Action(self, payload):
            pass

        @dbus.service.signal(PREFIX + 'Gate', signature='t')
        def OpenRequested(self, ident):
            pass

    bus = dbus.SessionBus(private=True)
    gate = Gate(bus, '/io/github/difflabai/Stillwatch/Gate')
    events = []
    for name in ('Show', 'Withdraw', 'Opened', 'OpenFailed'):
        bus.add_signal_receiver(lambda value, name=name: events.append((name, value)), signal_name=name,
                                dbus_interface=PREFIX + 'Attention', path='/io/github/difflabai/Stillwatch/Attention')

    def wait_for(check, message, limit=8):
        end = time.monotonic() + limit
        while time.monotonic() < end:
            GLib.MainContext.default().iteration(False)
            if check():
                return
            time.sleep(0.01)
        raise AssertionError(message + f': {[name for name, _ in events]}')

    def shown(ident):
        return [item for name, value in events if name == 'Show' and (item := json.loads(value))['id'] == ident]

    db = history.connect()
    receipt = agents.ping(db, policy, 'claude', 'decision', session='fictional', action='Pick a color',
                          options=['Red', 'Blue'], reply=True)
    agent = db.execute('SELECT id FROM notifications').fetchone()[0]
    chat = history.record(db, 'wezterm', 'Question: choose a target', 'Fictional', policy)
    plain = agents.ping(db, policy, 'codex', 'manual', session='fictional')
    plain = db.execute('SELECT notification FROM mesh_events WHERE event=?', (plain,)).fetchone()[0]

    # An extension from before this version is already running.
    old = dbus.service.BusName(PREFIX + 'Gate', bus=bus)
    recorder = subprocess.Popen([sys.executable, '-c', RECORDER, str(launches)])
    try:
        wait_for(lambda: shown(chat) and launches.read_text(), 'Cards were not split between the gate and the window')
        assert not shown(agent) and not shown(plain), 'An old gate received an agent card'

        cards = dbus.service.BusName(PREFIX + 'Cards', bus=bus)
        wait_for(lambda: shown(agent) and shown(plain), 'A capable extension did not receive every card')
        count = len(launches.read_text().splitlines())
        wait_for(lambda: shown(agent)[-1]['agent']['canOpen'], 'The conversation was not matched')
        assert shown(agent)[-1]['agent']['options'] == ['Red', 'Blue']

        def act(**data):
            events.clear()
            gate.Action(json.dumps(data))

        # Invalid actions leave the request open and put its card back.
        for data in (dict(action='option', option=2), dict(action='approve'), dict(action='snooze', minutes=5)):
            act(id=agent, **data)
            wait_for(lambda: shown(agent), 'A failed action lost its card')
        for junk in ('[]', '{', '7', json.dumps(dict(id=str(agent), action='done')), json.dumps(dict(id=999, action='done'))):
            gate.Action(junk)
        assert agents.outcome(db, receipt) == ''

        act(id=agent, action='snooze', minutes=15)
        wait_for(lambda: ('Withdraw', agent) in events, 'Later did not withdraw the card')
        assert agents.outcome(db, receipt) == ''
        events.clear()
        with db:
            db.execute('UPDATE attention_snoozes SET until=0')
        wait_for(lambda: shown(agent), 'The card did not come back')

        # Visiting shrinks a card that takes a reply, and closes one that does not.
        events.clear()
        gate.OpenRequested(agent)
        wait_for(lambda: ('Opened', agent) in events, 'Opened was not reported')
        assert agents.outcome(db, receipt) == ''
        gate.OpenRequested(plain)
        wait_for(lambda: ('Withdraw', plain) in events, 'A visited card without a reply stayed open')

        act(id=agent, action='option', option=1)
        wait_for(lambda: ('Withdraw', agent) in events, 'The answer did not close the card')
        assert agents.outcome(db, receipt) == 'option: Blue'
        assert ('Withdraw', chat) not in events
        assert len(launches.read_text().splitlines()) == count, 'The window opened beside a capable extension'

        # Without the extension, the window takes over everything.
        old_name, new_name = old, cards
        del old, cards
        old_name.__del__(), new_name.__del__()
        wait_for(lambda: len(launches.read_text().splitlines()) > count, 'The window did not take over', limit=10)
        assert recorder.poll() is None

        # A desktop with cards turned off keeps recording, but shows nothing by either route.
        recorder.terminate()
        recorder.wait(5)
        (Path(tmp) / 'stillwatch/config.json').write_text(json.dumps({**policy, 'show_cards': False}))
        assert history.active_cards(db)
        for names in ((), ('Gate', 'Cards')):
            owned = [dbus.service.BusName(PREFIX + name, bus=bus) for name in names]
            events.clear()
            count = len(launches.read_text().splitlines())
            recorder = subprocess.Popen([sys.executable, '-c', RECORDER, str(launches)])
            wait_for(lambda: bus.name_has_owner(PREFIX + 'Filtering'), 'The recorder did not start')
            end = time.monotonic() + 3
            while time.monotonic() < end:
                GLib.MainContext.default().iteration(False)
                time.sleep(0.01)
            assert recorder.poll() is None and not [name for name, _ in events if name == 'Show']
            assert len(launches.read_text().splitlines()) == count, 'A window opened with cards turned off'
            recorder.terminate()
            recorder.wait(5)
    finally:
        if recorder.poll() is None:
            recorder.terminate()
            recorder.wait(5)
        db.close()
print('Recorder routing, card actions, Later and conversation visits passed.')
