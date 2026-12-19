// Local OpenCode plugin. Only forward the event type and short-lived locators.
import {spawn} from 'node:child_process';
import {homedir} from 'node:os';
import {join} from 'node:path';

export const Stillwatch = async ({directory}) => ({
    event: async ({event}) => {
        if (!['permission.asked', 'question.asked'].includes(event?.type))
            return;
        const {id, sessionID} = event.properties ?? {};
        if (typeof id !== 'string' || !id || typeof sessionID !== 'string' || !sessionID)
            return;
        const child = spawn(join(homedir(), '.local/bin/stillwatch'), ['agent', 'opencode'],
            {cwd: homedir(), stdio: ['pipe', 'ignore', 'ignore'], timeout: 5000});
        child.on('error', () => {});
        child.stdin.on('error', () => {});
        child.stdin.end(JSON.stringify({
            hook_event_name: event.type, session_id: sessionID, request_id: id, cwd: directory,
        }));
        child.unref();
    },
});
