import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';

const emitted = [];
const sources = [];
let startFiltering, stopFiltering, receive, retry;
let opens = 0, focuses = 0, banners = 0;
class Notification {
    constructor(source, title, body) { Object.assign(this, {source, title, body}); }
    destroy(reason = 2) { this.reason = reason; this.source.notifications = this.source.notifications.filter(item => item !== this); }
}
class Tray {
    _showNotification() { banners++; }
    emit() {}
}
class InjectionManager {
    constructor() { this.restore = []; }
    overrideMethod(prototype, name, replacement) {
        const original = prototype[name];
        this.restore.push(() => { prototype[name] = original; });
        prototype[name] = replacement(original);
    }
    clear() { this.restore.reverse().forEach(restore => restore()); }
}
const Main = {messageTray: new Tray(), modalCount: 0, sessionMode: {isLocked: false}};
Main.messageTray.getSources = () => sources;
const context = {
    console, Main, InjectionManager, Extension: class {},
    MessageTray: {MessageTray: Tray, Notification, NotificationDestroyedReason: {DISMISSED: 2, EXPIRED: 1}},
    ModalDialog: {ModalDialog: class {
        dialogLayout = {add_style_class_name() {}, remove_style_class_name() {}};
        contentLayout = {destroy_all_children() {}, add_child() {}};
        close() {} destroy() {} clearButtons() { this.buttons = []; } setInitialKeyFocus() {}
        addButton(options) {
            this.buttons.push(options);
            if (options.label === 'Dismiss')
                this.dismiss = options.action;
            return {add_style_class_name() {}, grab_key_focus() { focuses++; }};
        }
        open() { return ++opens > 1; }
    }},
    Gio: {DBusExportedObject: {wrapJSObject() { return {export() {}, emit_signal(name, value) { emitted.push({name, payload: JSON.parse(value.values[0])}); }, unexport() {}}; }},
        DBus: {session: {signal_subscribe(...args) { receive = args.at(-1); return 1; }, signal_unsubscribe() {}}},
        BusNameWatcherFlags: {NONE: 0},
        bus_watch_name(_bus, name, _flags, on, off) {
            assert.equal(name, 'io.github.difflabai.Stillwatch.Filtering');
            startFiltering = on;
            stopFiltering = off;
            return 1;
        },
        bus_unwatch_name() {},
        BusType: {SESSION: 1}, BusNameOwnerFlags: {NONE: 0}, DBusSignalFlags: {NONE: 0},
        bus_own_name() { return 1; }, bus_unown_name() {}},
    GLib: {Variant: class { constructor(signature, values) { this.values = values; }},
        timeout_add_seconds(_priority, _seconds, callback) { retry = callback; return 1; },
        source_remove() { retry = null; }},
    St: {BoxLayout: class { add_child() {} }, Icon: class {}, Label: class { clutter_text = {}; }},
    Pango: {WrapMode: {WORD_CHAR: 1}, EllipsizeMode: {NONE: 0}}, Clutter: {},
};
vm.createContext(context);
const source = fs.readFileSync('src/stillwatch/resources/extension/extension.js', 'utf8')
    .replace(/^import .*;\n/gm, '').replace('export default class AttentionGate', 'globalThis.AttentionGate = class AttentionGate');
