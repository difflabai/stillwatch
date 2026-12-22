// Only loaded by the private test compositor started by run.sh. It plays the
// recorder on that compositor's bus and uses the cards like a person would.
import Clutter from 'gi://Clutter';
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import Shell from 'gi://Shell';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';
import {Extension} from 'resource:///org/gnome/shell/extensions/extension.js';

const UUID = 'stillwatch@difflabai';
const NAME = 'io.github.difflabai.Stillwatch';
const ROOT = GLib.getenv('TEST_ROOT');
const wait = ms => new Promise(resolve => GLib.timeout_add_once(GLib.PRIORITY_DEFAULT, ms, resolve));
const loader = () => Main.extensionManager.lookup(UUID)?.stateObj;
const gate = () => loader()?._gate;
const now = () => Math.floor(GLib.get_real_time() / 1000000);
const read = name => {
    try {
        return new TextDecoder().decode(GLib.file_get_contents(`${ROOT}/${name}`)[1]);
    } catch {
        return '';
    }
};

function check(test, description) {
    if (!test)
        throw new Error(description);
}
async function until(fn, label, ms = 15000) {
    const end = GLib.get_monotonic_time() + 1000 * ms;
    while (!fn()) {
        if (GLib.get_monotonic_time() > end)
            throw new Error(`Timeout waiting for ${label}`);
        await wait(50);
    }
}

const base = {tag: 'Claude Code  ·  Manual step', location: 'studio  ·  pane 2.1  ·  example-app', detail: 'Do the next step.',
    shortcut: '', canOpen: true, who: 'Claude Code', why: '', steps: [], link: '', linkHost: '', options: [],
    canReply: false, received: now() - 130, task: 'Repair the example', kind: 'manual', missing: false};
const card = (id, title, agent) => ({id, app: 'Claude Code', title, body: '', severity: 'attention', agent: {...base, ...agent}});
const full = card(1, 'Turn on the example automation', {
    why: 'Nightly checks stay off until this switch is on.',
    steps: ['Open the automations page', 'Find “Nightly checks” in the list', 'Turn the switch on'],
    link: 'https://example.com/automations', linkHost: 'example.com', canReply: true});
const options = card(2, 'Which environment should I use?', {tag: 'Codex  ·  Question', who: 'Codex', kind: 'question',
    why: 'Both are ready. The choice changes where the example data goes.', options: ['Staging', 'Production'], canReply: true});
const sparse = card(3, 'Check the example device', {missing: true, received: now() - 7300});
const bare = card(5, 'Which database should the example service use for its nightly reports?', {choices: ['Postgres', 'SQLite'],
    tag: 'Claude Code  ·  Question', kind: 'question', task: '', canOpen: false,
    location: 'studio  ·  example-app  ·  tmux %2', missing: true, bare: true});
const words = (count, seed) => (seed + ' and check that every example value still matches the plan before you continue with the next part of the work ')
    .repeat(3).slice(0, count - 1).trim() + '.';
const longest = card(4, words(120, 'Review the long example configuration'), {
    why: words(240, 'The example release is blocked'), task: words(64, 'Prepare the long example'),
    steps: [1, 2, 3, 4, 5].map(n => words(140, `Example part ${n}: open the settings page`)),
    link: 'https://automations.long-example-host.example.com/settings/a', linkHost: 'automations.long-example-host.example.com',
    options: ['Keep the current example settings as is', 'Use the new example settings for a week', 'Use the new example settings for good', 'Stop here and write the plan down first'],
    canReply: true, tag: 'Claude Code  ·  Decision', kind: 'decision',
    location: 'long-example-workstation-name  ·  pane 12.3  ·  a-rather-long-example-project-name'});

export default class CardCheck extends Extension {
    enable() {
        if (GLib.getenv('STILLWATCH_SHELL_TEST') !== 'private' || this._started)
            return;
        this._started = true;
        this.test().then(() => this.finish('PASS')).catch(async e => {
            await this.shot('failure').catch(() => {});
            this.finish(`${e.message}\n${e.stack}`);
        });
    }

    disable() {}

    finish(message) {
        GLib.file_set_contents(`${ROOT}/result`, `${message}\n`);
    }

    log(message) {
        console.log('STILLWATCH-TEST', message);
    }

    async shot(name) {
        await wait(250);
        const stream = Gio.File.new_for_path(`${ROOT}/shots/${name}.png`).replace(null, false, Gio.FileCreateFlags.NONE, null);
        await new Shell.Screenshot().screenshot(false, stream);
        stream.close(null);
    }

