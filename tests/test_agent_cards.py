"""Fictional agent cards and the optional local task picker."""
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from stillwatch import agent_cards, agents, go_mode, history, integrations, mesh

TARGET = dict(id='a' * 20, task='Set up the watch app', position='7.0', destination='alex@studio', here=False)


class Cards(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.origin, self.laptop = self.connect('Studio'), self.connect('Laptop')
        self.policy = dict(enabled=True)

    def connect(self, label):
        with patch.object(history, 'DATABASE', self.root / label):
            db = history.connect()
        self.addCleanup(db.close)
        with db:
            mesh.identity(db, label)
        return db

    def ping(self, kind='manual', **kwargs):
        with patch.dict(os.environ, TMUX_PANE=''), patch('os.getcwd', return_value='/private/shared'):
            receipt = agents.ping(self.origin, self.policy, 'codex', kind, session='hidden-thread', **kwargs)
        with self.laptop:
            mesh.ingest(self.laptop, mesh.export(self.origin, 0)[1])
        ident, = self.laptop.execute('SELECT notification FROM mesh_events WHERE event=?', (receipt,)).fetchone()
        return ident, receipt, agent_cards.read(self.laptop, ident)

    def test_old_card_finds_the_exact_task_after_dismissal(self):
        ident, receipt, _ = self.ping()
        with self.laptop:
            self.laptop.execute('UPDATE notifications SET body=? WHERE id=?',
                ('Studio · shared · request a1b2c3d4\nReturn to Codex to respond.', ident))
        mesh.dismiss(self.laptop, ident)
        card = agent_cards.read(self.laptop, ident)
        self.assertEqual(card.ref, agents.digest(receipt)[:32])
        item = card.card(TARGET)
        self.assertEqual(item['title'], 'Set up the watch app')
        self.assertTrue(item['agent']['canOpen'])
        self.assertIn('alex@studio', item['agent']['location'])
        self.assertIn('pane 7.0', item['agent']['location'])
        self.assertIn('Ctrl+Shift+Space', item['body'])
        self.assertIn('“Set up the watch app”', item['body'])
        for private in ('Return to Codex', receipt, card.ref, 'a1b2c3d4', 'hidden-thread', TARGET['id']):
            self.assertNotIn(private, json.dumps(item))
        self.assertEqual(len(history.search(self.laptop, 'a1b2c3d4')), 1)
        self.assertEqual(history.active_cards(self.laptop), [])

    def test_labeled_step_is_first_and_session_metadata_stays_local(self):
        step = 'Connect the watch to its dock'
        ident, receipt, card = self.ping(action=step, task='Test device setup')
        self.assertEqual(self.ping(action='Another label')[1], receipt)
        self.assertEqual(len(history.active_cards(self.origin)), 1)
        matched = card.card(TARGET)
        self.assertEqual(matched['title'], step)
        self.assertIn(TARGET['task'], matched['agent']['detail'])
        standalone = card.card()
        self.assertIn('Test device setup', standalone['body'])
        self.assertIn('Studio', standalone['app'])
        self.assertNotIn('Go Mode', standalone['body'])
        self.assertFalse(standalone['agent']['canOpen'])
        self.assertEqual(history.search(self.laptop, 'Connect the watch', details=True)[0][0], ident)
        shared = json.dumps(mesh.export(self.origin, 0)[1])
        for value in ('hidden-thread', '/private', 'alex@studio', TARGET['task'], card.ref):
            self.assertNotIn(value, shared)
        self.assertTrue(agents.resolve(self.origin, receipt))
        with self.laptop:
            mesh.ingest(self.laptop, mesh.export(self.origin, 0)[1])
        self.assertEqual(history.active_cards(self.laptop), [])

    def test_history_finds_a_dismissed_task_by_its_live_title_only_while_matched(self):
        ident, receipt, request = self.ping()
        mesh.dismiss(self.laptop, ident)
        self.ping('question')
        entries = agent_cards.read_requests(self.laptop)
        links = agent_cards.Destinations(lambda: None)
        links.targets = {request.ref: TARGET}
        for term in ('WATCH APP', 'alex@studio', 'pane 7.0'):
            self.assertEqual(history.search(self.laptop, term), [])
            matches = history.search(self.laptop, term, details=True, include=links.matching(entries, term))
            self.assertEqual([row[0] for row in matches], [ident])
        self.assertFalse(links.matching(entries, '%'))
        links.targets.clear()
        self.assertFalse(links.matching(entries, 'watch'))
        self.assertNotIn(TARGET['task'], json.dumps(mesh.export(self.laptop, 0)[1]))

    def test_non_agent_and_ambiguous_events_never_get_navigation(self):
        ident = history.record(self.origin, 'Codex', 'Input needed · Manual step',
                               'Studio · shared · request 12341234\nNext: Spoof', self.policy)
        self.assertIsNone(agent_cards.read(self.origin, ident))
        ident, _, _ = self.ping()
        with self.laptop:
            self.laptop.execute("INSERT INTO mesh_events VALUES ('other', ?, 'elsewhere','Another')", (ident,))
            self.laptop.execute("INSERT INTO agent_requests(event) VALUES ('other')")
        self.assertIsNone(agent_cards.read(self.laptop, ident))

    def test_type_specific_fallback_and_read_only_pane_hint(self):
        for reason, word in [('manual', 'steps'), ('sign-in', 'sign in'), ('question', 'question'),
                             ('decision', 'choice'), ('approval', 'allow'), ('test', 'No action')]:
            item = self.ping(reason)[2].card()
            self.assertIn(word, item['body'])
            self.assertNotIn('request ', item['body'])
            self.assertFalse(item['agent']['canOpen'])
        ident = agents.record_request(self.origin, self.policy, 'claude', 'approval', 'private',
                                      'first', '/secret/sample', '%12')
        hook = agent_cards.read(self.origin, ident)
        self.assertRegex(hook.ref, '^[a-f0-9]{32}$')
        self.assertFalse(hook.card()['agent']['canOpen'])
        self.assertIn('tmux %12', hook.card()['agent']['location'])
        self.assertIn('Claude Code', hook.card()['agent']['tag'])

    def test_reject_sensitive_or_multiline_labels_without_echo(self):
        from stillwatch.__main__ import main
        for unsafe in ('https://example.org', 'sudo anything', 'Send code 123456', 'Share password',
                       'One line\nTwo lines', 'Read /some/path', 'safe\u202eexe', 'call $(cmd)',
                       'a'*97, 'Write <b>tags</b>', 'echo x | cat', 'API_KEY=abc', 'Bearer xyz'):
            self.assertEqual(agents.public_label(unsafe), '', unsafe)
        with patch.object(history, 'DATABASE', self.root / 'Studio'), \
             patch('sys.argv', ['stillwatch', 'ping', 'codex', 'manual', '--action', 'Private code 876543']), \
             patch('sys.stderr', new_callable=io.StringIO) as errors:
            self.assertEqual(main(), 1)
        self.assertNotIn('876543', errors.getvalue())
        self.assertEqual(mesh.export(self.origin, 0)[1], [])

    def test_update_only_the_old_managed_guidance(self):
        for old in integrations.previous_guidance('codex'):
            with self.subTest(old[:400]):
                self.update_guidance(old)

    def update_guidance(self, old):
        path = self.root / 'AGENTS.md'
        original = 'Leave these instructions alone.\r\n'
        with patch.object(integrations, 'guidance_path', return_value=path):
            path.write_bytes((original + old).encode())
            self.assertTrue(integrations.guidance('codex', 'status'))
            self.assertTrue(integrations.guidance('codex', 'install'))
            self.assertTrue(integrations.guidance('codex', 'install'))
            self.assertEqual(path.read_text(newline=''), original + integrations.guidance_text('codex'))
            self.assertTrue(integrations.guidance('codex', 'status'))
            self.assertFalse(integrations.guidance('codex', 'remove'))
            self.assertEqual(path.read_bytes(), original.encode())
            path.write_bytes((original + old).encode())
            self.assertFalse(integrations.guidance('codex', 'remove'))
            self.assertEqual(path.read_bytes(), original.encode())
            edited = old.replace('When you need', 'Special instructions when you need')
            path.write_text(edited)
            with self.assertRaises(ValueError):
                integrations.guidance('codex', 'install')
            self.assertEqual(path.read_text(), edited)


class GoMode(unittest.TestCase):
    key = 'c' * 32

    def test_missing_locked_and_malformed_routing(self):
        for response in ({}, {'locked': True}, {'targets': None},
                         {'targets': {self.key: dict(TARGET, id='not a selection')}},
                         {'targets': {self.key: dict(TARGET, position='7.0\ncommand')}},
                         {'targets': {self.key: dict(TARGET, task='unsafe\nlabel')}}):
            with patch.object(go_mode, '_request', return_value=response):
                self.assertEqual(go_mode.targets([self.key]), {})
        with patch.object(go_mode, '_call', side_effect=RuntimeError):
            self.assertEqual(go_mode.targets([self.key]), {})
        with patch.object(go_mode, '_request') as lookup:
            self.assertEqual(go_mode.targets([]), {})
            lookup.assert_not_called()

    def test_request_lookup_is_batched_and_unrequested_destinations_ignored(self):
        refs = [f'{i:032x}' for i in range(51)]
        records = {r: TARGET.copy() for r in refs + [self.key]}
        with patch.object(go_mode, '_request', return_value={'targets': records}) as lookup:
            self.assertEqual(set(go_mode.targets(refs)), set(refs))
            self.assertEqual(lookup.call_count, 2)

    def test_visit_requires_revalidation_and_verified_focus(self):
        selection = dict(id=TARGET['id'], request=self.key)
        with patch.object(go_mode, 'targets', return_value={self.key: TARGET}), \
             patch.object(go_mode, '_request') as request, patch.object(go_mode, '_call') as call:
            self.assertFalse(go_mode.visit(self.key, 'd'*20))
            request.assert_not_called()
            call.assert_not_called()
        with patch.object(go_mode, 'targets', side_effect=[{self.key: TARGET}, {self.key: dict(TARGET, here=True)}]), \
             patch.object(go_mode, '_request', return_value={'ok': True}) as request, \
             patch.object(go_mode, '_call', return_value=True) as call, patch('time.sleep'):
            self.assertTrue(go_mode.visit(self.key, TARGET['id']))
            request.assert_any_call('select', **selection)
            call.assert_called_once_with('local.SmartSwap', 'Run')

    def test_refusal_or_timeout_never_leaves_a_selection_armed(self):
        for accepted in (False, True):
            with patch.object(go_mode, 'targets', return_value={self.key: TARGET}), \
                 patch.object(go_mode, '_request', return_value={'ok': True}) as request, \
                 patch.object(go_mode, '_call', return_value=accepted), \
                 patch('time.monotonic', side_effect=[0, 10]):
                self.assertFalse(go_mode.visit(self.key, TARGET['id']))
                request.assert_called_with('cancel-selection', id=TARGET['id'], request=self.key)

    def test_lost_selection_reply_cancels_only_its_own_request(self):
        with patch.object(go_mode, 'targets', return_value={self.key: TARGET}), \
             patch.object(go_mode, '_request', side_effect=[TimeoutError, {'ok': True}]) as request, \
             patch.object(go_mode, '_call') as call:
            self.assertFalse(go_mode.visit(self.key, TARGET['id']))
            request.assert_called_with('cancel-selection', id=TARGET['id'], request=self.key)
            call.assert_not_called()

    def test_late_target_cannot_reopen_a_withdrawn_card(self):
        request = agent_cards.Request(self.key, 'Codex', 'manual', 'Laptop', '', '', '', '')
        callbacks = []
        with patch.object(go_mode, 'background', side_effect=lambda work, fn: callbacks.append(fn)):
            links = agent_cards.Destinations(lambda: self.fail('unexpected refresh'))
            links.update([request])
            links.update([])
            callbacks[0]({self.key: TARGET.copy()})
            self.assertEqual(links.targets, {})
            self.assertFalse(links.card(request)['agent']['canOpen'])