vm.runInContext(source, context);
const gate = new context.AttentionGate();
gate.enable();
Main.messageTray._showNotification();
assert.equal(banners, 1, 'GNOME keeps working before the recorder is ready');
startFiltering();
Main.messageTray._notificationQueue = [{urgency: 'critical'}];
Main.messageTray._showNotification();
assert.equal(banners, 1, 'Even critical native banners go through Stillwatch while filtering');
assert.equal(Main.messageTray._notificationQueue.length, 0);
function notification() {
    const src = {title: 'Slack', notifications: []};
    const item = new Notification(src, 'Example ping', 'Please review');
    src.notifications.push(item);
    sources.push(src);
    return item;
}
notification().destroy(2);
assert.equal(emitted.length, 1, 'Explicit native dismissal is observed before source removal');
assert.equal(emitted[0].name, 'NativeDismissed');
assert.equal(emitted[0].payload.title, 'Example ping');
notification().destroy(1);
assert.equal(emitted.length, 1, 'Native banner expiry does not acknowledge history');
const closing = notification();
closing.source._inDestruction = true;
closing.destroy(2);
assert.equal(emitted.length, 1, 'App/source shutdown does not acknowledge history');
const first = notification();
const second = notification();
const other = notification();
other.body = 'Different message';
gate._clearNative({app: 'com.slack.Slack', title: 'Example ping', body: 'Please review'});
assert.equal(first.reason, 2);
assert.equal(second.reason, 2);
assert.equal(other.reason, undefined, 'Different message must remain');
assert.equal(emitted.length, 1, 'Replicated handling must not create an echo dismissal');
const browser = notification();
browser.source.title = 'chromium_chromium.desktop';
gate._clearNative({app: 'Chromium', title: 'Example ping', body: 'Please review'});
assert.equal(browser.reason, 2, 'Browser desktop-entry aliases resolve during handling');
const send = (signal, data) => receive(null, null, null, null, signal, {deep_unpack: () => [data]});
const ask = JSON.stringify({id: 7, app: 'wezterm', title: 'Question: Choose a target', body: '', severity: 'attention'});
send('Show', ask);
assert.equal(focuses, 0, 'Failed modal grab does not take focus');
retry();
assert.equal(focuses, 1);
gate._dialog.dismiss();
assert.equal(emitted.at(-1).name, 'Dismissed');
send('Show', ask);
assert.equal(gate._queue.size, 0, 'Dismissals suppress an in-flight echo');
send('Withdraw', 7);
send('Show', ask);
assert.equal(gate._queue.size, 1, 'A reused ID can alert after withdrawal');
send('Withdraw', 7);
const agent = {tag: 'Codex · Manual step', detail: 'Open “Set up a device” for details.',
    location: 'alex@studio · pane 7.0', shortcut: 'Search in Go Mode.', canOpen: true};
const card = {id: 8, app: 'Codex', title: 'Connect the test device', body: '', severity: 'attention', agent};
send('Show', JSON.stringify(card));
assert.deepEqual(gate._dialog.buttons.map(b => b.label), ['Dismiss', 'Open conversation']);
assert.equal(gate._dialog.buttons[1].default, true);
Main.sessionMode.isLocked = true;
gate._dialog.buttons[1].action();
assert.equal(emitted.length, 2, 'Locking prevents navigation');
Main.sessionMode.isLocked = false;
gate._dialog.buttons[1].action();
assert.deepEqual(emitted.at(-1), {name: 'OpenRequested', payload: 8});
assert.equal(gate._queue.size, 1, 'Requesting focus does not dismiss a card');
send('OpenFailed', 8);
assert.ok(gate._failed.has(8));
assert.equal(gate._queue.size, 1, 'Failed navigation keeps the card');
gate._dialog.buttons[1].action();
retry();
assert.equal(gate._opening, null, 'A lost reply restores the alert');
assert.equal(gate._queue.size, 1);
gate._dialog.buttons[1].action();
send('Withdraw', 8);
assert.equal(gate._opening, null);
assert.equal(gate._queue.size, 0);
assert.equal(gate._failed.size, 0);
send('Show', JSON.stringify({...card, agent: {...agent, canOpen: false}}));
assert.deepEqual(gate._dialog.buttons.map(b => b.label), ['Dismiss']);
send('Show', JSON.stringify({...card, id: 9, severity: 'severe'}));
assert.deepEqual(gate._dialog.buttons.map(b => b.label), ['Dismiss'], 'Severe cards have no navigation');
assert.equal(gate._queue.size, 2);
gate._dialog.dismiss();
assert.deepEqual(emitted.at(-1), {name: 'Dismissed', payload: 9}, 'The severe item wins');
const signalCount = emitted.length;
stopFiltering();
assert.equal(gate._queue.size, 0);
Main.messageTray._showNotification();
assert.equal(banners, 2, 'Native banners resume if the recorder goes down');
gate.disable();
notification().destroy(2);
assert.equal(emitted.length, signalCount, 'Disabling restores the original native behavior');
console.log('Banner filtering, native dismissal, agent navigation and modal recovery checks passed.');