    // A separate connection, so signals cross the real bus with their own sender.
    async connect() {
        this.bus = Gio.DBusConnection.new_for_address_sync(GLib.getenv('DBUS_SESSION_BUS_ADDRESS'),
            Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION, null, null);
        this.seen = [];
        this.bus.signal_subscribe(`${NAME}.Gate`, `${NAME}.Gate`, null, null, null, Gio.DBusSignalFlags.NONE,
            (_c, _s, _p, _i, signal, args) => {
                const [value] = args.deep_unpack();
                this.seen.push([signal, typeof value === 'string' ? JSON.parse(value) : value]);
            });
        for (const name of ['Controller', 'Filtering'])
            Gio.bus_own_name_on_connection(this.bus, `${NAME}.${name}`, Gio.BusNameOwnerFlags.NONE, null, null);
        await until(() => gate()?._filtering, 'the extension to notice the recorder');
    }

    owned(name) {
        return this.bus.call_sync('org.freedesktop.DBus', '/', 'org.freedesktop.DBus', 'NameHasOwner',
            new GLib.Variant('(s)', [`${NAME}.${name}`]), null, Gio.DBusCallFlags.NONE, -1, null).deep_unpack()[0];
    }

    send(signal, value) {
        const show = typeof value !== 'number';
        this.bus.emit_signal(null, '/io/github/difflabai/Stillwatch/Attention', `${NAME}.Attention`, signal,
            new GLib.Variant(show ? '(s)' : '(t)', [show ? JSON.stringify(value) : value]));
    }

    async show(item) {
        this.send('Show', item);
        await until(() => gate()._shown?.id === item.id, `card ${item.id}`);
        // Longer than the pause that protects someone who is typing.
        await wait(600);
    }

    async withdraw(...ids) {
        for (const id of ids)
            this.send('Withdraw', id);
        await until(() => ids.every(id => !gate()._queue.has(id)), 'withdrawal');
    }

    async expect(signal, value) {
        await until(() => this.seen.some(item => JSON.stringify(item) === JSON.stringify([signal, value])),
            `${signal} ${JSON.stringify(value)}, saw ${JSON.stringify(this.seen)}`);
        this.seen = [];
    }

    async press(...codes) {
        for (const code of codes) {
            for (const state of [Clutter.KeyState.PRESSED, Clutter.KeyState.RELEASED]) {
                this.keyboard.notify_keyval(GLib.get_monotonic_time(), code, state);
                await wait(25);
            }
        }
        await wait(80);
    }

    async click(actor) {
        const [x, y] = actor.get_transformed_position();
        const [width, height] = actor.get_transformed_size();
        // The first move can stop at the hot corner's barrier, so repeat it.
        for (let i = 0; i < 2; i++) {
            this.pointer.notify_absolute_motion(GLib.get_monotonic_time(), x + width / 2, y + height / 2);
            await wait(60);
        }
        for (const state of [Clutter.ButtonState.PRESSED, Clutter.ButtonState.RELEASED]) {
            this.pointer.notify_button(GLib.get_monotonic_time(), Clutter.BUTTON_PRIMARY, state);
            await wait(40);
        }
        await wait(100);
    }

    button(name) {
        const found = gate()._buttons.find(item => item.name === name)?.button;
        check(found, `No “${name}” button`);
        return found;
    }

    corner(name) {
        const walk = actor => actor.label === name && actor.get_child ? actor
            : actor.get_children().map(walk).find(match => match);
        const found = walk(gate()._reminder);
        check(found, `No “${name}” in the corner`);
        return found;
    }

    /** Every button and label of the card is on screen and not cut short. */
    fits() {
        const [, top] = gate()._dialog.contentLayout.get_parent().get_transformed_position();
        const height = gate()._dialog.contentLayout.get_parent().height;
        check(top >= 0 && top + height <= global.stage.height, `Card is ${height} tall at ${top}`);
        const walk = actor => {
            if (actor.clutter_text)
                check(!actor.clutter_text.get_layout().is_ellipsized(), `Cut short: ${actor.text}`);
            actor.get_children().forEach(walk);
        };
        walk(gate()._dialog);
        for (const {name, button} of gate()._buttons) {
            const [, y] = button.get_transformed_position();
            check(y >= top && y + button.height <= top + height + 1, `Outside the card: ${name}`);
        }
    }

    free() {
        check(!gate()._dialog._hasModal && Main.modalCount === 0, 'Something still holds the keyboard');
    }

