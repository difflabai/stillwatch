"""Stillwatch command line; GUI/system dependencies load only when needed."""
import argparse
import json
import sqlite3
from pathlib import Path
import sys
import subprocess
from . import __version__

def seconds(text):
    value = int(text)
    if value < 0:
        raise ValueError
    return value

def main():
    parser = argparse.ArgumentParser(prog='stillwatch', description='A quiet GNOME inbox with AI attention triage.')
    parser.add_argument('--version', action='version', version=__version__)
    commands = parser.add_subparsers(dest='command', required=True)
    installer = commands.add_parser('install', help='Install for this user; local history by default')
    installer.add_argument('--dry-run', action='store_true')
    installer.add_argument('--enable-ai', action='store_true', help='Opt into sending new notification text to NanoGPT')
    installer.add_argument('--agent-source', metavar='LABEL', help='Only record agent alerts for another device to collect; no inbox, services or desktop changes')
    for command in ('uninstall', 'doctor', 'enable-ai', 'disable-ai', 'key', 'record', 'attention'):
        commands.add_parser(command)
    commands.add_parser('repair', help='Restore GNOME banner filtering without changing pairing or AI')
    from .agents import CLIENTS, KINDS, SOURCES
    agents = commands.add_parser('agents', help='Manage local agent notification integrations')
    actions = agents.add_subparsers(dest='action', required=True)
    actions.add_parser('status')
    for action in ('install', 'remove'):
        group = actions.add_parser(action)
        group.add_argument('clients', nargs='+', choices=tuple(CLIENTS))
        if action == 'install':
            group.add_argument('--guidance', action='store_true',
                               help='Also add instructions for explicit pings to user-level agent rules')
    hook = commands.add_parser('agent', help='Receive an agent event as JSON on stdin')
    hook.add_argument('client', choices=tuple(c for c in CLIENTS if c != 'codex'))
    ping = commands.add_parser('ping', help='Request human attention on this and paired desktops')
    ping.add_argument('client', choices=tuple(SOURCES))
    ping.add_argument('reason', nargs='?', choices=tuple(KINDS), default='question')
    ping.add_argument('--session', help='Optional local deduplication label for a separate session')
    ping.add_argument('--action', default='', help='Short next step visible on paired devices (96 characters). No prompts, commands or secrets.')
    ping.add_argument('--task', default='', help='Optional non-sensitive conversation label visible on paired devices (64 characters)')
    # Validated by hand: a rejected value must never be echoed.
    ping.add_argument('--detail', default='', help='Why it matters or what is blocked (240 characters)')
    ping.add_argument('--step', action='append', default=[], help='One thing to do, in order. Repeat up to 5 times (140 characters each)')
    ping.add_argument('--link', default='', help='The https page where the user can act, without a query or sign-in details')
    ping.add_argument('--option', action='append', default=[], help='One choice for a question or decision. Repeat 2 to 4 times (40 characters each)')
    ping.add_argument('--wait', action='store_true', help='After the receipt, wait and print what the user chose')
    ping.add_argument('--timeout', type=seconds, help='Stop waiting after this many seconds (exit status 3)')
    wait = commands.add_parser('wait', help='Wait for the user to respond to a ping made on this device')
    wait.add_argument('receipt', help='Receipt printed by stillwatch ping')
    wait.add_argument('--timeout', type=seconds, help='Stop waiting after this many seconds (exit status 3)')
    resolve = commands.add_parser('resolve', help='Close an explicit ping made on this device')
    resolve.add_argument('receipt', help='Receipt printed by stillwatch ping')
    view = commands.add_parser('view', help='Open notification history')
    view.add_argument('--smoke-test', action='store_true', help=argparse.SUPPRESS)
    view.add_argument('--capture', action='store_true', help=argparse.SUPPRESS)
    demo = commands.add_parser('demo', help='Show a fictional alert without calling a model')
    demo.add_argument('--severe', action='store_true', help='Show a red severe example')
    demo.add_argument('--smoke-test', action='store_true', help=argparse.SUPPRESS)
    demo.add_argument('--capture', action='store_true', help=argparse.SUPPRESS)
    profile = commands.add_parser('profile', help='Optional compact desktop profile')
    profile.add_argument('action', choices=('apply', 'restore'))
    profile.add_argument('--terminal', action='store_true', help='Also adjust an existing Kitty configuration')
    profile.add_argument('--quiet-crash-reports', action='store_true', help='Also disable recurring Ubuntu crash-report popups')
    commands.add_parser('config', help='Print policy, never credentials')
    commands.add_parser('exchange', help=argparse.SUPPRESS)
    sync = commands.add_parser('sync', help='Share deduplicated events and dismissals over SSH')
    sync_commands = sync.add_subparsers(dest='action', required=True)
    pair = sync_commands.add_parser('pair')
    pair.add_argument('host', help='An existing, trusted SSH host or alias')
    pair.add_argument('--label', default='Laptop', help='Label for this device')
    pair.add_argument('--authority', action='store_true', help='Explicitly pin this server as the authority, replacing any previous pin')
    source = sync_commands.add_parser('source', help='Collect agent alerts from an account without sharing other notifications')
    source.add_argument('host', help='An existing, trusted SSH host or alias')
    satellite = sync_commands.add_parser('satellite')
    satellite.add_argument('--label', default='Workstation')
    authority = sync_commands.add_parser('authority')
    authority.add_argument('--label', default='Server')
    name = sync_commands.add_parser('label')
    name.add_argument('name')
    sync_commands.add_parser('run')
    sync_commands.add_parser('status')
    phone = commands.add_parser('phone', help='Pair a GrapheneOS/Android notification companion')
    phone_commands = phone.add_subparsers(dest='action', required=True)
    setup = phone_commands.add_parser('setup')
    setup.add_argument('--bind', default='127.0.0.1')
    setup.add_argument('--port', type=int, default=8794)
    phone_pair = phone_commands.add_parser('pair')
    phone_pair.add_argument('--url', required=True)
    phone_pair.add_argument('--output', required=True, help='Private pairing JSON; never publish it')
    phone_pair.add_argument('--label', default='Phone')
    phone_commands.add_parser('run')
    phone_commands.add_parser('status')
    args = parser.parse_args()
    if args.command == 'ping' and args.timeout is not None and not args.wait:
        parser.error('--timeout needs --wait')
    try:
        if args.command == 'agents':
            from .integrations import manage
            return manage(args.action, getattr(args, 'clients', CLIENTS),
                          with_guidance=getattr(args, 'guidance', False))
        elif args.command == 'agent':
            from .agents import hook
            hook(args.client)
        elif args.command in ('ping', 'wait', 'resolve'):
            from .agents import command
            return command(args)
        elif args.command == 'phone':
            from . import phone
            if args.action == 'setup':
                phone.setup(args.bind, args.port)
            elif args.action == 'pair':
                phone.pair(args.url, args.output, args.label)
            else:
                {'run': phone.run, 'status': phone.status}[args.action]()
        elif args.command == 'exchange':
            from .sync import exchange
            exchange()
        elif args.command == 'sync':
            from . import sync
            if args.action == 'pair':
                sync.pair(args.host, args.label, args.authority)
            elif args.action == 'source':
                sync.add_source(args.host)
            elif args.action == 'satellite':
                from .install import satellite
                satellite(args.label)
            elif args.action == 'authority':
                from .install import authority
                authority(args.label)
            elif args.action == 'label':
                sync.label(args.name)
            else:
                {'run': sync.run, 'status': sync.status}[args.action]()
        elif args.command == 'view':
            from .history import viewer
            viewer(args.smoke_test)
        elif args.command == 'record':
            from .history import recorder
            recorder()
        elif args.command in ('attention', 'demo'):
            from .popup import run
            run(demo=args.command == 'demo', severe=getattr(args, 'severe', False), smoke=getattr(args, 'smoke_test', False), capture=getattr(args, 'capture', False))
        elif args.command == 'profile':
            from . import profile
            profile.apply(args.terminal, args.quiet_crash_reports) if args.action == 'apply' else profile.restore()
        elif args.command == 'config':
            from .decision import config
            fields = {'enabled','server_mode','present_attention','show_cards','share_questions','model','threshold','category_thresholds','attention_rules','codex_status','timeout_seconds','max_delay_seconds','cooldown_seconds','excluded_apps','instructions','criteria'}
            print(json.dumps({key:value for key,value in config().items() if key in fields}, indent=2))
        else:
            from . import install
            if args.command == 'install':
                install.install(args.dry_run, args.enable_ai, args.agent_source)
            elif args.command == 'doctor':
                return 0 if all(install.doctor(runtime=True).values()) else 1
            elif args.command == 'repair':
                return install.repair()
            else:
                {'uninstall': install.uninstall, 'enable-ai': install.activate_ai, 'disable-ai': install.disable_ai, 'key': install.save_key}[args.command]()
    except (OSError, ValueError, RuntimeError, ImportError, sqlite3.Error, subprocess.CalledProcessError) as error:
        # Credentials and notification content never go into diagnostic output.
        print(f'Stillwatch: {type(error).__name__}. Check dependencies, configuration, or the service journal.', file=sys.stderr)
        return 1
    return 0

if __name__ == '__main__':
    raise SystemExit(main())
