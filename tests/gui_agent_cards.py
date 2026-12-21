"""Exercise the GTK fallback and dismissed history using only fictional data.

Run with an isolated session bus, a disposable display and system PyGObject.
The fake focus result below cannot visit a real session.
"""
import os
from pathlib import Path
import sys
import tempfile
import time
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))


def widgets(root):
    yield root
    child = root.get_first_child()
    while child:
        yield from widgets(child)
        child = child.get_next_sibling()


def wait_for(predicate):
    end = time.monotonic() + 3
    ctx = GLib.MainContext.default()
    while time.monotonic() < end:
        if ctx.pending():
            ctx.iteration(False)
        if predicate():
            return
        time.sleep(0.005)
    raise AssertionError('Expected widget state did not appear')


def label_text(app):
    return '\n'.join(w.get_text() for w in widgets(app.list) if isinstance(w, Gtk.Label))


def button(app):
    return next((w for w in widgets(app.list) if isinstance(w, Gtk.Button)
                 and w.get_label() == 'Open conversation'), None)


with tempfile.TemporaryDirectory(prefix='stillwatch-gui-cards-') as tmp:
    os.environ.update(XDG_STATE_HOME=tmp, XDG_CONFIG_HOME=tmp, ADW_DISABLE_PORTAL='1', GTK_USE_PORTAL='0')
    import gi
    gi.require_version('Gtk', '4.0')
    gi.require_version('Adw', '1')
    from gi.repository import Adw, GLib, Gtk
    from stillwatch import agents, go_mode, history, mesh, popup

    db = history.connect()
    with db:
        mesh.identity(db, 'Studio')
    with patch('os.getcwd', return_value='/example/fixture'), patch.dict(os.environ, TMUX_PANE=''):
        receipt = agents.ping(db, {'enabled': True}, 'codex', 'manual', session='fixture-session',
                              action='Connect the watch to its dock', task='Watch setup')
    ref = agents.digest(receipt)[:32]
    target = dict(task='Set up the watch app', destination='alex@studio', position='7.0', id='a' * 20)

    def exercise(app, *_):
        app.register(None)
        app.activate()
        wait_for(lambda: button(app) is not None)
        text = label_text(app)
        assert 'Connect the watch to its dock' in text and 'Set up the watch app' in text
        assert 'alex@studio' in text and 'pane 7.0' in text
        assert 'fixture-session' not in text and 'request ' not in text
        if isinstance(app, popup.Attention):
            button(app).emit('clicked')
            wait_for(lambda: 'Ctrl+Shift+Space' in label_text(app))
            assert history.active_cards(db), 'Failed navigation lost an active request'
            button(app).emit('clicked')
            wait_for(lambda: not history.active_cards(db))
        else:
            # A dismissed ping can still find the correct named task.
            assert not history.active_cards(db)
            app.entry.set_text('unrelated')
            wait_for(lambda: app.stack.get_visible_child_name() == 'empty')
            app.entry.set_text('Set up the watch app')
            wait_for(lambda: button(app) is not None)
            assert 'Set up the watch app' in label_text(app)
            button(app).emit('clicked')
            wait_for(lambda: button(app) is not None)
            assert db.execute('SELECT count(*) FROM mesh_tombstones').fetchone() == (1,)
        app.window.close()  # Its timers may still run, so leave its database open.
        return 0

    with patch.object(go_mode, 'targets', side_effect=lambda refs: {ref: target.copy()} if ref in refs else {}), \
         patch.object(go_mode, 'visit', side_effect=[False, True, True]) as visit, \
         patch.object(Adw.Application, 'run', exercise):
        popup.run()
        history.viewer()
        assert visit.call_count == 3
        for call in visit.call_args_list:
            assert call.args == (ref, target['id'])

    # Visiting a request that takes a reply leaves it open. Beside an older
    # extension the window holds agent cards only, and it hands over to a new one.
    with patch('os.getcwd', return_value='/example/fixture'), patch.dict(os.environ, TMUX_PANE=''):
        receipt = agents.ping(db, {'enabled': True}, 'claude', 'manual', session='fixture-session',
                              action='Label the shelf', steps=['Print the label'], reply=True)
    ref = agents.digest(receipt)[:32]
    history.record(db, 'wezterm', 'Question: choose a target', 'Fictional', {'enabled': True})

    def reroute(app, *_):
        app.set_application_id('io.github.difflabai.Stillwatch.Second')  # The first is still on this bus.
        app.register(None)
        app.activate()
        wait_for(lambda: button(app) is not None)
        assert len(app.current) == 2
        app.owned[popup.GATE] = True
        app.reroute()
        assert 'Label the shelf' in label_text(app) and 'choose a target' not in label_text(app)
        wait_for(lambda: button(app) is not None)
        button(app).emit('clicked')
        wait_for(lambda: button(app) and button(app).get_sensitive())
        assert visit.call_count == 1 and agents.outcome(db, receipt) == ''
        app.owned[popup.CARDS] = True
        with patch.object(app, 'quit') as left:
            app.reroute()
            left.assert_called_once()
        app.close_requested()
        assert len(history.active_cards(db)) == 2, 'Handing over dismissed a card'
        app.window.destroy()
        return 0

    with patch.object(go_mode, 'targets', side_effect=lambda refs: {ref: target.copy()} if ref in refs else {}), \
         patch.object(go_mode, 'visit', return_value=True) as visit, patch.object(Adw.Application, 'run', reroute):
        popup.run()
    db.close()

print('GTK fallback, failed and verified navigation, and dismissed history passed.')