    async typing() {
        const before = read('typed');
        check(before, 'Nothing typed yet');
        await this.press(Clutter.KEY_a);
        await until(() => read('typed') === `${before}a`, 'typing to reach the window');
    }

    async test() {
        await until(() => gate() && !Main.layoutManager._startingUp, 'the shell and extension', 20000);
        await this.connect();
        Main.overview.hide();
        // Windows only listen for keys once the seat has a keyboard.
        const seat = global.stage.get_context().get_backend().get_default_seat();
        this.keyboard = seat.create_virtual_device(Clutter.InputDeviceType.KEYBOARD_DEVICE);
        this.pointer = seat.create_virtual_device(Clutter.InputDeviceType.POINTER_DEVICE);
        await until(() => global.display.focus_window?.is_fullscreen(), 'the test window', 45000);
        await wait(500);
        check(this.owned('Cards') && this.owned('Gate'), 'Bus names');
        for (let i = 0; i < 20 && !read('typed'); i++) {
            await this.press(Clutter.KEY_a);
            await wait(400);
        }
        await this.typing();

        // Software rendering is slow the first time it draws a card.
        await this.show(full);
        await wait(1500);
        await this.withdraw(1);

        // A burst of typing when the card appears must not press anything.
        this.send('Show', full);
        await until(() => gate()._shown?.id === 1, 'full card');
        for (const code of [Clutter.KEY_a, Clutter.KEY_Return]) {
            this.keyboard.notify_keyval(GLib.get_monotonic_time(), code, Clutter.KeyState.PRESSED);
            this.keyboard.notify_keyval(GLib.get_monotonic_time(), code, Clutter.KeyState.RELEASED);
        }
        await wait(150);
        check(gate()._dialog._hasModal && !this.seen.length && !read('opened'), 'Typing pressed a button');
        await wait(600);
        this.fits();
        check(this.button('Open example.com').has_key_focus(), 'The link is the primary button');
        await this.shot('01-full');

        await this.click(this.button('Later'));
        await this.shot('02-later');
        await this.press(Clutter.KEY_Escape);
        check(this.button('Later').has_key_focus(), 'Esc leaves the Later menu only');

        await this.press(Clutter.KEY_Escape);
        check(gate()._reminder.visible, 'Esc keeps a reminder');
        this.free();
        await this.typing();
        await this.click(this.corner('Expand'));
        await until(() => gate()._shown?.id === 1, 'expanded card');
        await wait(600);
        await this.press(Clutter.KEY_Return);
        await until(() => read('opened'), 'the link');
        check(read('opened') === 'https://example.com/automations\ntoken\n', `Opened ${read('opened')}`);
        this.free();
        // The browser's window takes over the keyboard; the reminder never does.
        await until(() => global.display.focus_window?.title === 'Example site', 'the browser window', 45000);
        await this.shot('03-reminder');
        const area = Main.layoutManager.getWorkAreaForMonitor(Main.layoutManager.primaryIndex);
        const [x, y] = gate()._reminder.get_transformed_position();
        check(x + gate()._reminder.width === area.x + area.width - 16 && y === area.y + 56, `Reminder at ${x},${y}`);

        // Updating a shrunk card must not bring the dialog back.
        this.send('Show', {...full, agent: {...full.agent, location: 'studio  ·  pane 3.1'}});
        await wait(300);
        this.free();
        await this.typing();
        this.log('link, corner, typing and update ok');

        // A severe card interrupts, and the corner reminder is still there after.
        await this.show({id: 9, app: 'Service monitor', title: 'The example service is down', body: 'This is fictional.', severity: 'severe'});
        check(gate()._reminder.visible && !gate()._buttons.some(({name}) => name === 'Later'), 'Severe card');
        await this.shot('04-severe-over-reminder');
        await this.press(Clutter.KEY_Return);
        await this.expect('Dismissed', 9);
        this.free();

        await this.show(options);
        this.fits();
        await this.shot('05-options');
        await this.press(Clutter.KEY_Tab, Clutter.KEY_Return);
        await this.expect('Action', {id: 2, action: 'option', option: 1});
        // The recorder repeats an unchanged card when it could not act.
        this.send('Show', options);
        await until(() => gate()._shown?.id === 2, 'a failed answer to return');
        await this.shot('06-answer-failed');
        await wait(400);
        await this.click(this.button('Open conversation'));
        await this.expect('OpenRequested', 2);
        this.free();
        this.send('Opened', 2);
        await until(() => gate()._shrunk.has(2), 'the opened conversation to shrink its card');
        await wait(300);  // Let the new corner card be laid out first.
        await this.click(this.corner('+1 more'));
        await this.shot('07-two-requests');
        await this.click(this.corner(full.title));
        await wait(600);
        await this.click(this.corner('Done'));
        await this.expect('Action', {id: 1, action: 'done'});
        await this.withdraw(1);
        check(gate()._reminder.visible, 'The other request stays');

        await this.show(sparse);
        this.fits();
        await this.shot('08-sparse');
        await this.press(Clutter.KEY_Return);
        await this.expect('OpenRequested', 3);
        this.send('OpenFailed', 3);
        await until(() => gate()._shown?.id === 3, 'the failed visit');
        await this.shot('09-open-failed');
        await wait(400);
        await this.click(this.button('Dismiss'));
        await this.expect('Dismissed', 3);
        await this.withdraw(3, 2);
        check(!gate()._reminder.visible, 'The corner is empty');

        this.send('Show', bare);
        await until(() => gate()._reminder.visible, 'the quiet corner card');
        check(!gate()._dialog._hasModal && !gate()._shown, 'A bare request never takes the screen');
        await this.shot('09-bare');
        await this.withdraw(5);

        await this.show(longest);
        this.fits();
        await this.shot('10-longest');
        const scroll = gate()._shown.scroll.vadjustment;
        check(scroll.upper > scroll.page_size, 'The longest card scrolls');
        await this.press(Clutter.KEY_Page_Down, Clutter.KEY_Page_Down, Clutter.KEY_Page_Down);
        check(scroll.value === scroll.upper - scroll.page_size, 'Page Down reaches the end');
        await this.shot('11-longest-scrolled');
        await this.click(this.button(''));
        await this.shot('12-longest-reminder');
        check(gate()._reminder.height <= global.stage.height - 32, 'The reminder fits');
        await this.withdraw(4);

        await this.show({id: 10, app: 'Example calendar', title: 'The example meeting starts now', body: 'This is fictional.', severity: 'attention'});
        await this.shot('13-other-app');
        await this.press(Clutter.KEY_Escape);
        await this.expect('Dismissed', 10);
        this.log('severe, options, visits, sparse, longest and other apps ok');

        await this.testReload();
    }

