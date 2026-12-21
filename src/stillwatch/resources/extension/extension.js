import GLib from 'gi://GLib';
import {Extension} from 'resource:///org/gnome/shell/extensions/extension.js';

// GNOME imports this file once per login, so it stays tiny and stable. All
// behavior lives in gate.js, which is imported again whenever its content
// changes. Turning the extension off and on is enough to load an update.
export default class AttentionGate extends Extension {
    async enable() {
        const run = this._run = {};
        // Outlives a reload or a locked screen: which cards the user has
        // already moved to the corner. GNOME disables extensions on lock.
        this._memory ??= new Map();
        try {
            const file = this.dir.get_child('gate.js');
            const [, bytes] = file.load_contents(null);
            const version = GLib.compute_checksum_for_data(GLib.ChecksumType.SHA256, bytes);
            const {Gate} = await import(`${file.get_uri()}?v=${version}`);
            if (this._run !== run)
                return;
            this._gate = new Gate(this._memory);
            this._gate.enable();
        } catch (error) {
            // Rejecting would leave GNOME unwilling to enable a repaired copy.
            console.error(`Stillwatch could not load its cards: ${error?.message}\n${error?.stack}`);
            if (this._run === run)
                this.disable();
        }
    }

    disable() {
        this._run = null;
        const gate = this._gate;
        this._gate = null;
        gate?.disable();
    }
}
