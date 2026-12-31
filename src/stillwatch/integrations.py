"""Explicit per-client setup. Merge only Stillwatch's own passive hooks."""
import json
import os
from pathlib import Path
import shlex
import stat
import subprocess
import tempfile

from .agents import CLIENTS, NOTIFICATIONS
from .decision import POLICY, config
from .install import MANIFEST, RESOURCES, locations, session_environment
from .paths import CONFIG_HOME, private_write


def destination(client):
    home = Path.home()
    return {
        'claude': home / '.claude/settings.json',
        'grok': home / '.grok/hooks/stillwatch.json',
        'cursor': home / '.cursor/hooks.json',
        'opencode': CONFIG_HOME / 'opencode/plugins/stillwatch.js',
    }[client]


def hook_entries(client):
    # Invoke a fixed executable from outside the agent's project, even when
    # that project happens to contain a Python package named stillwatch.
    launcher = shlex.quote(str(locations()['launcher']))
    command = f'cd "$HOME" && {launcher} agent {client}'
    if client == 'cursor':
        return [('afterAgentResponse', {'command': command, 'timeout': 5})]
    entries = [('Notification', {
        'matcher': '^(' + '|'.join(NOTIFICATIONS) + ')$',
        'hooks': [{'type': 'command', 'command': command, 'timeout': 5}],
    })]
    if client == 'claude':
        # Claude Code holds its notification back for six seconds, and longer
        # while the user types. This event arrives with the dialog. Running it
        # in the background means it can neither delay nor answer the prompt.
        entries.append(('PermissionRequest', {
            'hooks': [{'type': 'command', 'command': command, 'timeout': 5, 'async': True}],
        }))
    return entries


def write_client_file(path, text):
    # Never change permissions of another application's parent directory.
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if path.is_symlink():
        raise ValueError('symlinked_hook_file')
    mode = stat.S_IMODE(path.stat().st_mode) if path.exists() else 0o600
    with tempfile.NamedTemporaryFile(mode='w', dir=path.parent, delete=False) as temp:
        try:
            temp.write(text)
            temp.flush()
            os.fchmod(temp.fileno(), mode)
            os.replace(temp.name, path)
        finally:
            Path(temp.name).unlink(missing_ok=True)


def guidance_path(client):
    home = Path.home()
    return {
        'codex': Path(os.environ.get('CODEX_HOME') or home / '.codex') / 'AGENTS.md',
        'claude': home / '.claude/CLAUDE.md',
        'grok': home / '.grok/AGENTS.md',
        'cursor': home / '.cursor/rules/stillwatch.mdc',
        'opencode': CONFIG_HOME / 'opencode/AGENTS.md',
    }[client]


BEGIN = '<!-- BEGIN STILLWATCH AGENT PINGS -->'
END = '<!-- END STILLWATCH AGENT PINGS -->'


def _block(client, text):
    header = ('---\ndescription: Stillwatch attention requests\nalwaysApply: true\n---\n'
              if client == 'cursor' else '')
    return f'{header}\n{BEGIN}\n{text}{END}\n'


_CHAT_REQUEST = """Follow existing escalation instructions first. When work needs the user's own
input, explain the exact request in this conversation. For a blocker described
only in conversation, run this once in the background, on the machine running
this session, including over SSH:"""

_CODEX_REQUEST = """Follow existing escalation instructions first. Explain what is blocked in chat.
Ask each question once. For a choice with 2 to 4 public options, use
Stillwatch with `--wait` and one `--option` per choice. Do not also open
`request_user_input_async` or another Codex question for the same decision.
A card click returns to the waiting command and cannot submit a Codex form.
If a form is already open, or the question needs free text or private details,
use Codex alone. Keep approvals in the client's own prompt or conversation.

For a choice, keep reading the waiting command until it returns an answer
or the request closes. On `option: TEXT`, promptly confirm the choice in chat
and continue within existing permissions. Don't ask for the same choice again.
If the user answers in chat first, resolve the card.

For a Stillwatch request, run this once in the background on the machine
running this session, including over SSH."""


def guidance_text(client):
    return _wait_guidance(client, _CODEX_REQUEST if client == 'codex' else _CHAT_REQUEST)


def _wait_guidance(client, intro):
    return _block(client, f'''## When you need the user to act

{intro}

```sh
~/.local/bin/stillwatch ping {client} REASON --wait \\
  --action "Turn on the review automation" --task "Repository setup" \\
  --detail "New pull requests get no review until it is on." \\
  --step "Open the Automations tab" --step "Switch on Review" \\
  --link "https://example.com/automations"
```

Replace REASON with `approval`, `question`, `decision`, `sign-in`, or `manual`,
and the examples with your own. The user should be able to act from the card
alone. Give the next step in `--action`, what is blocked in `--detail`, and each
thing to do in order as a `--step` (up to 5). Add `--link` when there is a page
to open: https, without a query or private address. For a `question` or
`decision` with set choices, give each as an `--option` (2 to 4).
All of it appears on paired devices. Use plain words. Keep prompts, commands,
codes, credentials and private details out. If an option is rejected, reword
or omit it.

The first output line is a receipt. The next one arrives when the user responds:
- `done`: the user says the step is finished. Verify it, then continue.
- `cannot`: the user can't do it. Find another way or explain the problem.
- `option: TEXT`: the user picked that choice.
- `dismissed`: the alert was closed without an answer. Don't assume one.
- `resolved`: the ping was withdrawn or replaced by a newer one.

No reply, receipt or dismissal ever grants approval or permission. Get that in
the conversation or the client's own prompt. If you can't run commands in the
background, add `--timeout 1` and check later with
`~/.local/bin/stillwatch wait RECEIPT --timeout 1`, which prints `timeout`
while the card is open.
Run `~/.local/bin/stillwatch resolve RECEIPT` on that machine when the request
is answered elsewhere or no longer relevant.
Skip pings for automatic permission dialogs, routine status, completion,
optional follow-ups, and waits another agent can resolve. If pinging fails,
still ask in the conversation.
''')


