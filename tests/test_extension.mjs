import assert from 'node:assert/strict';
import {spawnSync} from 'node:child_process';
import fs from 'node:fs';
import vm from 'node:vm';

const folder = 'src/stillwatch/resources/extension/';
for (const name of ['extension.js', 'gate.js']) {
    const {status, stderr} = spawnSync(process.execPath, ['--input-type=module', '--check'],
        {input: fs.readFileSync(folder + name)});
    assert.equal(status, 0, `${name}: ${stderr}`);
}

const emitted = [];
const sources = [];
let startFiltering, stopFiltering, receive, retry;
let opens = 0, focuses = 0, banners = 0, clock = 1e9, launchFails = false;
const timers = new Map();
const names = [];
const launched = [];
let inhibits = 0;
// Just enough of an actor tree to read a card's text and press its buttons.
class Actor {
    constructor(params = {}) { this.children = []; this.layout_manager = {}; Object.assign(this, params); if (params.child) this.add_child(params.child); }
    add_child(child) { this.children.push(child); child.parent = this; }
    remove_child(child) { this.children = this.children.filter(item => item !== child); child.parent = null; }
    destroy_all_children() { this.children = []; }
    destroy() { this.parent?.remove_child(this); }
    get_parent() { return this.parent; }
    get_child() { return this.children[0]; }
    get_n_children() { return this.children.length; }
    set(params) { Object.assign(this, params); }
    add_style_class_name() {} remove_style_class_name() {}
    connect(signal, callback) { (this.handlers ??= {})[signal] = callback; return 1; }
    grab_key_focus() { focuses++; Actor.focus = this; }
    has_key_focus() { return Actor.focus === this; }
    show() { this.visible = true; } hide() { this.visible = false; }
    get_preferred_width() { return [320, 320]; } set_position(x, y) { this.position = [x, y]; }
}
class Label extends Actor { clutter_text = {}; }
const words = actor => [actor.text ?? actor.label, ...actor.children.flatMap(words)].filter(Boolean);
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
const Main = {messageTray: new Tray(), modalCount: 0, sessionMode: {isLocked: false, connect(_signal, changed) { this.changed = changed; return 1; }, disconnect() {}},
    layoutManager: {primaryIndex: 0, addChrome() {}, getWorkAreaForMonitor: () => ({x: 0, y: 0, width: 1280, height: 800})}};
