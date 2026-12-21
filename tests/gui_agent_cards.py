"""Exercise the GTK fallback and dismissed history using only fictional data.

Run with an isolated session bus, a disposable display and system PyGObject.
The fake focus result below cannot visit a real session.
"""
import os
from pathlib import Path
import sqlite3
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

    # The remaining actions, first in the window and then in history.
    for (ident, *_) in history.active_cards(db):
        mesh.dismiss(db, ident)

    def press(app, name):
        next(w for w in widgets(app.list) if isinstance(w, Gtk.Button) and w.get_label() == name).emit('clicked')

    def ask(session, **details):
        with patch('os.getcwd', return_value='/example/fixture'), patch.dict(os.environ, TMUX_PANE=''):
            receipt = agents.ping(db, {'enabled': True}, 'grok', 'question', session=session, reply=True, **details)
        return receipt, db.execute('SELECT notification FROM mesh_events WHERE event=?', (receipt,)).fetchone()[0]

    plants, plants_id = ask('plants', action='Choose a plant', options=['Basil', 'Mint'])
    paint, paint_id = ask('paint', action='Paint the fence')
    shed, shed_id = ask('shed', action='Tidy the shed')
    with db:
        db.execute('UPDATE notifications SET received=received-3600*3 WHERE id=?', (shed_id,))

    def act(app, *_):
        app.set_application_id('io.github.difflabai.Stillwatch.Third')
        app.register(None)
        app.activate()
        assert app.current == [shed_id, paint_id, plants_id]
        assert '3 hours ago' in label_text(app) and 'didn’t include the steps' in label_text(app)

        # The clock moves on without a new card or a change of focus.
        card = app.cards[shed_id]
        card.buttons['cannot'].grab_focus()
        assert card.focused() == 'cannot'
        with patch('time.time', return_value=time.time() + 3600):
            app.sync()
        assert app.cards[shed_id] is card and card.focused() == 'cannot'
        assert '4 hours ago' in label_text(app)

        # A new request goes below, so nothing moves under the pointer.
        late, late_id = ask('late', action='Lock the gate')
        app.sync()
        assert app.current == [shed_id, paint_id, plants_id, late_id] and app.cards[shed_id] is card

        press(app, 'Can’t do this')
        assert agents.outcome(db, shed) == 'cannot' and app.current[0] == paint_id
        with patch('stillwatch.agents.answer', side_effect=sqlite3.OperationalError):
            press(app, 'Done')
        assert 'wasn’t saved' in label_text(app) and agents.outcome(db, paint) == ''
        app.cards[paint_id].agent.activate_action('card.later', GLib.Variant('i', 60))
        assert paint_id not in app.current and 3500 < history.snoozes(db)[paint_id] - time.time() < 3601
        assert agents.outcome(db, paint) == ''

        # Closing the window puts the rest off without answering or dismissing.
        app.close_requested()
        assert not history.active_cards(db) and agents.outcome(db, plants) == agents.outcome(db, late) == ''
        assert 800 < history.snoozes(db)[late_id] - time.time() < 901
        app.window.destroy()
        return 0

    def review(app, *_):
        app.set_application_id('io.github.difflabai.Stillwatch.Fourth')
        app.register(None)
        app.activate()
        text = label_text(app)
        assert 'You answered: Can’t do this' in text and text.count('Back at ') == 3
        press(app, 'Mint')
        assert agents.outcome(db, plants) == 'option: Mint' and 'You answered: Mint' in label_text(app)
        agents.resolve(db, paint)
        app.render()
        assert 'Closed by Grok Build' in label_text(app)
        app.window.destroy()
        return 0

    with patch.object(go_mode, 'targets', return_value={}):
        with patch.object(Adw.Application, 'run', act):
            popup.run()
        with patch.object(Adw.Application, 'run', review):
            history.viewer()
    db.close()

print('GTK fallback, navigation, answers, Later, closing and history outcomes passed.')