def previous_guidance(client):
    """Every block an earlier release installed, exactly as shipped, newest first."""
    previous = [_wait_guidance(client, _CHAT_REQUEST)] if client == 'codex' else []
    return previous + [_block(client, f'''## When you need the user to act

Follow existing escalation instructions first. When work needs the user's own
input, explain the exact request in this conversation. For a blocker described
only in conversation, run `~/.local/bin/stillwatch ping {client} REASON`
once on the machine running this session, including over SSH. Replace REASON
with `approval`, `question`, `decision`, `sign-in`, or `manual`. {labels} Save the returned receipt and run
`~/.local/bin/stillwatch resolve RECEIPT` on that machine when the request
is answered or no longer relevant. A receipt or dismissal never grants consent.
Skip pings for automatic permission dialogs, routine status, completion,
optional follow-ups, and waits another agent can resolve. If pinging fails,
still ask in the conversation.
''') for labels in ("""When safe, add
`--action "Plug in the test device"` and `--task "Device setup"`, replacing
the examples with the next step and a short task name. Both labels appear on
paired devices. Use plain words. Keep prompts, commands, links, codes,
credentials and private details out of the ping. Omit sensitive labels.
If a label is rejected, retry without it.""", 'Keep prompts,\ncommands, and credentials out of the ping.')]


def guidance_outdated(client):
    path = guidance_path(client)
    text = path.read_bytes().decode('utf-8') if path.exists() and not path.is_symlink() else ''
    return guidance_text(client) not in text and any(block in text for block in previous_guidance(client))


def guidance(client, action):
    """Explicit opt-in. Only add or remove our own unchanged instructions."""
    path = guidance_path(client)
    if path.is_symlink():
        raise ValueError('symlinked_guidance')
    original = path.read_bytes().decode('utf-8') if path.exists() else ''
    block = guidance_text(client)
    if block not in original:
        previous = next((text for text in previous_guidance(client) if text in original), None)
        if previous and action == 'install':
            write_client_file(path, original.replace(previous, block, 1))
            return True
        block = previous or block
    if block in original:
        if action != 'remove':
            return True
        remaining = original.replace(block, '', 1)
        if remaining:
            write_client_file(path, remaining)
        else:
            path.unlink()
        return False
    if action == 'install':
        if ('STILLWATCH AGENT PINGS' in original or (client == 'cursor' and path.exists())):
            raise ValueError('changed_guidance')
        write_client_file(path, original + block)
        return True
    return False


def configure(client, action):
    """Return whether the integration is configured, without loading any session."""
    if client == 'codex':
        policy = config()
        enabled = policy.get('codex_status', False)
        if action == 'status' or enabled == (action == 'install'):
            return enabled
        policy['codex_status'] = not enabled
        private_write(POLICY, json.dumps(policy, indent=2))
        return not enabled

    path = destination(client)
    if path.is_symlink():
        raise ValueError('symlinked_hook_file')
    if client == 'opencode':
        plugin = (RESOURCES / 'opencode.js').read_text()
        exists = path.exists()
        if exists and path.read_text() != plugin:
            raise ValueError('changed_plugin')
        if action == 'install' and not exists:
            write_client_file(path, plugin)
        elif action == 'remove' and exists:
            path.unlink()
        return path.exists()

    data = json.loads(path.read_text()) if path.exists() else {}
    if not isinstance(data, dict) or not isinstance(data.get('hooks', {}), dict):
        raise ValueError('invalid_hook_config')
    wanted = hook_entries(client)
    hooks = data.get('hooks', {})
    if any(not isinstance(hooks.get(event, []), list) for event, _ in wanted):
        raise ValueError('invalid_hook_list')
    present = [entry in hooks.get(event, []) for event, entry in wanted]
    if action == 'install' and not all(present):
        if client == 'cursor':
            data.setdefault('version', 1)
        for (event, entry), found in zip(wanted, present):
            if not found:
                data.setdefault('hooks', hooks).setdefault(event, []).append(entry)
    elif action == 'remove' and any(present):
        for (event, entry), found in zip(wanted, present):
            if found:
                hooks[event].remove(entry)
                if not hooks[event]:
                    del hooks[event]
        if not hooks:
            del data['hooks']
    else:
        return all(present)
    if not data or (client == 'cursor' and data == {'version': 1}):
        path.unlink(missing_ok=True)
    else:
        write_client_file(path, json.dumps(data, indent=2, ensure_ascii=False) + '\n')
    return action == 'install'


def manage(action, clients, *, with_guidance=False):
    if not MANIFEST.exists():
        print('Install Stillwatch first.')
        return 1
    restart = False
    failed = False
    for client in dict.fromkeys(clients):
        try:
            before = configure(client, 'status')
            enabled = configure(client, action) if action != 'status' else before
            restart |= client == 'codex' and enabled != before
            state = 'configured' if enabled else 'not configured'
            if with_guidance or action in ('remove', 'status'):
                if guidance(client, action):
                    state += (' with older ping instructions. Run: stillwatch agents install --guidance ' + client
                              if guidance_outdated(client) else ' with ping instructions')
            print(CLIENTS[client], state)
        except (OSError, ValueError):
            print(CLIENTS[client], 'configuration could not be safely updated. Check hooks and instructions.')
            failed = True
    if restart:
        session_environment()
        selected = 'stillwatch-server.service' if config().get('server_mode') else 'stillwatch.service'
        subprocess.run(['systemctl', '--user', 'try-restart', selected], check=True)
    return int(failed)
