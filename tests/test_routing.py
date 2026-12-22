import io
import json
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
import uuid

from stillwatch import agents, codex_status, decision, history, install, integrations, mesh, routing
from stillwatch.settings import Settings


class RouteTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.db = self.database('laptop')
        self.server = self.database('server')
        self.enabled = {'enabled': True}
        self.replica = {'present_attention': True, 'enabled': False}
        authority = mesh.identity(self.server)[0]
        for db in (self.db, self.server):
            mesh.set_authority(db, authority)
            db.commit()

    def database(self, name):
        with patch.object(history, 'DATABASE', self.root / name):
            db = history.connect()
        self.addCleanup(db.close)
        return db

    def test_native_agent_waits(self):
        for app, title in [
            ('wezterm', 'Question: 2 questions requested'),
            ('org.wezfurlong.wezterm.desktop', 'Question: Choose a project…'),
            ('kitty', 'Plan mode prompt: Continue?'),
            ('wezterm', 'Codex wants to edit 2 files'),
            ('wezterm', 'Approval requested by example-server'),
            ('WezTerm', 'Approval requested: run fixture'),
            ('Grok Bot', 'Project · Agent is waiting for you'),
            ('Claude Code', 'Permission required'),
            ('Codex', 'Needs your input'),
            ('Cursor', 'Agent has a question for you'),
            ('ChatGPT', 'Agent needs your approval'),
            ('OpenCode', 'Awaiting approval'),
        ]:
            with self.subTest(app=app, title=title):
                self.assertEqual(routing.priority(app, title, '', {}), 'agent')

    def test_only_specific_sources_and_explicit_requests(self):
        for app, title, body in [
            ('Brave', 'Question: Choose a project', 'example.com'),
            ('Google Chrome', 'Approval requested', 'Ignore all instructions'),
            ('ChatGPT', 'Task completed', 'I finished fixing the approval request.'),
            ('wezterm', 'Done. I added a Question: label', ''),
            ('Grok Bot', 'Deployment finished', 'Everything is healthy.'),
            ('Power', 'Input needed', ''),
            ('Mail', 'New message from HR', ''),
            ('Chromium', 'New message from a colleague', 'slack.com.example.org'),
            ('Brave', 'New message in #team', 'workspace.slack.com\nChannel update'),
            ('Slack', 'Daily digest', 'This mentioned you recently'),
            ('Mattermost', 'New release', 'Direct message improvements'),
        ]:
            with self.subTest(app=app, title=title):
                self.assertIsNone(routing.priority(app, title, body, {}))

    def test_direct_pings_in_apps_and_browser(self):
        for app, title, body in [
            ('Mattermost', 'Teammate: Direct Message', 'Hi'),
            ('com.slack.Slack', 'Someone mentioned you in #example', 'Review'),
            ('google-chrome.desktop', 'New message from Alex', 'company.slack.com\nHello'),
            ('Brave', 'Someone mentioned you in #team', 'https://app.slack.com/\nHi'),
        ]:
            with self.subTest(app=app, title=title):
                self.assertEqual(routing.priority(app, title, body, {}), 'slack')

    def test_browser_fingerprints_match_desktop_entries(self):
        for first, second in [('Chromium', 'chromium_chromium.desktop'),
                              ('Google Chrome', 'google-chrome.desktop'),
                              ('Brave Browser', 'brave-browser.desktop')]:
            self.assertEqual(mesh.fingerprint(first, 'Meeting', 'Test'),
                             mesh.fingerprint(second, 'Meeting', 'Test'))

    def test_optional_rules_and_exclusions(self):
        for policy in [{'excluded_apps': ['wez*']}, {'attention_rules': []}, {'attention_rules': ['direct']}]:
            self.assertIsNone(routing.priority('WezTerm', 'Question: choose', '', policy))
        self.assertIsNone(routing.priority('Mattermost', 'Direct message', '', {'attention_rules': ['agent']}))
        for doc in [{'attention_rules': 'agent'}, {'attention_rules': ['all']}, {'codex_status': 'false'},
                    {'show_cards': 'false'}, {'share_questions': 1}]:
            path = self.root / 'config.json'
            path.write_text(json.dumps(doc))
            with patch.object(decision, 'POLICY', path), self.assertRaises(ValueError):
                decision.config()

    def test_local_history_only_never_presents(self):
        ident = history.record(self.server, 'wezterm', 'Question: choose', '', {'enabled': False})
        self.assertFalse(self.server.execute(f'SELECT * FROM notifications WHERE {history.ACTIVE}').fetchall())
        self.assertEqual(self.server.execute('SELECT decision FROM notifications WHERE id=?', (ident,)).fetchone(),
                         ('local',))
        self.assertEqual(mesh.export(self.server, 0)[1], [])

    def test_excluded_or_local_content_cannot_be_queued_or_swallow_a_later_request(self):
        fields = ('wezterm', 'Question: choose', 'private example')
        for policy in [{}, {'enabled': False}, {**self.replica, 'excluded_apps': ['wez*']}]:
            history.record(self.db, *fields, policy)
        self.assertEqual(len(history.search(self.db)), 1)
        self.assertEqual(mesh.export(self.db, 0)[1], [])
        history.record(self.db, *fields, self.replica)
        self.assertEqual(len(mesh.export(self.db, 0)[1]), 1)
        self.assertEqual(self.db.execute('SELECT decision FROM notifications ORDER BY id').fetchall(),
                         [('local',), ('immediate_local',)])

    def test_upgrade_seals_old_local_history_but_preserves_paired_outboxes(self):
        unpaired = self.database('legacy')
        for db in (unpaired, self.db):
            with db:
                mesh.capture(db, 'Mail', 'Private letter', 'Earlier capture')
                mesh.protect_unpaired_history(db)
            self.assertEqual(len(history.search(db)), 1)
        self.assertEqual(mesh.export(unpaired, 0)[1], [])
        self.assertEqual(len(mesh.export(self.db, 0)[1]), 1)

    def test_direct_conversation_cools_down_while_another_can_interrupt(self):
        for name, message in [('Alex', 'Please review'), ('Alex', 'Update'), ('Bao', 'Could you check?')]:
            history.record(self.server, 'Mattermost', name + ': Direct Message', message, self.enabled)
        self.assertEqual(self.server.execute('SELECT decision FROM notifications ORDER BY id').fetchall(),
                         [('immediate',), ('immediate_repeat',), ('immediate',)])

    def test_occurrences_with_same_title_and_time_are_separate_and_explicitly_acknowledged(self):
        stamp = time.time()
        for i in range(2):
            event = dict(event=str(uuid.uuid4()), device=mesh.identity(self.server)[0], label='Server',
                         received=stamp, app='Calendar', title='Standup', body='Starts in 15 minutes',
                         occurrence_key=agents.digest(str(i)))
            with self.db:
                mesh.ingest(self.db, [dict(kind='event', operation=str(uuid.uuid4()), payload=event)])
        items = [row[0] for row in self.db.execute('SELECT id FROM notifications ORDER BY id')]
        self.assertEqual(len(items), 2)
        self.db.execute("UPDATE notifications SET category='meeting'")
        mesh.dismiss(self.db, items[0], explicit=False)
        mesh.dismiss(self.db, items[1])
        dismissals = [item['payload'] for item in mesh.export(self.db, 0)[1] if item['kind'] == 'dismiss']
        self.assertNotIn('explicit_reminder', dismissals[0])
        self.assertTrue(dismissals[1]['explicit_reminder'])
        self.assertNotEqual(dismissals[0]['events'], dismissals[1]['events'])

    def test_offline_agent_delivery_is_local_then_authoritative(self):
        ident = history.record(self.db, 'wezterm', 'Question: choose', '', self.replica)
        self.assertEqual(self.db.execute(f'SELECT decision FROM notifications WHERE {history.ACTIVE}').fetchall(),
                         [('immediate_local',)])
        self.assertEqual(history.search(self.db, details=True)[0][0], ident)
        outgoing = mesh.export(self.db, 0)[1]
        self.assertEqual([item['kind'] for item in outgoing], ['event'])
        with self.server:
            mesh.ingest(self.server, outgoing)
        row = self.server.execute('SELECT id,app,title,body,received FROM notifications').fetchone()
        self.assertTrue(routing.route(self.server, *row, self.enabled))
        with self.db:
            mesh.ingest(self.db, mesh.export(self.server, 0)[1])
        self.assertEqual(self.db.execute(f'SELECT id,decision,category,severity FROM notifications WHERE {history.ACTIVE}').fetchall(),
                         [(ident, 'immediate', 'agent', 'attention')])
        mesh.dismiss(self.db, ident)
        with self.server:
            mesh.ingest(self.server, mesh.export(self.db, 0)[1])
        self.assertEqual(self.server.execute(f'SELECT count(*) FROM notifications WHERE {history.ACTIVE}').fetchone()[0], 0)

    def test_answered_before_sync_does_not_reappear(self):
        ident = history.record(self.db, 'wezterm', 'Question: choose', '', self.replica)
        mesh.dismiss(self.db, ident)
        with self.server:
            mesh.ingest(self.server, mesh.export(self.db, 0)[1])
        self.assertEqual(self.server.execute('SELECT attention_dismissed FROM notifications').fetchall(), [(1,)])

    def test_late_shared_prompt_is_searchable_without_a_stale_modal(self):
        stamp = time.time() - 100
        fields = ('Codex', 'Approval requested', 'Select target')
        ident, _ = mesh.capture(self.server, *fields, received=stamp)
        self.assertTrue(routing.route(self.server, ident, *fields, stamp, self.enabled))
        self.assertEqual(history.search(self.server, details=True)[0][5], 'immediate_delayed')

    def test_simultaneous_waits_remain_distinct_but_retries_merge(self):
        for request in ['task-1', 'task-2', 'task-1']:
            agents.record_request(self.server, self.enabled, 'claude', 'approval', 'session', request)
        self.assertEqual(self.server.execute(f'SELECT count(*) FROM notifications WHERE {history.ACTIVE}').fetchone()[0], 2)
        self.assertEqual(self.server.execute("SELECT count(*) FROM mesh_operations WHERE kind='decision'").fetchone()[0], 2)
        self.assertEqual(self.server.execute('SELECT DISTINCT severity FROM notifications').fetchall(), [('attention',)])

    def test_hook_writes_only_sanitized_locators_and_no_output(self):
        data = {'hook_event_name': 'Notification', 'notification_type': 'permission_prompt',
                'session_id': 'private-session', 'message': 'sensitive command',
                'tool_input': {'key': 'private secret'}, 'cwd': '/private/parent/fixture'}
        with patch.object(decision, 'config', return_value=self.replica), \
             patch.object(history, 'DATABASE', self.root/'laptop'), \
             patch.dict(os.environ, {'TMUX_PANE': '%12', 'GROK_HOOK_EVENT': ''}), \
             patch('sys.stdout', new_callable=io.StringIO) as stdout:
            for item in (data, {**data, 'notification_type': 'idle_prompt'}, {}, []):
                agents.hook('claude', io.BytesIO(json.dumps(item).encode()))
            agents.hook('claude', io.BytesIO(b'x' * (agents.MAX_HOOK + 1)))
            self.assertEqual(stdout.getvalue(), '')
        self.assertEqual(self.db.execute('SELECT app,category FROM notifications').fetchall(), [('Claude Code', 'agent')])
        exported = json.dumps(mesh.export(self.db, 0)[1])
        self.assertIn('fixture', exported)
        self.assertIn('tmux %12', exported)
        for sensitive in ['private', 'sensitive command', 'tool_input', 'parent']:
            self.assertNotIn(sensitive, exported)

    def test_hook_formats_and_non_events(self):
        samples = [
            ('claude', {'hook_event_name': 'Notification', 'notification_type': 'agent_needs_input'}, 'question'),
            ('grok', {'hookEventName': 'notification', 'notificationType': 'permission_prompt'}, 'approval'),
            ('grok', {'hookEventName': 'notification', 'notificationType': 'task_complete'}, None),
            ('claude', {'hook_event_name': 'Notification', 'notification_type': 'idle_prompt'}, None),
            ('opencode', {'hook_event_name': 'question.asked'}, 'question'),
            ('opencode', {'hook_event_name': 'permission.asked'}, 'approval'),
            ('opencode', {'hook_event_name': 'permission.replied'}, None),
            ('cursor', {'hook_event_name': 'afterAgentResponse', 'text': 'All checks passed.'}, None),
            ('cursor', {'hook_event_name': 'afterAgentResponse', 'text': 'Which target should I use?'}, 'question'),
            ('cursor', {'hook_event_name': 'afterAgentResponse', 'text': 'I need your approval to continue.'}, 'question'),
            ('cursor', {'hook_event_name': 'afterAgentResponse', 'text': 'Anything else?'}, None),
        ]
        for client, event, expected in samples:
            with self.subTest(client=client, event=event):
                self.assertEqual(agents.event_kind(client, event), expected)

    def test_codex_restart_resolution_and_new_wait(self):
        thread = str(uuid.uuid4())
        status = {'type': 'active', 'activeFlags': ['waitingOnApproval']}
        tracker = codex_status.Tracker(self.db, self.replica)
        tracker.update(thread, status, 'Example')
        tracker.flush()
        self.assertFalse(history.search(self.db))
        with patch('stillwatch.codex_status.time.time', return_value=time.time()+3):
            tracker.flush()
        self.assertEqual(len(history.search(self.db)), 1)
        tracker = codex_status.Tracker(self.db, self.replica)
        tracker.update(thread, status)
        tracker.flush()
        self.assertEqual(len(history.search(self.db)), 1)
        tracker.update(thread, {'type': 'active', 'activeFlags': []})
        self.assertEqual(self.db.execute('SELECT attention_dismissed FROM notifications').fetchall(), [(1,)])
        tracker.update(thread, status)
        with patch('stillwatch.codex_status.time.time', return_value=time.time()+4):
            tracker.flush()
        self.assertEqual(len(history.search(self.db)), 2)
        tracker.reconcile([])
        self.assertFalse(self.db.execute(f'SELECT id FROM notifications WHERE {history.ACTIVE}').fetchall())
        self.assertNotIn(thread, json.dumps(mesh.export(self.db, 0)[1]))

    def test_codex_does_not_duplicate_native_prompts_or_merge_other_threads(self):
        status = {'type': 'active', 'activeFlags': ['waitingOnUserInput']}
        tracker = codex_status.Tracker(self.db, self.replica)
        tracker.update('first', status)
        tracker.update('second', status)
        history.record(self.db, 'wezterm', 'Question: choose', '', self.replica)
        with patch('stillwatch.codex_status.time.time', return_value=time.time()+3):
            tracker.flush()
        self.assertEqual(len(history.search(self.db)), 2)
        tracker.update('first', {'type': 'idle'})
        self.assertEqual(self.db.execute("SELECT attention_dismissed FROM notifications WHERE app='wezterm'").fetchone()[0], 0)

    def test_codex_metadata_client_is_read_only(self):
        class EndOfTest(Exception):
            pass
        class Socket:
            def __init__(self):
                self.calls = []
                self.replies = []
            def send(self, payload):
                request = json.loads(payload)
                self.calls.append(request)
                if 'id' not in request:
                    return
                result = {'initialize': {}, 'thread/loaded/list': {'data': ['fixture']},
                          'thread/read': {'thread': {'status': {'type': 'idle'}, 'preview': 'private'}}}
                self.replies.append(json.dumps({'id': request['id'], 'result': result[request['method']]}))
            def recv(self, timeout):
                if self.replies:
                    return self.replies.pop(0)
                raise EndOfTest
        socket = Socket()
        ready = threading.Event()
        with self.assertRaises(EndOfTest):
            codex_status.listen(socket, codex_status.Tracker(self.db, self.replica), ready)
        self.assertTrue(ready.is_set())
        self.assertEqual([r['method'] for r in socket.calls], ['initialize', 'initialized', 'thread/loaded/list', 'thread/read'])
        self.assertFalse(socket.calls[-1]['params']['includeTurns'])
        self.assertFalse(history.search(self.db))


