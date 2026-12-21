// Only loaded by the private test compositor started from tests/gui_window.py.
import Clutter from 'gi://Clutter';
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import Shell from 'gi://Shell';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';
import {Extension} from 'resource:///org/gnome/shell/extensions/extension.js';

const IFACE = `<node><interface name="test.Probe">
    <method name="Windows"><arg type="s" direction="out"/></method>
    <method name="Overview"><arg type="b" direction="out"/></method>
    <method name="Key"><arg type="u" direction="in"/></method>
    <method name="Click"><arg type="d" direction="in"/><arg type="d" direction="in"/></method>
    <method name="Drag"><arg type="d" direction="in"/><arg type="d" direction="in"/><arg type="d" direction="in"/></method>
    <method name="Close"><arg type="s" direction="in"/></method>
    <method name="Capture"><arg type="s" direction="in"/><arg type="b" direction="out"/></method>
</interface></node>`;

export default class Probe extends Extension {
    enable() {
        if (GLib.getenv('STILLWATCH_WINDOW_TEST') !== 'private')
            throw new Error('This test needs an isolated session');
        const seat = global.stage.get_context().get_backend().get_default_seat();
        this._keyboard = seat.create_virtual_device(Clutter.InputDeviceType.KEYBOARD_DEVICE);
        this._pointer = seat.create_virtual_device(Clutter.InputDeviceType.POINTER_DEVICE);
        this._export = Gio.DBusExportedObject.wrapJSObject(IFACE, this);
        this._export.export(Gio.DBus.session, '/test/Probe');
        this._name = Gio.bus_own_name(Gio.BusType.SESSION, 'test.Probe', Gio.BusNameOwnerFlags.NONE, null, null, null);
    }

    /** Whether the overview that ends every login is still in the way. */
    Overview() {
        // Hiding it before startup is over would leave its keyboard grab behind.
        if (Main.layoutManager._startingUp || Main.overview.animationInProgress)
            return true;
        Main.overview.hide();
        return Main.overview.visible;
    }

    Windows() {
        return JSON.stringify(global.get_window_actors().map(({metaWindow: w}) => {
            const {x, y, width, height} = w.get_frame_rect();
            return {title: w.title, focus: w.has_focus(), attention: w.demands_attention,
                x, y, width, height};
        }));
    }

    Key(key) {
        const now = GLib.get_monotonic_time();
        this._keyboard.notify_keyval(now, key, Clutter.KeyState.PRESSED);
        this._keyboard.notify_keyval(now + 1, key, Clutter.KeyState.RELEASED);
    }

    Click(x, y) {
        const now = GLib.get_monotonic_time();
        this._pointer.notify_absolute_motion(now, x, y);
        this._pointer.notify_button(now + 1, Clutter.BUTTON_PRIMARY, Clutter.ButtonState.PRESSED);
        this._pointer.notify_button(now + 2, Clutter.BUTTON_PRIMARY, Clutter.ButtonState.RELEASED);
    }

    Drag(x, y, to) {
        const now = GLib.get_monotonic_time();
        this._pointer.notify_absolute_motion(now, x, y);
        this._pointer.notify_button(now + 1, Clutter.BUTTON_PRIMARY, Clutter.ButtonState.PRESSED);
        for (let step = 1; step <= 5; step++)
            this._pointer.notify_absolute_motion(now + 1 + step, x + (to - x) * step / 5, y);
        this._pointer.notify_button(now + 9, Clutter.BUTTON_PRIMARY, Clutter.ButtonState.RELEASED);
    }

    Close(title) {
        const actor = global.get_window_actors().find(a => a.metaWindow.title.includes(title));
        actor.metaWindow.delete(global.get_current_time());
    }

    CaptureAsync([path], invocation) {
        const stream = Gio.File.new_for_path(path).replace(null, false, Gio.FileCreateFlags.NONE, null);
        new Shell.Screenshot().screenshot(false, stream).then(() => {
            stream.close(null);
            invocation.return_value(new GLib.Variant('(b)', [true]));
        }).catch(error => invocation.return_dbus_error('test.Failed', error.message));
    }

    disable() {
        this._export?.unexport();
    }
}
