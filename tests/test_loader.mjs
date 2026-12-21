import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';

// Only the import itself is replaced; tests/shell/run.sh covers the real one.
let content = 'one', finish;
const imports = [], events = [];
class Gate {
    constructor(memory) { this.memory = memory; }
    enable() { events.push('enable'); if (content === 'broken') throw new Error('broken'); }
    disable() { events.push('disable'); }
}
const context = {
    console: {error() { events.push('error'); }}, Extension: class {},
    GLib: {ChecksumType: {}, compute_checksum_for_data: (_type, bytes) => `sum-${bytes}`},
    load(uri) { imports.push(uri); return new Promise(resolve => { finish = () => resolve({Gate}); }); },
};
vm.createContext(context);
vm.runInContext(fs.readFileSync('src/stillwatch/resources/extension/extension.js', 'utf8')
    .replace(/^import .*;\n/gm, '').replace('await import(', 'await load(')
    .replace('export default class AttentionGate', 'globalThis.Loader = class AttentionGate'), context);
const loader = new context.Loader();
loader.dir = {get_child: name => ({load_contents: () => [true, content], get_uri: () => `file:///example/${name}`})};

let pending = loader.enable();
finish();
await pending;
const memory = loader._gate.memory;
loader.disable();
content = 'two';
pending = loader.enable();
finish();
await pending;
assert.deepEqual(imports, ['file:///example/gate.js?v=sum-one', 'file:///example/gate.js?v=sum-two']);
assert.equal(loader._gate.memory, memory, 'Cards in the corner survive a reload');
loader.disable();
assert.deepEqual(events.splice(0), ['enable', 'disable', 'enable', 'disable']);

// Turned off, then on again, before the first import finished.
pending = loader.enable();
const first = finish;
loader.disable();
const second = loader.enable();
first();
await pending;
assert.deepEqual(events, [], 'A cancelled import never starts');
finish();
await second;
assert.deepEqual(events.splice(0), ['enable']);
loader.disable();

events.length = 0;
content = 'broken';
pending = loader.enable();
finish();
await pending;
assert.deepEqual(events, ['enable', 'error', 'disable'], 'A failed start is cleaned up and does not reject');
assert.equal(loader._gate, null);
console.log('Extension loading, reload and cancellation checks passed.');