    async testReload() {
        await this.show(full);
        await this.press(Clutter.KEY_Escape);
        check(gate()._reminder.visible, 'Shrunk before the reload');
        const old = gate();
        const path = loader().dir.get_child('gate.js').get_path();
        const source = new TextDecoder().decode(GLib.file_get_contents(path)[1]);
        GLib.file_set_contents(path, source.replaceAll('Can’t do this', 'Can’t do that'));
        Main.extensionManager.disableExtension(UUID);
        await until(() => !loader()._gate && !this.owned('Cards') && !this.owned('Gate'), 'the old code to stop');
        Main.extensionManager.enableExtension(UUID);
        await until(() => gate()?._filtering, 'the new code');
        check(gate() !== old && gate().constructor !== old.constructor, 'New code is loaded');
        this.send('Show', full);
        await until(() => gate()._reminder.visible, 'the reminder to return');
        this.free();
        await this.click(this.corner('Expand'));
        await until(() => gate()._shown?.id === 1, 'the expanded card in new code');
        this.button('Can’t do that');
        await this.shot('14-reloaded');
        this.log('disable and enable loads changed code and keeps the corner');

        // Turned off while the import is still pending.
        loader().disable();
        const pending = loader().enable();
        loader().disable();
        await pending;
        await wait(200);
        check(!loader()._gate && !this.owned('Cards'), 'A cancelled load stays off');
        await loader().enable();
        await until(() => gate()?._filtering, 'enable after a cancelled load');

        // GNOME turns extensions off on the lock screen.
        this.send('Show', full);
        await until(() => gate()._shown?.id === 1, 'card before lock');
        await wait(600);
        await this.press(Clutter.KEY_Escape);
        Main.sessionMode.pushMode('unlock-dialog');
        await until(() => !gate()?._reminder?.visible, 'the lock screen to hide the reminder');
        await wait(300);
        Main.sessionMode.popMode('unlock-dialog');
        await until(() => gate()?._filtering, 'unlock');
        this.send('Show', full);
        await until(() => gate()._reminder.visible, 'the reminder after unlock');
        this.free();
        this.log('cancelled load and lock screen ok');
    }
}