Main.messageTray.getSources = () => sources;
const context = {
    console, Main, InjectionManager, Extension: class {},
    MessageTray: {MessageTray: Tray, Notification, NotificationDestroyedReason: {DISMISSED: 2, EXPIRED: 1}},
    ModalDialog: {ModalDialog: class extends Actor {
        dialogLayout = new Actor();
        contentLayout = new Actor();
        buttonLayout = new Actor();
        constructor() { super(); this.dialogLayout.add_child(this.contentLayout); }
        close() { this.isOpen = false; } clearButtons() { this.buttons = []; this.buttonLayout.destroy_all_children(); } setInitialKeyFocus() {}
        addButton(options) {
            this.buttons.push(options);
            const button = new Actor({label: options.label});
            this.buttonLayout.add_child(button);
            return button;
        }
        press(label) { this.buttons.find(item => item.label === label).action(); }
        open() { this.isOpen = ++opens > 1; return this.isOpen; }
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
        bus_own_name(_bus, name) { names.push(name); return name; },
        bus_unown_name(name) { names.splice(names.indexOf(name), 1); },
        AppInfo: {launch_default_for_uri_async(link, _context, _cancel, done) { launched.push(link); done(null, null); },
            launch_default_for_uri_finish() { if (launchFails) throw new Error('No browser'); }}},
    GLib: {Variant: class { constructor(signature, values) { this.values = values; }},
        PRIORITY_DEFAULT: 0, SOURCE_REMOVE: false, SOURCE_CONTINUE: true,
        get_monotonic_time: () => clock, get_real_time: () => 1_000_000 * 1_000_000,
        timeout_add_seconds(_priority, seconds, callback) {
            const id = timers.size + 1;
            timers.set(id, {seconds, callback});
            retry = callback;
            return id;
        },
        source_remove(id) { assert.ok(timers.has(id)); timers.get(id).callback = null; }},
    St: {BoxLayout: Actor, Icon: Actor, Label, Button: Actor, ScrollView: Actor,
        PolicyType: {}, ThemeContext: {get_for_stage: () => ({scale_factor: 1})}},
    Pango: {WrapMode: {WORD_CHAR: 1}, EllipsizeMode: {NONE: 0}, Alignment: {}},
    Clutter: {Orientation: {}, ActorAlign: {}, RequestMode: {}, KEY_Escape: 'Esc', keysym_to_unicode: key => key.length === 1 ? key.charCodeAt(0) : 0, EventType: {KEY_PRESS: 1, BUTTON_PRESS: 2, TOUCH_BEGIN: 3},
        EVENT_STOP: true, EVENT_PROPAGATE: false},
    global: {compositor: {disable_unredirect() { inhibits++; }, enable_unredirect() { inhibits--; }},
        display: {connect: () => 1, disconnect() {}}, create_app_launch_context: () => ({}),
        stage: {connect(_signal, painted) { this.painted = painted; return 1; }, disconnect() {}}},
};
vm.createContext(context);
const source = fs.readFileSync(folder + 'gate.js', 'utf8')
    .replace(/^import .*;\n/gm, '').replace('export class Gate', 'globalThis.Gate = class Gate');
vm.runInContext(source, context);
const memory = new Map();
const gate = new context.Gate(memory);
gate.enable();
assert.deepEqual(names.map(name => name.split('.').at(-1)), ['Cards', 'Gate'], 'Cards is there before Gate appears');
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
gate._dialog.press('Dismiss');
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
const labels = () => gate._dialog.buttons.map(b => b.label);
const primary = () => gate._dialog.buttons.filter(b => b.default).map(b => b.label);
const shown = () => words(gate._dialog.contentLayout).concat(words(gate._dialog.buttonLayout));
const corner = () => {
    // Without this, a full-screen window that redraws covers the card.
    assert.equal(inhibits, gate._reminder.visible ? 1 : 0, 'Unredirection is off exactly while the corner card is up');
    return gate._reminder.visible ? words(gate._reminder) : [];
};
assert.deepEqual(labels(), ['', 'Open conversation', 'Later', 'Dismiss'], 'A card from an older recorder still works');
assert.deepEqual(primary(), ['Open conversation']);
assert.ok(shown().includes('Codex needs you  ·  Manual step'));
assert.ok(shown().includes('Open “Set up a device” for details.'));
Main.sessionMode.isLocked = true;
gate._dialog.press('Open conversation');
assert.equal(emitted.length, 2, 'Locking prevents navigation');
Main.sessionMode.isLocked = false;
gate._dialog.press('Open conversation');
assert.deepEqual(emitted.at(-1), {name: 'OpenRequested', payload: 8});
assert.equal(gate._queue.size, 1, 'Requesting focus does not dismiss a card');
send('OpenFailed', 8);
assert.ok(gate._failed.has(8));
assert.equal(gate._queue.size, 1, 'Failed navigation keeps the card');
gate._dialog.press('Open conversation');
retry();
assert.equal(gate._opening, null, 'A lost reply restores the alert');
assert.equal(gate._queue.size, 1);
gate._dialog.press('Open conversation');
send('Withdraw', 8);
assert.equal(gate._opening, null);
assert.equal(gate._queue.size, 0);
assert.equal(gate._failed.size, 0);
send('Show', JSON.stringify({...card, agent: {...agent, canOpen: false}}));
assert.deepEqual(labels(), ['', 'Dismiss', 'Later']);
assert.deepEqual(primary(), ['Dismiss']);
send('Show', JSON.stringify({...card, id: 9, severity: 'severe'}));
assert.deepEqual(labels(), ['Dismiss'], 'Severe cards have no navigation or delay');
assert.equal(gate._queue.size, 2);
gate._dialog.press('Dismiss');
assert.deepEqual(emitted.at(-1), {name: 'Dismissed', payload: 9}, 'The severe item wins');
gate._dialog.press('Dismiss');

// Steps, a link and an answer.
const full = {id: 20, app: 'Claude Code', title: 'Turn on the example switch', body: '', severity: 'attention', agent: {
    tag: 'Claude Code  ·  Manual step', location: 'studio  ·  pane 1.2', detail: 'Do it.', shortcut: '', canOpen: true,
    who: 'Claude Code', why: 'Checks stay off until then.', steps: ['Open the page', 'Turn it on'],
    link: 'https://example.com/a', linkHost: 'evil.example', options: [], canReply: true,
    received: 1_000_000 - 130, task: 'Repair the example', kind: 'manual', missing: false}};
const show = (item, agent = {}) => send('Show', JSON.stringify({...item, agent: {...item.agent, ...agent}}));
const last = () => emitted.at(-1);
show(full);
assert.deepEqual(labels(), ['', 'Open example.com', 'Open conversation', 'Done', 'Later', 'Can’t do this', 'Dismiss']);
assert.deepEqual(primary(), ['Open example.com'], 'The button names the real host');
for (const line of ['2 min ago', 'Checks stay off until then.', '1.', 'Turn it on', 'Repair the example  ·  studio  ·  pane 1.2'])
    assert.ok(shown().includes(line), line);
assert.ok(shown().some(line => line.includes('Claude Code gets your answer.')));

// Someone typing when the card appears does not press its buttons.
const input = (key = 'a', type = 1) => gate._dialog.handlers['captured-event'](null, {type: () => type, get_key_symbol: () => key});
assert.equal(input(), true, 'Input is ignored before the first frame');
context.global.stage.painted();
clock += 400000;
assert.equal(input(), true);
clock += 400000;
assert.equal(input(), true, 'Continued typing extends the pause');
clock += 600000;
assert.equal(input('Enter'), false);
assert.equal(input('h'), true);
assert.equal(input(' '), true, 'A space inside typed text presses nothing');
clock += 600000;

const rebuilt = gate._dialog.buttons;
show(full);
assert.equal(gate._dialog.buttons, rebuilt, 'An unchanged card keeps its focus and scroll position');
gate._dialog.press('Open example.com');
assert.deepEqual(launched, ['https://example.com/a']);
assert.equal(gate._dialog.isOpen, false);
assert.ok(corner().includes('Turn it on') && corner().includes('Done') && corner().includes('Expand'));
assert.deepEqual(gate._reminder.position, [944, 56]);
show(full, {location: 'studio  ·  pane 3.1'});
assert.equal(gate._dialog.isOpen, false, 'An updated card stays in the corner');
Main.sessionMode.isLocked = true;
Main.sessionMode.changed();
assert.equal(gate._reminder.visible, false, 'Nothing shows on the lock screen');
Main.sessionMode.isLocked = false;
Main.sessionMode.changed();

const find = (actor, label) => actor.label === label ? actor : actor.children.map(child => find(child, label)).find(Boolean);
const click = label => find(gate._reminder, label).handlers.clicked();
const question = {...full, id: 21, title: 'Which one?', agent: {...full.agent, link: '', steps: [], kind: 'question', options: ['Red', 'Blue']}};
show(question);
assert.equal(gate._dialog.isOpen, false, 'The page just opened stays in front');
clock += 9_000_000;
retry();
assert.deepEqual(labels(), ['', 'Red', 'Blue', 'Open conversation', 'Done', 'Later', 'Can’t do this', 'Dismiss']);
gate._dialog.press('');
assert.ok(corner().includes('Which one?') && corner().includes('+1 more'));
click('+1 more');
click('Turn on the example switch');
click('Expand');
assert.equal(gate._dialog.isOpen, true);
gate._dialog.press('Open conversation');
send('Opened', 20);
assert.equal(gate._opening, null);
assert.equal(gate._dialog.isOpen, false, 'The opened conversation keeps the keyboard');
clock += 10_000_000;
click('Done');
assert.deepEqual(last(), {name: 'Action', payload: {id: 20, action: 'done'}});
const answered = emitted.length;
click('Done');
assert.equal(emitted.length, answered, 'A double click does not answer the next request');
clock += 600_000;
assert.ok(!gate._queue.has(20));
send('Withdraw', 20);
assert.equal(gate._acted.size, 0);
assert.ok(!memory.has(20), 'A reused ID can open again');

click('Expand');
gate._dialog.press('Blue');
assert.deepEqual(last(), {name: 'Action', payload: {id: 21, action: 'option', option: 1}});
show(question, {location: 'elsewhere'});
assert.ok(!gate._queue.has(21), 'An update that crossed with the answer is not shown');
show(question, {location: 'elsewhere'});
assert.ok(gate._queue.has(21), 'A repeated card means the answer failed');
assert.ok(shown().includes('That didn’t go through. Please try again.'));
gate._dialog.press('Can’t do this');
assert.deepEqual(last().payload, {id: 21, action: 'cannot'});
retry();
assert.ok(gate._queue.has(21), 'An answer nobody confirmed brings the card back');
gate._dialog.press('Later');
gate._dialog.press('Back');
gate._dialog.press('Later');
gate._dialog.press('In 1 hour');
assert.deepEqual(last().payload, {id: 21, action: 'snooze', minutes: 60});
send('Withdraw', 21);

// Unsafe or misplaced details never become buttons.
for (const link of ['http://example.com', 'https://user@example.com/', 'https://example.com/?a', 'https://example.com/#a',
    'https://127.0.0.1/', 'https://localhost/', 'https://example.com:8443/', 'https://example.com/a b', 'javascript:alert(1)', 7]) {
    show(full, {link});
    assert.ok(!labels().some(label => label.startsWith('Open e')), String(link));
}
show(full, {kind: 'approval', link: '', options: ['Yes', 'No']});
assert.deepEqual(labels(), ['', 'Open conversation', 'Later', 'Dismiss'], 'Approval happens only in the agent');
assert.ok(shown().some(line => line.includes('Closing this doesn’t notify Claude Code.')));
show(full, {canReply: false, link: '', steps: [], why: '', missing: true});
assert.ok(shown().includes('Claude Code didn’t include the steps. Open the conversation to see them.'));

// A request that says nothing more than "waiting" never takes the screen.
send('Withdraw', 20);
const bare = {...full, id: 22, title: 'Answer a question', agent: {...full.agent, tag: 'Claude Code  ·  Question',
    why: '', steps: [], link: '', canReply: false, canOpen: false, task: '', kind: 'question', missing: true, bare: true}};
show(bare);
assert.equal(gate._dialog.isOpen, false, 'No window, grab or focus');
for (const line of ['Claude Code  ·  Question', 'Answer a question', 'studio  ·  pane 1.2', 'Dismiss'])
    assert.ok(corner().includes(line), line);
assert.ok(!corner().includes('Expand') && !corner().includes('Open conversation'));
const long = 'Which example? '.repeat(24);
show({...bare, title: long}, {choices: ['Red', 'Blue']});
assert.equal(gate._dialog.isOpen, false);
assert.ok(corner().includes(long) && corner().includes('Choices: Red, Blue'));
show(bare, {canOpen: true});
clock += 600_000;
click('Open conversation');
assert.deepEqual(last(), {name: 'OpenRequested', payload: 22});
send('OpenFailed', 22);
assert.equal(gate._dialog.isOpen, false);
assert.ok(corner().includes('Couldn’t open the conversation. The alert is still here.'));
click('Dismiss');
assert.deepEqual(last(), {name: 'Dismissed', payload: 22});
send('Withdraw', 22);
launchFails = true;
show(full);
gate._dialog.press('Open example.com');
assert.equal(gate._dialog.isOpen, true);
assert.ok(shown().includes('Couldn’t open the link.'));

// Going off to do one request puts the others aside, not in the way.
launchFails = false;
clock += 10_000_000;
gate._dialog.press('');
show({...full, id: 30});
show({...full, id: 31});
gate._dialog.press('Open example.com');
assert.equal(gate._dialog.isOpen, false, 'No other card covers the page');
assert.equal(gate._shrunk.size, 3);
send('Show', JSON.stringify({...JSON.parse(ask), id: 32}));
assert.equal(gate._dialog.isOpen, false);
clock += 9_000_000;
retry();
assert.equal(gate._dialog.isOpen, true, 'Other alerts follow after a moment');
gate._dialog.press('Dismiss');
send('Withdraw', 31);

// The main button changing under the user's finger needs a new look.
clock += 1_000_000;
show({...full, id: 33}, {link: ''});
context.global.stage.painted();
clock += 1_000_000;
assert.equal(input('Enter'), false);
show({...full, id: 33}, {link: '', canOpen: false});
assert.deepEqual(primary(), ['Done']);
assert.equal(input(), true);
context.global.stage.painted();
for (let i = 0; i < 12; i++) {
    clock += 400_000;
    assert.equal(input(), true, 'Typing without a pause never answers');
}
assert.equal(input('Esc'), false);
assert.equal(input('a', 2), false, 'Clicks are not blocked for long');
show({...full, id: 33}, {link: ''});
gate._dialog.press('Open conversation');
send('Show', JSON.stringify({...card, id: 34, severity: 'severe'}));
gate._dialog.press('Dismiss');
assert.equal(gate._dialog.isOpen, false, 'A dismissed severe card closes while a conversation opens');
send('Opened', 33);
for (const id of [30, 33, 34])
    send('Withdraw', id);
clock += 10_000_000;
click('Expand');

// A reload or a locked screen keeps what the user moved to the corner.
gate._dialog.press('');
assert.ok(memory.has(20));
const signalCount = emitted.length;
stopFiltering();
assert.equal(gate._queue.size, 0);
Main.messageTray._showNotification();
assert.equal(banners, 2, 'Native banners resume if the recorder goes down');
gate.disable();
notification().destroy(2);
assert.equal(emitted.length, signalCount, 'Disabling restores the original native behavior');
const next = new context.Gate(memory);
next.enable();
startFiltering();
show(full);
assert.equal(next._isShrunk(next._queue.get(20)), true);
show(full, {received: 5});
assert.equal(next._isShrunk(next._queue.get(20)), false, 'A new request with the same ID opens');
assert.equal(inhibits, 0);
show(full);
next._shrink(20);
assert.equal(inhibits, 1);
next.disable();
assert.equal(inhibits, 0, 'Turning the extension off gives unredirection back');
assert.deepEqual(names, [], 'Both bus names are released');
console.log('Banner filtering, native dismissal, agent cards, answers, reminder and modal recovery checks passed.');
