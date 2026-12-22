import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from stillwatch import agent_cards, agents, claude_status, decision, history, mesh


class ClaudeWaits(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        (self.root/'claude/sessions').mkdir(parents=True)
        for patcher in (
            patch.object(history, 'DATABASE', self.root/'laptop'),
            patch.object(decision, 'config', return_value={'present_attention': True, 'enabled': False}),
            patch.dict(os.environ, {'CLAUDE_CONFIG_DIR': str(self.root/'claude'), 'TMUX_PANE': '%4',
                                    'GROK_HOOK_EVENT': ''}),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.db = history.connect()
        self.addCleanup(self.db.close)
        with self.db:
            mesh.set_authority(self.db, mesh.identity(self.db)[0])
            claude_status.initialize(self.db)
        self.path = self.root/f'claude/sessions/{os.getpid()}.json'
        self.start = Path('/proc/self/stat').read_text().rsplit(')', 1)[1].split()[19]
        self.session('waiting', 1000)

    def session(self, status, since, **extra):
        self.path.write_text(json.dumps({'pid': os.getpid(), 'procStart': self.start, 'sessionId': 'private-id',
                                         'status': status, 'statusUpdatedAt': since, **extra}))

    def prompt(self, session='private-id'):
        event = {'hook_event_name': 'Notification', 'notification_type': 'permission_prompt',
                 'session_id': session, 'message': 'Claude needs your permission', 'cwd': '/tmp/fixture'}
        agents.hook('claude', io.BytesIO(json.dumps(event).encode()))

    def dialog(self, tool='Bash'):
        event = {'hook_event_name': 'PermissionRequest', 'tool_name': tool, 'session_id': 'private-id',
                 'tool_input': {'command': 'private command'}, 'cwd': '/tmp/fixture'}
        agents.hook('claude', io.BytesIO(json.dumps(event).encode()))

    def cards(self):
        return self.db.execute('SELECT count(*) FROM notifications WHERE attention_dismissed=0').fetchone()[0]

    def dismissals(self):
        return self.db.execute("SELECT count(*) FROM mesh_operations WHERE kind='dismiss'").fetchone()[0]

    def test_card_lasts_exactly_as_long_as_the_wait(self):
        self.prompt()
        self.prompt()
        claude_status.withdraw(self.db)
        self.assertEqual((self.cards(), self.dismissals()), (1, 0))
        self.session('busy', 2000)
        claude_status.withdraw(self.db)
        claude_status.withdraw(self.db)
        self.assertEqual((self.cards(), self.dismissals()), (0, 1))

    def test_next_prompt_with_the_same_message_opens_a_new_card(self):
        self.prompt()
        self.session('waiting', 3000)  # Answered and asked again between polls.
        self.prompt()
        self.assertEqual(self.cards(), 2)
        claude_status.withdraw(self.db)
        self.assertEqual(self.cards(), 1)

    def test_dialog_opens_the_card_and_its_late_notification_adds_nothing(self):
        for tool, title in (('Bash', 'approval'), ('AskUserQuestion', 'question'), ('ExitPlanMode', 'decision')):
            with self.subTest(tool=tool):
                self.session('waiting', 7000 + len(tool))
                claude_status.withdraw(self.db)
                self.dialog(tool)
                self.prompt()
                self.assertEqual(self.cards(), 1)
                self.assertEqual(self.db.execute('SELECT title FROM notifications ORDER BY id DESC').fetchone()[0],
                                 agents.KINDS[title])
        self.assertNotIn('private command', json.dumps(mesh.export(self.db, 0)[1]))

    def ask(self, questions):
        event = {'hook_event_name': 'PermissionRequest', 'tool_name': 'AskUserQuestion', 'session_id': 'private-id',
                 'tool_input': {'questions': questions}, 'cwd': '/tmp/fixture'}
        agents.hook('claude', io.BytesIO(json.dumps(event).encode()))
        return self.db.execute('SELECT max(id) FROM notifications').fetchone()[0]

    def test_question_shows_here_and_is_never_shared(self):
        ident = self.ask([{'question': 'Which\nfruit?', 'options': [{'label': 'Mango'}, {'label': 'Pear'}]},
                          {'question': 'Second one?', 'options': []}])
        card = agent_cards.read(self.db, ident).card()
        self.assertEqual((card['title'], card['agent']['choices'], card['agent']['bare']),
                         ('Which fruit? (+1 more)', ['Mango', 'Pear'], True))
        shared = json.dumps(mesh.export(self.db, 0)[1])
        self.assertNotIn('fruit', shared)
        self.assertNotIn('Mango', shared)
        self.assertNotIn('fruit', str(self.db.execute('SELECT * FROM notifications').fetchall()))
        self.session('busy', 2000)  # Answered.
        claude_status.withdraw(self.db)
        self.assertFalse(self.db.execute('SELECT * FROM local_questions').fetchall())
        self.assertEqual(agent_cards.read(self.db, ident).asked, '')

    def test_question_goes_with_a_removed_card(self):
        self.ask([{'question': 'Which fruit?'}])
        self.assertEqual(self.db.execute('SELECT count(*) FROM local_questions').fetchone()[0], 1)
        with self.db:
            self.db.execute('DELETE FROM notifications')
        self.assertEqual(self.db.execute('SELECT count(*) FROM local_questions').fetchone()[0], 0)

    def test_odd_questions_still_open_a_plain_card(self):
        for index, questions in enumerate((None, [], ['x'], [{}], [{'question': 7}], [{'question': ' \n'}])):
            self.session('waiting', 9000 + index)
            self.assertEqual(agent_cards.read(self.db, self.ask(questions)).asked, '', questions)
        self.session('waiting', 9900)
        request = agent_cards.read(self.db, self.ask([{'question': 'a' * 999, 'options': [3, {'label': 'b' * 99}, {}]}]))
        self.assertEqual((len(request.asked), len(request.choices), len(request.choices[0])), (360, 1, 60))

    def test_only_questions_are_kept(self):
        self.dialog()
        self.assertFalse(self.db.execute('SELECT * FROM local_questions').fetchall())

    def test_dismissed_dialog_is_not_reopened_by_its_late_notification(self):
        self.dialog()
        mesh.dismiss(self.db, self.db.execute('SELECT id FROM notifications').fetchone()[0])
        self.prompt()
        self.assertEqual(self.cards(), 0)

    def test_request_settled_without_a_dialog_stays_quiet(self):
        self.session('busy', 8000)
        self.dialog()
        self.assertEqual(self.cards(), 0)

    def test_closed_session_and_reused_process_end_the_wait(self):
        self.prompt()
        self.session('waiting', 1000, procStart='1')
        claude_status.withdraw(self.db)
        self.assertEqual(self.cards(), 0)
        self.session('waiting', 4000)
        self.prompt()
        self.path.unlink()
        claude_status.withdraw(self.db)
        self.assertEqual(self.cards(), 0)

    def test_partial_record_keeps_the_card(self):
        self.prompt()
        for partial in ('', '{"status":', '[]'):
            self.path.write_text(partial)
            claude_status.withdraw(self.db)
            self.assertEqual(self.cards(), 1)

    def test_user_dismissal_is_final_and_unmatched_requests_stay(self):
        self.prompt()
        mesh.dismiss(self.db, self.db.execute('SELECT id FROM notifications').fetchone()[0])
        self.prompt('unknown-session')
        self.session('idle', 5000)
        claude_status.withdraw(self.db)
        self.assertEqual((self.cards(), self.dismissals()), (1, 1))
        self.assertFalse(self.db.execute('SELECT * FROM claude_waits').fetchall())

    def test_session_details_stay_local(self):
        self.prompt()
        exported = json.dumps(mesh.export(self.db, 0)[1])
        self.assertIn('fixture', exported)
        for private in ('private-id', str(self.path), 'Claude needs your permission'):
            self.assertNotIn(private, exported)


if __name__ == '__main__':
    unittest.main()
