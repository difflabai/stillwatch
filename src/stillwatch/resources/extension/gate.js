import Gio from 'gi://Gio';
import St from 'gi://St';
import GLib from 'gi://GLib';
import Pango from 'gi://Pango';
import Clutter from 'gi://Clutter';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';
import * as MessageTray from 'resource:///org/gnome/shell/ui/messageTray.js';
import * as ModalDialog from 'resource:///org/gnome/shell/ui/modalDialog.js';
import {InjectionManager} from 'resource:///org/gnome/shell/extensions/extension.js';

const IFACE = `<node><interface name="io.github.difflabai.Stillwatch.Gate">
    <signal name="Dismissed"><arg type="t"/></signal>
    <signal name="OpenRequested"><arg type="t"/></signal>
    <signal name="NativeDismissed"><arg type="s"/></signal>
    <signal name="Action"><arg type="s"/></signal>
</interface></node>`;

const PROBLEMS = {
    open: 'Couldn’t open the conversation. The alert is still here.',
    link: 'Couldn’t open the link.',
    action: 'That didn’t go through. Please try again.',
};
const DELAYS = [['In 15 minutes', 15], ['In 1 hour', 60]];
const LINK = /^https:\/\/((?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+[a-z][a-z0-9-]*[a-z0-9])(?:\/[^\s?#\\\x00-\x1f\x7f]*)?$/i;
// A card can appear while the user is typing or clicking elsewhere. Input is
// ignored until it has been quiet this long, but never beyond the limit.
const QUIET_US = 500000;
const QUIET_LIMIT_US = 3000000;
const CALM_US = 8000000;

const text = (value, limit) => typeof value === 'string' ? value.slice(0, limit) : '';
const texts = (value, count, limit) => Array.isArray(value)
    ? value.filter(line => typeof line === 'string' && line).slice(0, count).map(line => line.slice(0, limit)) : [];

export class Gate {
    /** `shrunk` maps notification IDs to card identities, and outlives this object. */
    constructor(shrunk = new Map()) {
        this._shrunk = shrunk;
    }

    enable() {
        this._queue = new Map();
        this._dismissed = new Set();
        this._acted = new Map();
        this._opening = null;
        this._failed = new Map();
        this._front = null;
        this._later = null;
        this._shown = null;
        this._corner = null;
        this._onTop = false;
        this._listing = false;
        this._ages = {};
        this._retry = 0;
        this._painted = 0;
        this._calmUntil = 0;
        this._cornerShown = null;
        this._cornerReady = 0;
        this._dialog = new ModalDialog.ModalDialog({styleClass: 'attention-gate-modal', destroyOnClose: false, shouldFadeIn: false, shouldFadeOut: false});
        this._dialog.connect('captured-event', (_dialog, event) => this._settle(event));
        this._dialog.connect('key-press-event', (_dialog, event) => this._scroll(event));
        this._reminder = new St.BoxLayout({style_class: 'attention-gate-reminder',
            orientation: Clutter.Orientation.VERTICAL, reactive: true, visible: false,
            request_mode: Clutter.RequestMode.HEIGHT_FOR_WIDTH});
        // Stay above full-screen windows, but never take a grab or key focus.
        Main.layoutManager.addChrome(this._reminder, {trackFullscreen: false, affectsStruts: false});
        this._workarea = global.display.connect('workareas-changed', () => this._render(true));
        this._session = Main.sessionMode.connect('updated', () => this._render());
        this._clock = GLib.timeout_add_seconds(GLib.PRIORITY_DEFAULT, 20, () => {
            this._updateAges();
            return GLib.SOURCE_CONTINUE;
        });
        this._injections = new InjectionManager();
        const gate = this;
        // Keep the desktop out of Do Not Disturb so apps still submit events.
        // If the recorder stops, immediately return to GNOME's own behavior.
        this._filtering = false;
        this._watch = Gio.bus_watch_name(Gio.BusType.SESSION,
            'io.github.difflabai.Stillwatch.Filtering', Gio.BusNameWatcherFlags.NONE,
            () => {
                this._filtering = true;
                Main.messageTray._notificationQueue = [];
                if (Main.messageTray._banner)
                    Main.messageTray._hideNotification(false);
            },
            () => {
                this._filtering = false;
                this._queue.clear();
                this._dismissed.clear();
                this._forgetActions();
                this._finishOpen();
                this._failed.clear();
                this._render();
            });
        this._injections.overrideMethod(MessageTray.MessageTray.prototype, '_showNotification', original => function () {
            if (!gate._filtering)
                return original.call(this);
            this._notificationQueue = [];
            this.emit('queue-changed');
        });
        this._export = Gio.DBusExportedObject.wrapJSObject(IFACE, this);
        this._export.export(Gio.DBus.session, '/io/github/difflabai/Stillwatch/Gate');
        // Cards goes first: the recorder checks it as soon as Gate appears.
        this._names = ['Cards', 'Gate'].map(name => Gio.bus_own_name(Gio.BusType.SESSION,
            `io.github.difflabai.Stillwatch.${name}`, Gio.BusNameOwnerFlags.NONE, null, null, null));
        this._handlingNative = false;
        this._injections.overrideMethod(MessageTray.Notification.prototype, 'destroy', original => function (reason = MessageTray.NotificationDestroyedReason.DISMISSED) {
            // Observe an explicit dismissal before Source's destroy handler runs.
            // Expiry, replacement and source shutdown never acknowledge an event.
            if (gate._filtering && !gate._handlingNative && !this.source?._inDestruction &&
                reason === MessageTray.NotificationDestroyedReason.DISMISSED) {
                const apps = gate._sourceNames(this.source);
                if (apps.length)
                    gate._export.emit_signal('NativeDismissed', new GLib.Variant('(s)', [JSON.stringify({
                        apps, title: this.title ?? '', body: this.body ?? '',
                    })]));
            }
            return original.call(this, reason);
        });
        // Subscribe to the controller's authenticated bus owner, rather than
        // accepting arbitrary method calls that would bypass model classification.
        this._signal = Gio.DBus.session.signal_subscribe(
            'io.github.difflabai.Stillwatch.Controller', 'io.github.difflabai.Stillwatch.Attention', null,
            '/io/github/difflabai/Stillwatch/Attention', null, Gio.DBusSignalFlags.NONE,
            (_connection, _sender, _path, _iface, signal, parameters) => {
                try {
                    if (signal === 'Handled') {
                        const [payload] = parameters.deep_unpack();
                        this._clearNative(JSON.parse(payload));
                        return;
                    }
                    if (signal === 'OpenFailed') {
                        const [ident] = parameters.deep_unpack();
                        if (this._opening?.id === ident) {
                            this._finishOpen();
                            this._failed.set(ident, 'open');
                            this._render();
                        }
                        return;
                    }
                    if (signal === 'Opened') {
                        const [ident] = parameters.deep_unpack();
                        if (this._opening?.id === ident)
                            this._finishOpen();
                        this._failed.delete(ident);
                        this._stepAside(ident);
                        return;
                    }
                    if (signal === 'Withdraw') {
                        const [ident] = parameters.deep_unpack();
                        if (this._opening?.id === ident)
                            this._finishOpen();
                        this._failed.delete(ident);
                        // Withdrawal ends the dismiss/echo race. SQLite may
                        // reuse a row ID after history has been cleared.
                        this._dismissed.delete(ident);
                        this._forgetAction(ident);
                        this._shrunk.delete(ident);
                        this._queue.delete(ident);
                        this._render();
                        return;
                    }
                    if (signal !== 'Show')
                        return;
                    const [payload] = parameters.deep_unpack();
                    const item = JSON.parse(payload);
                    if (!Number.isSafeInteger(item.id) || item.id < 1 || this._dismissed.has(item.id))
                        return;
                    if (!['app', 'title', 'body'].every(key => typeof item[key] === 'string'))
                        return;
                    if (!['severe', 'attention'].includes(item.severity))
                        return;
                    if (item.agent && (item.severity !== 'attention' ||
                        !['tag', 'location', 'detail', 'shortcut'].every(k => typeof item.agent[k] === 'string') ||
                        typeof item.agent.canOpen !== 'boolean'))
                        delete item.agent;
                    const acted = this._acted.get(item.id);
                    if (acted) {
                        // The recorder repeats an unchanged card only when the
                        // action failed. Anything else may have crossed with it.
                        if (JSON.stringify(acted.item) !== JSON.stringify(item)) {
                            acted.item = item;
                            return;
                        }
                        this._forgetAction(item.id);
                        this._failed.set(item.id, 'action');
                    }
                    this._queue.set(item.id, item);
                    this._render();
                } catch (error) {
                    console.error('Attention card payload rejected');
                }
            });
    }

    _normal(text) {
        return String(text ?? '').normalize('NFKC').toLowerCase()
            .replace(/<\/?(?:b|i|u|a|img|span)(?:\s[^>]*)?\/?\s*>/g, '')
            .replace(/&amp;/g, '&').replace(/&lt;/g, '<').replace(/&gt;/g, '>')
            .replace(/&quot;/g, '"').replace(/&#39;/g, "'")
            .replace(/\s+/g, ' ').trim();
    }

    _app(text) {
        const name = this._normal(text).replace(/\.desktop$/, '');
        return ({'com.slack.slack': 'slack', 'org.gnome.nautilus': 'files',
            'brave browser': 'brave', 'com.brave.browser': 'brave', 'brave-browser': 'brave',
            'brave_brave': 'brave', 'google-chrome': 'google chrome', 'com.google.chrome': 'google chrome',
            'chromium-browser': 'chromium', 'chromium_chromium': 'chromium',
            'org.chromium.chromium': 'chromium'})[name] ?? name;
    }

    _sourceNames(source) {
        return [...new Set([source?.title, source?.app?.get_id(), source?._appId,
            source?.app?.get_name(), source?._appName].filter(name => typeof name === 'string' && name))];
    }

    _clearNative(item) {
        if (!['app', 'title', 'body'].every(key => typeof item[key] === 'string'))
            return;
        this._handlingNative = true;
        try {
            for (const source of Main.messageTray.getSources()) {
                if (!this._sourceNames(source).some(name => this._app(name) === this._app(item.app)))
                    continue;
                for (const notification of [...source.notifications]) {
                    if (this._normal(notification.title) === this._normal(item.title) &&
                        this._normal(notification.body) === this._normal(item.body))
                        notification.destroy(MessageTray.NotificationDestroyedReason.DISMISSED);
                }
            }
        } finally {
            this._handlingNative = false;
        }
    }

    _label(text, style) {
        const label = new St.Label({text, style_class: style, x_expand: true});
        label.clutter_text.line_wrap = true;
        label.clutter_text.line_wrap_mode = Pango.WrapMode.WORD_CHAR;
        label.clutter_text.ellipsize = Pango.EllipsizeMode.NONE;
        return label;
    }

    _retryOpen() {
        if (!this._retry) {
            this._retry = GLib.timeout_add_seconds(GLib.PRIORITY_DEFAULT, 1, () => {
                this._retry = 0;
                this._render();
                return GLib.SOURCE_REMOVE;
            });
        }
    }

    _finishOpen() {
        if (this._opening)
            GLib.source_remove(this._opening.timer);
        this._opening = null;
    }

    _openConversation(id) {
        if (this._opening || Main.sessionMode.isLocked || !this._queue.get(id)?.agent?.canOpen)
            return;
        // Release the keyboard grab before Go Mode focuses the terminal.
        // A click is not a dismissal. Wait for verified focus or restore the card.
        this._closeDialog();
        const timer = GLib.timeout_add_seconds(GLib.PRIORITY_DEFAULT, 6, () => {
            this._opening = null;
            this._failed.set(id, 'open');
            this._render();
            return GLib.SOURCE_REMOVE;
        });
        this._opening = {id, timer};
        this._export.emit_signal('OpenRequested', new GLib.Variant('(t)', [id]));
    }

    _emitAction(id, action, extra = {}) {
        const item = this._queue.get(id);
        if (!item || Main.sessionMode.isLocked)
            return;
        // Hide the card at once, but keep it until the recorder confirms by
        // withdrawing it. An answer that got lost must not lose the request.
        this._queue.delete(id);
        this._failed.delete(id);
        const timer = GLib.timeout_add_seconds(GLib.PRIORITY_DEFAULT, 5, () => {
            const {item: latest} = this._acted.get(id);
            this._acted.delete(id);
            this._failed.set(id, 'action');
            this._queue.set(id, latest);
            this._render();
            return GLib.SOURCE_REMOVE;
        });
        this._acted.set(id, {item, timer});
        this._export.emit_signal('Action', new GLib.Variant('(s)', [JSON.stringify({id, action, ...extra})]));
        this._render();
    }

    _forgetAction(id) {
        const acted = this._acted.get(id);
        if (acted)
            GLib.source_remove(acted.timer);
        this._acted.delete(id);
    }

    _forgetActions() {
        for (const id of [...this._acted.keys()])
            this._forgetAction(id);
    }

    _dismiss(id) {
        this._dismissed.add(id);
        this._failed.delete(id);
        this._shrunk.delete(id);
        this._queue.delete(id);
        this._export.emit_signal('Dismissed', new GLib.Variant('(t)', [id]));
        this._render();
    }

    _identity(item) {
        // SQLite may reuse a row ID while the screen is locked.
        return String(item.agent?.received ?? item.title);
    }

    _isShrunk(item) {
        // With nothing to read or answer, a request never takes the screen.
        return Boolean(item.agent) && (item.agent.bare === true || this._shrunk.get(item.id) === this._identity(item));
    }

    _shrink(id) {
        const item = this._queue.get(id);
        if (!item?.agent)
            return;
        this._shrunk.delete(id);
        this._shrunk.set(id, this._identity(item));
        if (this._shrunk.size > 100)
            this._shrunk.delete(this._shrunk.keys().next().value);
        this._corner = id;
        this._listing = false;
        this._render();
    }

    /** The user is off to do this one, so nothing else may cover their screen. */
    _stepAside(id) {
        this._calmUntil = GLib.get_monotonic_time() + CALM_US;
        for (const item of this._queue.values()) {
            if (item.agent && item.id !== id)
                this._shrunk.set(item.id, this._identity(item));
        }
        this._shrink(id);
        this._render();
    }

    _expand(id) {
        this._calmUntil = 0;
        this._shrunk.delete(id);
        this._front = id;
        this._listing = false;
        this._render();
    }

    _openLink(id, link) {
        if (Main.sessionMode.isLocked || !LINK.test(link))
            return;
        // Release the keyboard grab first so the browser can take focus.
        this._failed.delete(id);
        this._stepAside(id);
        const failed = () => {
            if (!this._queue?.has(id))
                return;
            this._failed.set(id, 'link');
            this._calmUntil = 0;
            this._expand(id);
        };
        try {
            Gio.AppInfo.launch_default_for_uri_async(link, global.create_app_launch_context(0, -1), null, (_source, result) => {
                try {
                    Gio.AppInfo.launch_default_for_uri_finish(result);
                } catch {
                    failed();
                }
            });
        } catch {
            failed();
        }
    }

    /** Everything a card shows, with safe defaults for an older recorder. */
    _view(item) {
        const agent = item.agent;
        const [app, reason = ''] = agent.tag.split('·').map(part => part.trim());
        const canReply = agent.canReply === true && !['approval', 'test'].includes(agent.kind);
        const link = LINK.exec(text(agent.link, 300));
        const title = item.title.slice(0, agent.bare === true ? 400 : 180);
        const task = text(agent.task, 100);
        const options = texts(agent.options, 4, 60);
        return {
            id: item.id, title, canReply, options,
            who: text(agent.who, 60) || app.slice(0, 60),
            reason: reason.slice(0, 60),
            why: text(agent.why, 300),
            steps: texts(agent.steps, 5, 200),
            link: link?.[0] ?? '',
            host: link?.[1].toLowerCase() ?? '',
            missing: agent.missing === true,
            bare: agent.bare === true,
            choices: texts(agent.choices, 4, 60),
            detail: agent.detail.slice(0, 650),
            place: [title.includes(task) ? '' : task, agent.location.slice(0, 220)]
                .filter(part => part).join('  ·  ').replace(/\s*·\s*/g, '  ·  '),
            shortcut: agent.shortcut.slice(0, 240),
            canOpen: agent.canOpen,
            received: Number.isFinite(agent.received) ? agent.received : null,
        };
    }

    _age(received) {
        if (received === null)
            return '';
        const minutes = Math.floor((GLib.get_real_time() / 1000000 - received) / 60);
        const count = (n, unit) => `${n} ${unit}${n === 1 ? '' : 's'} ago`;
        if (minutes < 1)
            return 'Just now';
        if (minutes < 60)
            return `${minutes} min ago`;
        return minutes < 1440 ? count(Math.floor(minutes / 60), 'hour') : count(Math.floor(minutes / 1440), 'day');
    }

    /** The first line: an optional icon, then the text, level with the rest. */
    _header(text, icon, size) {
        const header = this._box('attention-gate-header');
        if (icon)
            header.add_child(new St.Icon({icon_name: icon, icon_size: size, y_align: Clutter.ActorAlign.CENTER}));
        const label = this._label(text, 'attention-gate-tag');
        label.y_align = Clutter.ActorAlign.CENTER;
        header.add_child(label);
        return header;
    }

    _ageLabel(where, received) {
        const label = new St.Label({text: this._age(received), style_class: 'attention-gate-age',
            y_align: Clutter.ActorAlign.CENTER});
        this._ages[where] = {label, received};
        return label;
    }

    _updateAges() {
        for (const {label, received} of Object.values(this._ages))
            label.text = this._age(received);
    }

    _startQuiet() {
        // Nobody can react to a card before it is on screen, so the quiet
        // period starts with the first frame that shows it.
        this._quietFrom = GLib.get_monotonic_time();
        this._quietUntil = Infinity;
        this._painted ||= global.stage.connect('after-paint', () => {
            this._endPaintWatch();
            this._quietUntil = GLib.get_monotonic_time() + QUIET_US;
        });
    }

    _endPaintWatch() {
        if (this._painted)
            global.stage.disconnect(this._painted);
        this._painted = 0;
    }

    _settle(event) {
        if (![Clutter.EventType.KEY_PRESS, Clutter.EventType.BUTTON_PRESS, Clutter.EventType.TOUCH_BEGIN].includes(event.type()))
            return Clutter.EVENT_PROPAGATE;
        const now = GLib.get_monotonic_time();
        // Someone who types without a pause isn't answering this card. Clicks
        // and Esc, which only puts the card aside, get through after a while.
        const key = event.type() === Clutter.EventType.KEY_PRESS ? event.get_key_symbol() : 0;
        const typing = key && key !== Clutter.KEY_Escape;
        // A letter is meant for another window, and so is the Space after it.
        if (key && Clutter.keysym_to_unicode(key) > 32)
            this._quietUntil = Math.max(this._quietUntil, now + QUIET_US);
        if (now >= this._quietUntil || (!typing && now >= this._quietFrom + QUIET_LIMIT_US))
            return Clutter.EVENT_PROPAGATE;
        this._quietUntil = now + QUIET_US;
        return Clutter.EVENT_STOP;
    }

    _scroll(event) {
        const pages = {[Clutter.KEY_Page_Up]: -0.8, [Clutter.KEY_Page_Down]: 0.8}[event.get_key_symbol()];
        const adjustment = this._shown?.scroll?.vadjustment;
        if (!pages || !adjustment)
            return Clutter.EVENT_PROPAGATE;
        adjustment.value += pages * adjustment.page_size;
        return Clutter.EVENT_STOP;
    }

    _workHeight() {
        const area = Main.layoutManager.getWorkAreaForMonitor(Main.layoutManager.primaryIndex);
        return area.height / St.ThemeContext.get_for_stage(global.stage).scale_factor;
    }

    _box(style, vertical = false) {
        return new St.BoxLayout({style_class: style, x_expand: true,
            orientation: vertical ? Clutter.Orientation.VERTICAL : Clutter.Orientation.HORIZONTAL});
    }

    _wrap(button) {
        const label = button.get_child();
        if (label?.clutter_text) {
            label.clutter_text.line_wrap = true;
            label.clutter_text.line_wrap_mode = Pango.WrapMode.WORD_CHAR;
            label.clutter_text.line_alignment = Pango.Alignment.CENTER;
            label.clutter_text.ellipsize = Pango.EllipsizeMode.NONE;
        }
        return button;
    }

    /** A dialog button, so its key works, placed in one of our own rows. */
    _button(row, name, style, action, params = {}) {
        const button = this._dialog.addButton({label: name, action, ...params});
        this._dialog.buttonLayout.remove_child(button);
        button.add_style_class_name(style);
        this._wrap(button);
        row.add_child(button);
        this._buttons.push({name, button});
        return button;
    }

    _steps(steps) {
        const list = this._box('attention-gate-steps', true);
        steps.forEach((step, index) => {
            const row = this._box('attention-gate-step');
            row.add_child(new St.Label({text: `${index + 1}.`, style_class: 'attention-gate-number'}));
            row.add_child(this._label(step, 'attention-gate-body'));
            list.add_child(row);
        });
        return list;
    }

    _closeDialog() {
        this._shown = null;
        this._later = null;
        delete this._ages.card;
        this._dialog.close();
    }

    _render(resized = false) {
        const cards = [...this._queue.values()];
        this._renderReminder(cards.filter(item => this._isShrunk(item)));
        const rank = item => 2 * Number(item.severity === 'severe') + Number(item.id === this._front);
        const waiting = cards.filter(item => !this._isShrunk(item)).sort((a, b) => rank(b) - rank(a));
        const item = waiting[0];
        if (this._opening && item?.severity !== 'severe') {
            this._closeDialog();
            return;
        }
        // Give the page or conversation just opened a moment in front.
        if (item && item.severity !== 'severe' && GLib.get_monotonic_time() < this._calmUntil) {
            this._closeDialog();
            this._retryOpen();
            return;
        }
        if (!item) {
            this._closeDialog();
            if (this._retry) {
                GLib.source_remove(this._retry);
                this._retry = 0;
            }
            return;
        }
        // Wait for any existing system modal (e.g. authentication) to finish.
        // This is a retry for a modal grab, never an expiry timer.
        if (Main.modalCount > (this._dialog._hasModal ? 1 : 0) || Main.sessionMode.isLocked) {
            this._retryOpen();
            return;
        }
        const same = this._shown?.id === item.id;
        if (!same)
            this._later = null;
        // Leave an open card alone when nothing on it changed. Rebuilding
        // would move keyboard focus and reset the scroll position.
        const key = JSON.stringify([item, this._failed.get(item.id), waiting.length, this._later]);
        if (same && this._shown.key === key && !resized)
            return;
        const focused = this._later !== this._shown?.later ? (this._later ? DELAYS[0][0] : 'Later')
            : this._buttons?.find(({button}) => button.has_key_focus())?.name;
        const severe = item.severity === 'severe';
        for (const [style, wanted] of [['attention-gate-agent', item.agent], ['attention-gate-severe', severe]]) {
            if (wanted)
                this._dialog.dialogLayout.add_style_class_name(style);
            else
                this._dialog.dialogLayout.remove_style_class_name(style);
        }
        this._dialog.contentLayout.destroy_all_children();
        this._dialog.clearButtons();
        this._buttons = [];
        delete this._ages.card;
        this._dialog.contentLayout.get_parent().style = `max-height: ${Math.floor(this._workHeight() - 48)}px;`;
        this._dialog.accessible_name = item.title;
        const shown = {id: item.id, key, later: this._later};
        const primary = item.agent ? this._renderAgent(this._view(item), waiting.length - 1, shown)
            : this._renderPlain(item, severe, waiting.length);
        shown.primary = this._buttons.find(({button}) => button === primary)?.name;
        const focus = (same && this._buttons.find(({name}) => name === focused)?.button) || primary;
        this._dialog.setInitialKeyFocus(focus);
        if (!same || (shown.primary !== this._shown.primary && shown.later === this._shown.later))
            this._startQuiet();
        if (this._dialog.open()) {
            this._shown = shown;
            focus.grab_key_focus();
        } else {
            this._shown = null;
            this._retryOpen();
        }
    }

    _renderPlain(item, severe, count) {
        const card = this._dialog.contentLayout;
        card.add_child(this._header(severe ? 'DROP EVERYTHING · SEVERE' : 'NEEDS YOUR ATTENTION',
            'dialog-warning-symbolic', 24));
        card.add_child(this._label(item.app.slice(0, 200), 'attention-gate-source'));
        card.add_child(this._label(item.title.slice(0, 180), 'attention-gate-title'));
        card.add_child(this._label(item.body.split('\n').slice(0, 6).join('\n').slice(0, 650), 'attention-gate-body'));
        if (this._failed.has(item.id))
            card.add_child(this._label(PROBLEMS[this._failed.get(item.id)], 'attention-gate-problem'));
        card.add_child(this._label((count > 1 ? `${count} items need attention · ` : '') + 'Stays until you dismiss it',
            'attention-gate-footnote'));
        const row = this._box('attention-gate-row');
        this._dialog.buttonLayout.add_child(row);
        if (this._later === item.id)
            return this._renderDelays(row, item.id, 'attention-gate-later');
        if (!severe)
            this._button(row, 'Later', 'attention-gate-later', () => this._chooseDelay(item.id));
        return this._button(row, 'Dismiss', 'attention-gate-dismiss', () => this._dismiss(item.id),
            {default: true, key: Clutter.KEY_Escape});
    }

    _renderAgent(view, others, shown) {
        const {id, who} = view;
        const card = this._dialog.contentLayout;
        const header = this._header(`${who} needs you` + (view.reason ? `  ·  ${view.reason}` : ''),
            'chat-message-new-symbolic', 18);
        header.add_child(this._ageLabel('card', view.received));
        const choosing = this._later === id;
        const shrink = this._button(header, '', 'attention-gate-shrink', () => this._shrink(id),
            choosing ? {} : {key: Clutter.KEY_Escape});
        shrink.set({child: new St.Icon({icon_name: 'window-minimize-symbolic', icon_size: 16}),
            accessible_name: 'Keep in the corner', x_expand: false});
        card.add_child(header);

        const body = this._box('attention-gate-content', true);
        body.add_child(this._label(view.title, 'attention-gate-title'));
        if (view.why)
            body.add_child(this._label(view.why, 'attention-gate-body'));
        if (view.steps.length)
            body.add_child(this._steps(view.steps));
        else if (view.missing)
            body.add_child(this._label(`${who} didn’t include the steps. Open the conversation to see them.`, 'attention-gate-body'));
        else if (!view.why && !view.link && !view.options.length)
            body.add_child(this._label(view.detail, 'attention-gate-body'));
        if (view.options.length && !view.canReply)
            body.add_child(this._label('Choices: ' + view.options.join(', '), 'attention-gate-body'));
        const where = this._box('attention-gate-place');
        where.add_child(new St.Icon({icon_name: 'computer-symbolic', icon_size: 16}));
        where.add_child(this._label(view.place, 'attention-gate-source'));
        body.add_child(where);
        const problem = this._failed.get(id);
        if (view.shortcut && (!view.canOpen || problem === 'open'))
            body.add_child(this._label('Press Esc first. ' + view.shortcut, 'attention-gate-body'));
        shown.scroll = new St.ScrollView({style_class: 'attention-gate-scroll', child: body, x_expand: true,
            hscrollbar_policy: St.PolicyType.NEVER, vscrollbar_policy: St.PolicyType.AUTOMATIC});
        card.add_child(shown.scroll);
        // Outside the scrolling part, so a problem is always visible.
        if (problem)
            card.add_child(this._label(PROBLEMS[problem], 'attention-gate-problem'));

        // The buttons, in order of how directly they finish the request.
        const actions = this._box('attention-gate-actions', true);
        this._dialog.buttonLayout.add_child(actions);
        let primary = null;
        const row = this._box('attention-gate-row');
        row.layout_manager.homogeneous = true;
        const add = (name, action) => {
            if (primary)
                return this._button(row, name, 'attention-gate-secondary', action);
            primary = this._button(actions, name, 'attention-gate-open', action, {default: true});
            return primary;
        };
        if (view.link)
            add(`Open ${view.host}`, () => this._openLink(id, view.link));
        if (view.options.length && view.canReply) {
            // Side by side when short, otherwise stacked so nothing is cut off.
            const stacked = view.options.length > 3 || view.options.some(option => option.length > 16);
            const choices = this._box('attention-gate-row', stacked);
            choices.layout_manager.homogeneous = !stacked;
            const style = primary ? 'attention-gate-secondary' : 'attention-gate-open';
            view.options.forEach((name, option) => {
                const button = this._button(choices, name, style, () => this._emitAction(id, 'option', {option}));
                primary ??= button;
            });
            actions.add_child(choices);
        }
        if (view.canOpen)
            add('Open conversation', () => this._openConversation(id));
        if (view.canReply)
            add('Done', () => this._emitAction(id, 'done'));
        const dismiss = () => this._dismiss(id);
        const closes = !primary;
        if (closes)
            add('Dismiss', dismiss);
        if (row.get_n_children())
            actions.add_child(row);
        else
            row.destroy();

        const quiet = this._box('attention-gate-quiet');
        actions.add_child(quiet);
        if (choosing) {
            this._renderDelays(quiet, id, 'attention-gate-link');
        } else {
            this._button(quiet, 'Later', 'attention-gate-link', () => this._chooseDelay(id));
            if (view.canReply)
                this._button(quiet, 'Can’t do this', 'attention-gate-link', () => this._emitAction(id, 'cannot'));
            if (!closes)
                this._button(quiet, 'Dismiss', 'attention-gate-link', dismiss);
        }
        let note = view.canReply ? `${who} gets your answer.` : `Closing this doesn’t notify ${who}. Reply in the conversation.`;
        note += ' Esc keeps this in the corner.';
        if (choosing)
            note = `This card comes back then. ${who} keeps waiting.`;
        actions.add_child(this._label((others ? `${others} more waiting. ` : '') + note, 'attention-gate-footnote'));
        return primary;
    }

    _chooseDelay(id) {
        this._later = this._later === id ? null : id;
        this._render();
    }

    _renderDelays(row, id, style) {
        const first = DELAYS.map(([name, minutes]) => this._button(row, name, style,
            () => this._emitAction(id, 'snooze', {minutes})))[0];
        this._button(row, 'Back', style, () => this._chooseDelay(id), {key: Clutter.KEY_Escape});
        return first;
    }

    /** Otherwise a full-screen window that redraws can go straight to the display, over the card. */
    _keepOnTop(wanted) {
        if (this._onTop === wanted)
            return;
        // GNOME counts these calls, so each one needs its counterpart.
        this._onTop = wanted;
        if (wanted)
            global.compositor.disable_unredirect();
        else
            global.compositor.enable_unredirect();
    }

    _renderReminder(items) {
        const reminder = this._reminder;
        delete this._ages.reminder;
        reminder.destroy_all_children();
        if (!items.length || Main.sessionMode.isLocked) {
            reminder.hide();
            this._keepOnTop(false);
            this._cornerShown = null;
            return;
        }
        const order = [...this._shrunk.keys()];
        items.sort((a, b) => order.indexOf(b.id) - order.indexOf(a.id));
        const item = items.find(({id}) => id === this._corner) ?? items[0];
        const view = this._view(item);
        // A second click meant for the previous request must not answer this one.
        const showing = `${item.id} ${this._identity(item)}`;
        if (this._cornerShown && this._cornerShown !== showing)
            this._cornerReady = GLib.get_monotonic_time() + QUIET_US;
        this._cornerShown = showing;
        const add = (row, label, style, action) => {
            // Not focusable: the corner must never take the keyboard.
            const button = this._wrap(new St.Button({label, style_class: style, x_expand: true, reactive: true}));
            button.connect('clicked', action);
            row.add_child(button);
        };
        const settled = action => () => {
            if (GLib.get_monotonic_time() >= this._cornerReady)
                action();
        };
        const header = this._header(view.bare && view.reason ? `${view.who}  ·  ${view.reason}` : `${view.who} needs you`);
        header.add_child(this._ageLabel('reminder', view.received));
        reminder.add_child(header);
        const body = this._box('attention-gate-content', true);
        body.add_child(this._label(view.title, 'attention-gate-title'));
        if (view.choices.length)
            body.add_child(this._label(`Choices: ${view.choices.join(', ')}`, 'attention-gate-body'));
        if (view.bare && view.place)
            body.add_child(this._label(view.place, 'attention-gate-source'));
        if (view.steps.length)
            body.add_child(this._steps(view.steps));
        reminder.add_child(new St.ScrollView({style_class: 'attention-gate-scroll', child: body, x_expand: true,
            hscrollbar_policy: St.PolicyType.NEVER, vscrollbar_policy: St.PolicyType.AUTOMATIC}));
        if (this._failed.has(view.id))
            reminder.add_child(this._label(PROBLEMS[this._failed.get(view.id)], 'attention-gate-problem'));
        const row = this._box('attention-gate-row');
        row.layout_manager.homogeneous = true;
        if (view.bare && view.canOpen)
            add(row, 'Open conversation', 'attention-gate-small attention-gate-strong', settled(() => this._openConversation(view.id)));
        if (view.canReply)
            add(row, 'Done', 'attention-gate-small attention-gate-strong', settled(() => this._emitAction(view.id, 'done')));
        else
            add(row, 'Dismiss', 'attention-gate-small', settled(() => this._dismiss(view.id)));
        if (!view.bare)
            add(row, 'Expand', 'attention-gate-small', () => this._expand(view.id));
        reminder.add_child(row);
        const others = items.filter(other => other !== item);
        if (others.length && !this._listing) {
            add(reminder, `+${others.length} more`, 'attention-gate-more', () => {
                this._listing = true;
                this._render();
            });
        } else if (others.length) {
            const list = this._box('attention-gate-others', true);
            for (const other of others) {
                add(list, other.title.slice(0, 180), 'attention-gate-more', () => {
                    this._corner = other.id;
                    this._listing = false;
                    this._render();
                });
            }
            reminder.add_child(new St.ScrollView({child: list, x_expand: true,
                hscrollbar_policy: St.PolicyType.NEVER, vscrollbar_policy: St.PolicyType.AUTOMATIC}));
        }
        const area = Main.layoutManager.getWorkAreaForMonitor(Main.layoutManager.primaryIndex);
        const margin = 16 * St.ThemeContext.get_for_stage(global.stage).scale_factor;
        reminder.style = `max-height: ${Math.min(440, Math.floor(this._workHeight() - 72))}px;`;
        this._keepOnTop(true);
        reminder.show();
        const [, width] = reminder.get_preferred_width(-1);
        // Below the title or tab bar of a maximized window.
        reminder.set_position(area.x + area.width - width - margin, area.y + 3.5 * margin);
    }

    disable() {
        this._finishOpen();
        this._forgetActions();
        if (this._clock)
            GLib.source_remove(this._clock);
        if (this._workarea)
            global.display.disconnect(this._workarea);
        if (this._session)
            Main.sessionMode.disconnect(this._session);
        this._endPaintWatch();
        this._clock = this._workarea = this._session = 0;
        if (this._watch)
            Gio.bus_unwatch_name(this._watch);
        this._filtering = false;
        if (this._retry)
            GLib.source_remove(this._retry);
        this._retry = 0;
        this._dialog?.close();
        this._dialog?.destroy();
        this._dialog = null;
        this._keepOnTop(false);
        this._reminder?.destroy();
        this._reminder = null;
        if (this._signal)
            Gio.DBus.session.signal_unsubscribe(this._signal);
        for (const name of this._names ?? [])
            Gio.bus_unown_name(name);
        this._names = [];
        this._export?.unexport();
        this._injections?.clear();
        this._queue?.clear();
        this._dismissed?.clear();
    }
}