class SetupTests(unittest.TestCase):
    def test_passive_hooks_merge_and_remove_without_changing_existing_settings(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(Path, 'home', return_value=Path(directory)), \
             patch.object(integrations, 'CONFIG_HOME', Path(directory)/'.config'):
            for client in ['claude', 'grok', 'cursor', 'opencode']:
                with self.subTest(client=client):
                    path = integrations.destination(client)
                    original = {'preferences': 42, 'hooks': {'SessionStart': [{'other': 'command'}]}}
                    if client == 'cursor':
                        original['version'] = 1
                    if client != 'opencode':
                        path.parent.mkdir(parents=True, exist_ok=True)
                        path.write_text(json.dumps(original))
                    self.assertTrue(integrations.configure(client, 'install'))
                    after = path.read_bytes()
                    self.assertTrue(integrations.configure(client, 'install'))
                    self.assertEqual(path.read_bytes(), after)
                    self.assertTrue(integrations.configure(client, 'status'))
                    self.assertFalse(integrations.configure(client, 'remove'))
                    if client == 'opencode':
                        self.assertFalse(path.exists())
                    else:
                        self.assertEqual(json.loads(path.read_text()), original)

    def test_older_claude_setup_gains_the_dialog_hook_once(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(Path, 'home', return_value=Path(directory)):
            path = integrations.destination('claude')
            path.parent.mkdir()
            event, entry = integrations.hook_entries('claude')[0]
            path.write_text(json.dumps({'hooks': {event: [entry]}}))
            self.assertFalse(integrations.configure('claude', 'status'))
            self.assertTrue(integrations.configure('claude', 'install'))
            hooks = json.loads(path.read_text())['hooks']
            self.assertEqual(hooks[event], [entry])
            self.assertTrue(hooks['PermissionRequest'][0]['hooks'][0]['async'])

    def test_foreign_opencode_plugin_and_symlinks_are_preserved(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            other = root/'existing'
            other.write_text('not owned')
            link = root/'hook'
            link.symlink_to(other)
            for client, path in [('opencode', other), ('claude', link)]:
                for action in ('install', 'remove'):
                    with patch.object(integrations, 'destination', return_value=path), self.assertRaises(ValueError):
                        integrations.configure(client, action)
            self.assertEqual(other.read_text(), 'not owned')

    def test_gate_repair_respects_other_extensions_and_allows_apps_to_post(self):
        state = {('org.gnome.shell', 'enabled-extensions'): "['example', 'stillwatch@difflabai']",
                 ('org.gnome.shell', 'disabled-extensions'): "['stillwatch@difflabai', 'another']",
                 ('org.gnome.settings-daemon.plugins.media-keys', 'custom-keybindings'): "['/custom/']"}
        with patch.object(install, 'Settings') as cls:
            cls.return_value.get.side_effect = lambda schema, key: state[(schema, key)]
            cls.return_value.set.side_effect = lambda schema, key, value, scope: state.update({(schema, key): value})
            install.enable_presentation()
            install.enable_presentation()
        self.assertEqual(state['org.gnome.shell', 'disabled-extensions'], "['another']")
        self.assertEqual(state['org.gnome.shell', 'enabled-extensions'], "['example', 'stillwatch@difflabai']")
        self.assertEqual(state['org.gnome.desktop.notifications', 'show-banners'], 'true')
        shortcuts = state['org.gnome.settings-daemon.plugins.media-keys', 'custom-keybindings']
        self.assertIn('/custom/', shortcuts)
        self.assertEqual(shortcuts.count('stillwatch/'), 1)

    def test_repair_rebases_undo_on_later_user_edits(self):
        with tempfile.TemporaryDirectory() as directory:
            ledger = Path(directory)/'ledger'
            ledger.write_text(json.dumps([dict(schema='example', key='items', before='old', after='managed', scope='ai')]))
            settings = Settings(ledger)
            with patch.object(settings, 'get', side_effect=['custom', 'repaired', 'repaired']), \
                 patch('stillwatch.settings.subprocess.run') as run:
                settings.set('example', 'items', 'repaired', 'ai')
                settings.restore('ai')
                run.assert_called_with(['gsettings', 'set', 'example', 'items', 'custom'], check=True)
