import assert from 'node:assert/strict';
import {mkdtempSync, mkdirSync, writeFileSync, readFileSync, rmSync, existsSync} from 'node:fs';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import {setTimeout as delay} from 'node:timers/promises';

// Run the actual ESM plugin and an isolated executable. A fake project path
// includes shell syntax so any unintended command interpolation is visible.
const home = mkdtempSync(join(tmpdir(), 'stillwatch-opencode-'));
const oldHome = process.env.HOME;
try {
    process.env.HOME = home;
    mkdirSync(join(home, '.local/bin'), {recursive: true});
    writeFileSync(join(home, '.local/bin/stillwatch'), `#!/bin/sh
set -eu
test "$1" = agent && test "$2" = opencode && test "$#" -eq 2 || exit 1
test "$PWD" = "$HOME" || exit 1
cat > "$HOME/event-$$.tmp"
mv "$HOME/event-$$.tmp" "$HOME/event-$$.json"
`, {mode: 0o700});
    const source = readFileSync('src/stillwatch/resources/opencode.js').toString('base64');
    const {Stillwatch} = await import('data:text/javascript;base64,' + source);
    const directory = '/example/cat $(touch untrusted)';
    const hooks = await Stillwatch({directory});
    const properties = {sessionID: 'session', id: 'request', question: 'sensitive', command: 'private'};
    for (const type of ['question.asked', 'permission.asked', 'session.idle', 'permission.replied'])
        await hooks.event({event: {type, properties}});
    await hooks.event({event: {type: 'question.asked'}});
    await hooks.event({event: {type: 'permission.asked', properties: {sessionID: 'session'}}});
    const {readdirSync} = await import('node:fs');
    const deliveries = () => readdirSync(home).filter(f => f.endsWith('.json'));
    for (let i = 0; i < 100 && deliveries().length < 2; i++)
        await delay(25);
    const messages = deliveries().map(f => JSON.parse(readFileSync(join(home, f), 'utf8')));
    assert.deepEqual(messages.map(m => m.hook_event_name).sort(), ['permission.asked', 'question.asked']);
    for (const data of messages)
        assert.deepEqual(data, {hook_event_name: data.hook_event_name, session_id: 'session',
            request_id: 'request', cwd: directory});
    assert.equal(existsSync(join(home, 'untrusted')), false);
    console.log('OpenCode forwarded only request metadata for the two waiting events.');
} finally {
    if (oldHome === undefined)
        delete process.env.HOME;
    else
        process.env.HOME = oldHome;
    rmSync(home, {recursive: true, force: true});
}
