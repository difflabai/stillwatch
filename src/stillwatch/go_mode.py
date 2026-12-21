"""Optional local Go Mode bridge. Navigation is always an explicit user action."""
import json
import re
import threading
import time


def _call(name, method, data=None, timeout=450):
    # Lazy import keeps the CLI and the recorder's non-GUI tests independent
    # of PyGObject. No command line, path, URI or action comes from a ping.
    from gi.repository import Gio, GLib
    bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
    params = GLib.Variant('(s)', (json.dumps(data),)) if data is not None else None
    result, = bus.call_sync(name, '/' + name.replace('.', '/'), name, method, params,
                            None, Gio.DBusCallFlags.NO_AUTO_START, timeout, None).unpack()
    return result


def _request(op, **fields):
    data = json.loads(_call('local.AgentAttention', 'Action', dict(op=op, **fields)))
    return data if isinstance(data, dict) else {}


def _valid(target):
    return (isinstance(target, dict)
            and all(isinstance(target.get(k), str) and target[k].isprintable()
                    and 0 < len(target[k]) <= 80 for k in ('destination', 'task', 'position'))
            and re.fullmatch(r'[0-9]{1,9}\.[0-9]{1,9}', target['position'])
            and (target.get('id') is None or
                 (isinstance(target['id'], str) and re.fullmatch('[a-f0-9]{20}', target['id']))))


def targets(refs):
    """A missing, locked or older desktop simply has no direct destinations."""
    refs = list(dict.fromkeys(refs))
    if not refs:
        return {}
    try:
        result = {}
        for i in range(0, len(refs), 50):
            batch = refs[i:i + 50]
            records = _request('request-targets', refs=batch).get('targets', {})
            result.update((ref, records[ref]) for ref in batch if _valid(records.get(ref)))
        return result
    except Exception:
        # D-Bus/GLib errors can include notification text. Don't log payloads.
        return {}


def visit(ref, expected):
    """Reuse the task picker's short-lived selection, then verify actual focus."""
    try:
        current = targets([ref]).get(ref)
        if not current or not current.get('id') or current['id'] != expected:
            return False
        selection = dict(id=expected, request=ref)
        try:
            accepted = _request('select', **selection).get('ok')
        except Exception:
            # The service may have accepted the selection before the reply
            # was lost. Only cancel this request's own picker selection.
            _request('cancel-selection', **selection)
            return False
        if not accepted:
            return False
        try:
            if _call('local.SmartSwap', 'Run') is not True:
                return False
            # Run only confirms admission. The task may move, SSH may fail,
            # or the user may switch apps while the shell is navigating.
            deadline = time.monotonic() + 4.3
            while time.monotonic() < deadline:
                time.sleep(0.12)
                now = targets([ref]).get(ref)
                if now and now.get('id') == expected and now.get('here') is True:
                    return True
            return False
        finally:
            _request('cancel-selection', **selection)
    except Exception:
        return False


def background(work, callback):
    """Keep D-Bus round trips and SSH handoff waits off the GTK/recorder loop."""
    from gi.repository import GLib

    def run():
        result = work()
        GLib.idle_add(callback, result)

    threading.Thread(target=run, daemon=True, name='stillwatch-go-mode').start()
