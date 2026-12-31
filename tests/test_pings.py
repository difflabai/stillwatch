import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch
import uuid

from stillwatch import agents, history, integrations, mesh, routing


class Pings(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.server = self.device('Pop!_OS')
        self.laptop = self.device('Laptop')
        self.server_policy = {'enabled': True}
        self.laptop_policy = {'present_attention': True}
        for db in (self.laptop, self.server):
            with db:
                mesh.set_authority(db, mesh.identity(self.server)[0])

    def device(self, label):
        with patch.object(history, 'DATABASE', self.root / label):
            db = history.connect()
        self.addCleanup(db.close)
        with db:
            mesh.identity(db, label)
        return db

    def transfer(self, src, dst):
        with dst:
            mesh.ingest(dst, mesh.export(src, 0)[1])

    def test_each_agent_on_server_interrupts_laptop_once_and_accepts_dismissal(self):
        with patch.dict(os.environ, {'TMUX_PANE': '%33'}), patch('os.getcwd', return_value='/private/Example'):
            for client in agents.SOURCES:
                receipt = agents.ping(self.server, self.server_policy, client, 'decision', session='private-123')
                self.assertEqual(receipt, agents.ping(self.server, self.server_policy, client, 'decision',
                                                      session='private-123'))
                self.assertEqual(str(uuid.UUID(receipt)), receipt)
        self.transfer(self.server, self.laptop)
        self.transfer(self.server, self.laptop)
        cards = history.active_cards(self.laptop)
        self.assertEqual({card[1] for card in cards}, set(agents.SOURCES.values()))
        self.assertEqual(len(cards), len(agents.SOURCES))
        self.assertNotIn('private', json.dumps(mesh.export(self.server, 0)[1]))
        self.assertEqual(self.laptop.execute('SELECT count(scope) FROM agent_requests').fetchone(), (0,))
        for ident, app, title, body, severity in cards:
            self.assertEqual((title, severity), ('Decision needed', 'attention'))
            self.assertIn('Pop!_OS · Example · tmux %33', body)
            mesh.dismiss(self.laptop, ident)
        self.transfer(self.laptop, self.server)
        self.assertFalse(history.active_cards(self.server))

    def test_distinct_waits_and_safe_resolution_on_origin(self):
        receipts = [agents.ping(self.server, self.server_policy, 'codex', reason, session=session)
                    for reason, session in [('approval','one'), ('question','one'), ('approval','two')]]
        self.assertEqual(len(set(receipts)), 3)
        self.transfer(self.server, self.laptop)
        self.assertFalse(agents.resolve(self.laptop, receipts[0]))
        self.assertFalse(agents.resolve(self.server, 'unknown'))
        self.assertTrue(agents.resolve(self.server, receipts[0]))
        self.assertTrue(agents.resolve(self.server, receipts[0]))
        self.transfer(self.server, self.laptop)
        self.assertEqual(len(history.active_cards(self.laptop)), 2)
        self.assertNotIn(agents.ping(self.server, self.server_policy, 'codex', 'approval', session='one'), receipts)
        self.assertEqual(len(history.active_cards(self.server)), 3)

    def test_explicit_pings_never_clear_a_native_or_hook_request(self):
        history.record(self.server, 'wezterm', 'Question: select', '', self.server_policy)
        agents.record_request(self.server, self.server_policy, 'claude', 'question', 'session', 'request')
        for event, in self.server.execute('SELECT event FROM mesh_events'):
            self.assertFalse(agents.resolve(self.server, event))
        self.transfer(self.server, self.laptop)
        self.assertEqual(history.active_cards(self.laptop)[0][1], 'wezterm · Pop!_OS')
        self.assertEqual(history.active_cards(self.laptop)[1][1], 'Claude Code')

    def test_wait_persists_through_offline_exchange_but_resolution_wins(self):
        with patch('time.time', return_value=time.time() - 3600):
            first = agents.ping(self.laptop, self.laptop_policy, 'claude', 'manual')
            second = agents.ping(self.laptop, self.laptop_policy, 'opencode', 'sign-in')
            agents.resolve(self.laptop, second)
        self.transfer(self.laptop, self.server)
        pending = self.server.execute('SELECT id,app,title,body,received FROM notifications '
                                      'WHERE attention_dismissed=0').fetchall()
        self.assertEqual(len(pending), 1)
        self.assertTrue(routing.route(self.server, *pending[0], self.server_policy))
        self.assertEqual(len(history.active_cards(self.server)), 1)
        self.transfer(self.server, self.laptop)
        self.assertEqual(len(history.active_cards(self.laptop)), 1)
        self.assertTrue(agents.resolve(self.laptop, first))
        self.transfer(self.laptop, self.server)
        self.assertFalse(history.active_cards(self.server))

    def test_disabled_rule_or_exclusion_never_queues_or_uploads_a_ping(self):
        for policy in [{}, {'enabled': True, 'attention_rules': []},
                       {'present_attention': True, 'excluded_apps': ['co*']}]:
            self.assertIsNone(agents.ping(self.laptop, policy, 'codex', 'question'))
        self.assertFalse(mesh.export(self.laptop, 0)[1])
        agents.ping(self.laptop, self.laptop_policy, 'codex', 'question')
        self.transfer(self.laptop, self.server)
        row = self.server.execute('SELECT id,app,title,body,received FROM notifications').fetchone()
        self.assertTrue(routing.route(self.server, *row, {'enabled': True, 'attention_rules': []}))
        self.assertEqual(self.server.execute('SELECT decision FROM notifications').fetchone(), ('excluded',))

    def test_long_backlog_never_replays_resolved_requests_even_on_first_page(self):
        ticket = agents.ping(self.server, self.server_policy, 'codex', 'manual')
        native = history.record(self.server, 'wezterm', 'Question: choose now', '', self.server_policy)
        active = agents.ping(self.server, self.server_policy, 'grok', 'approval')
        with self.server:
            for i in range(75):
                mesh.capture(self.server, 'Files', f'Finished {i}', '')
        agents.resolve(self.server, ticket)
        mesh.dismiss(self.server, native)
        cursor = 0
        for page in range(2):
            cursor, items = mesh.export(self.server, cursor)
            self.assertTrue(items)
            if not page:
                self.assertFalse(any(item['kind'] == 'dismiss' for item in items))
            with self.laptop:
                mesh.ingest(self.laptop, items)
            cards = history.active_cards(self.laptop)
            self.assertEqual([row[1] for row in cards], ['Grok Build'])
            self.assertEqual(self.laptop.execute('SELECT notification FROM mesh_events WHERE event=?',
                                                (active,)).fetchone(), (cards[0][0],))

    def test_split_capture_and_decision_with_late_resolution(self):
        ticket = agents.ping(self.server, self.server_policy, 'codex', 'decision')
        cursor, first = mesh.export(self.server, 0, limit=1)
        with self.laptop:
            mesh.ingest(self.laptop, first)
        agents.resolve(self.server, ticket)
        _, second = mesh.export(self.server, cursor, limit=1)
        self.assertTrue(second[0]['agent_handled'])
        with self.laptop:
            mesh.ingest(self.laptop, second)
        self.assertFalse(history.active_cards(self.laptop))
        self.assertEqual(self.laptop.execute('SELECT attention_dismissed FROM notifications').fetchone(), (1,))
        second[0]['agent_handled'] = 'yes'
        with self.assertRaises(ValueError):
            mesh.ingest(self.laptop, second)

    def test_rejected_bad_flag_and_no_stale_tracking_after_prune(self):
        agents.ping(self.server, self.server_policy, 'codex', 'test')
        self.assertEqual(history.active_cards(self.server)[0][2], 'Stillwatch delivery test')
        event = mesh.export(self.server, 0)[1][0]
        event['payload']['agent_wait'] = 'true'
        with self.assertRaises(ValueError):
            mesh.ingest(self.laptop, [event])
        with self.server:
            self.server.execute('DELETE FROM notifications')
            mesh.prune(self.server)
        self.assertFalse(self.server.execute('SELECT * FROM agent_requests').fetchall())

    def test_agent_desktop_messages_are_scoped_to_explicit_waits(self):
        for app, text in [('ChatGPT','I need your approval to continue.'),
                          ('Grok Bot','Waiting for you to sign in'),
                          ('Claude Code','Claude needs your permission to run a tool'),
                          ('Cursor','Please confirm your choice.')]:
            self.assertEqual(routing.priority(app, 'Project', text, {}), 'agent')
            self.assertIsNone(routing.priority('Brave', 'Project', text, {}))
        for text in ['No one is waiting for you.', 'Finished waiting for a job.',
                     'We can proceed.', 'The build is waiting for a worker.']:
            self.assertIsNone(routing.priority('ChatGPT', 'Project', text, {}))


class Guidance(unittest.TestCase):
    def test_codex_upgrades_the_wait_instructions_to_one_question(self):
        # The previously shipped --wait block is still current for other clients.
        old = integrations.guidance_text('claude').replace('ping claude ', 'ping codex ')
        with tempfile.TemporaryDirectory() as tmp, \
                patch.object(integrations, 'guidance_path', return_value=Path(tmp) / 'AGENTS.md') as path:
            rules = path.return_value
            rules.write_text('Before.\n' + old + 'After.\n')
            self.assertTrue(integrations.guidance_outdated('codex'))
            self.assertTrue(integrations.guidance('codex', 'install'))
            self.assertFalse(integrations.guidance_outdated('codex'))
            updated = rules.read_text()
            self.assertEqual(updated, 'Before.\n' + integrations.guidance_text('codex') + 'After.\n')
            self.assertIn('request_user_input_async', updated)
            self.assertIn('confirm the choice in chat', updated)
            self.assertIn('No reply, receipt or dismissal ever grants approval', updated)
            self.assertTrue(integrations.guidance('codex', 'install'))
            self.assertEqual(rules.read_text(), updated)
        for client in agents.CLIENTS.keys() - {'codex'}:
            self.assertNotIn('request_user_input_async', integrations.guidance_text(client))

    def test_opt_in_guidance_round_trip_and_idempotence(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(Path, 'home', return_value=Path(tmp)), \
             patch.object(integrations, 'CONFIG_HOME', Path(tmp)/'.config'), \
             patch.dict(os.environ, {'CODEX_HOME': str(Path(tmp)/'.codex')}):
            for client in agents.CLIENTS:
                path = integrations.guidance_path(client)
                original = b'Existing instructions\r\nKeep me.'
                if client != 'cursor':
                    path.parent.mkdir(exist_ok=True, parents=True)
                    path.write_bytes(original)
                    path.chmod(0o640)
                self.assertTrue(integrations.guidance(client, 'install'))
                self.assertTrue(integrations.guidance(client, 'install'))
                self.assertEqual(path.read_text().count('BEGIN STILLWATCH AGENT PINGS'), 1)
                self.assertIn(f'ping {client} REASON', path.read_text())
                self.assertTrue(integrations.guidance(client, 'status'))
                self.assertFalse(integrations.guidance(client, 'remove'))
                if client == 'cursor':
                    self.assertFalse(path.exists())
                else:
                    self.assertEqual(path.read_bytes(), original)
                    self.assertEqual(path.stat().st_mode & 0o777, 0o640)

    def test_guidance_preserves_edits_and_refuses_foreign_cursor_rule(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(Path, 'home', return_value=Path(tmp)):
            path = integrations.guidance_path('cursor')
            path.parent.mkdir(parents=True)
            path.write_text('Custom preferences')
            with self.assertRaises(ValueError):
                integrations.guidance('cursor', 'install')
            self.assertFalse(integrations.guidance('cursor', 'remove'))
            self.assertEqual(path.read_text(), 'Custom preferences')
