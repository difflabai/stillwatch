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


def hook_entry(client):
    # Invoke a fixed executable from outside the agent's project, even when
    # that project happens to contain a Python package named stillwatch.
    launcher = shlex.quote(str(locations()['launcher']))
    command = f'cd "$HOME" && {launcher} agent {client}'
    if client == 'cursor':
        return 'afterAgentResponse', {'command': command, 'timeout': 5}
    return 'Notification', {
        'matcher': '^(' + '|'.join(NOTIFICATIONS) + ')$',
        'hooks': [{'type': 'command', 'command': command, 'timeout': 5}],
    }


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
    event, entry = hook_entry(client)
    hooks = data.setdefault('hooks', {})
    entries = hooks.setdefault(event, [])
    if not isinstance(entries, list):
        raise ValueError('invalid_hook_list')
    if action == 'install' and entry not in entries:
        if client == 'cursor':
            data.setdefault('version', 1)
        entries.append(entry)
    elif action == 'remove' and entry in entries:
        entries.remove(entry)
        if not entries:
            del hooks[event]
        if not hooks:
            del data['hooks']
    else:
        return entry in entries
    if not data or (client == 'cursor' and data == {'version': 1}):
        path.unlink(missing_ok=True)
    else:
        write_client_file(path, json.dumps(data, indent=2, ensure_ascii=False) + '\n')
    return entry in entries


def manage(action, clients):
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
            print(CLIENTS[client], 'configured' if enabled else 'not configured')
        except (OSError, ValueError):
            print(CLIENTS[client], 'configuration could not be safely updated. Check the hook file.')
            failed = True
    if restart:
        session_environment()
        selected = 'stillwatch-server.service' if config().get('server_mode') else 'stillwatch.service'
        subprocess.run(['systemctl', '--user', 'try-restart', selected], check=True)
    return int(failed)
