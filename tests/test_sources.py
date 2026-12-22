import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import uuid

from stillwatch import agents, claude_status, decision, history, install, mesh, sync

POLICY = {'present_attention': True, 'enabled': False}


class SourceTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.laptop, self.box = self.open('laptop'), self.open('box')
        with self.laptop as db:
            mesh.set_authority(db, str(uuid.uuid4()))
        self.device = mesh.identity(self.box)[0]
        self.other = str(uuid.uuid4())
        mesh.capture(self.laptop, 'Mattermost', 'Private', 'private history', received=1000)
        self.laptop.commit()
        with patch.object(sync, 'PAIRING', self.root/'pairing.json'), \
             patch.object(install, 'MANIFEST', self.root), \
             patch.object(history, 'DATABASE', self.root/'laptop'), \
             patch('subprocess.run'), patch('sys.stdout', new_callable=io.StringIO):
            sync.add_source('box', invoke=self.transport)
            self.peer = sync.peers()[0]
        self.sent = []

    def open(self, name):
        with patch.object(history, 'DATABASE', self.root/name):
            db = history.connect()
        mesh.identity(db, name.title())
        db.commit()
        self.addCleanup(db.close)
        return db

    def transport(self, payload):
        self.sent = json.loads(payload)['operations']
        return json.dumps({**mesh.exchange(self.box, json.loads(payload)), 'agent_source': True}).encode()

    def collect(self):
        return sync.collect(self.laptop, self.peer, POLICY, invoke=self.transport)

    def cards(self, db):
        return db.execute("SELECT id FROM notifications WHERE decision='immediate_local' "
                          'AND attention_dismissed=0').fetchall()

    def test_prompt_is_shown_at_once_and_nothing_else_is_ever_sent_back(self):
        agents.record_request(self.box, POLICY, 'claude', 'approval', 'session', 'request')
        private = mesh.capture(self.laptop, 'Mattermost', 'Private', 'private message')[0]
        self.collect()
        self.assertEqual(len(self.cards(self.laptop)), 1)
        self.assertEqual(self.sent, [])
        mesh.dismiss(self.laptop, private)
        self.collect()
        self.assertEqual(self.sent, [])
        mesh.dismiss(self.laptop, self.cards(self.laptop)[0][0])
        self.collect()
        self.assertEqual([item['kind'] for item in self.sent], ['dismiss'])
        self.assertEqual(self.box.execute('SELECT app,attention_dismissed FROM notifications').fetchall(),
                         [('Claude Code', 1)])
        self.assertNotIn('private', json.dumps(self.box.execute('SELECT payload FROM mesh_operations').fetchall()))

    def test_mixed_dismissal_is_trimmed_and_answer_returns(self):
        event = agents.ping(self.box, POLICY, 'claude', 'question', session='s', action='Pick one', reply=True)
        self.collect()
        mesh.operation(self.laptop, 'dismiss', {'events': [self.other, event], 'response': {
            'event': event, 'choice': 'done', 'option': None, 'at': 5}})
        self.collect()
        self.assertEqual(self.sent[0]['payload']['events'], [event])
        self.assertEqual(json.loads(self.box.execute('SELECT answer FROM agent_requests').fetchone()[0])['choice'], 'done')

    def test_prompt_answered_at_the_source_closes_the_card(self):
        ident = agents.record_request(self.box, POLICY, 'claude', 'approval', 'session', 'request')
        self.collect()
        mesh.dismiss(self.box, ident)
        self.collect()
        self.assertFalse(self.cards(self.laptop))

    def test_source_cannot_speak_for_or_dismiss_anything_else(self):
        victim = mesh.capture(self.laptop, 'Mattermost', 'Private', 'keep me')[0]
        event = self.laptop.execute('SELECT event FROM mesh_events WHERE notification=?', (victim,)).fetchone()[0]
        good = {'event': str(uuid.uuid4()), 'device': self.device, 'label': 'Box', 'received': 1000,
                'app': 'Claude Code', 'title': 'Approval requested', 'body': 'Box', 'agent_wait': True}
        decision_ = {'event': event, 'decision': 'quiet', 'probability': None, 'category': 'other',
                     'severity': 'attention', 'issue_key': '0' * 64}
        items = [{'operation': str(uuid.uuid4()), 'kind': kind, 'payload': payload} for kind, payload in (
            ('event', {**good, 'event': str(uuid.uuid4()), 'device': self.other}),
            ('event', {**good, 'event': str(uuid.uuid4()), 'app': 'Mattermost'}),
            ('event', {**good, 'event': str(uuid.uuid4()), 'agent_wait': False}),
            ('event', {**good, 'event': event}),
            ('decision', decision_), ('dismiss', {'events': [event]}), ('event', good))]
        kept = mesh.from_source(self.laptop, items, self.device)
        self.assertEqual([item['payload'] for item in kept], [good])

    def test_changed_device_stops_the_exchange(self):
        self.peer['source'] = self.other
        with self.assertRaises(RuntimeError):
            self.collect()

    def test_exchange_settles_answered_prompts_without_a_recorder(self):
        request = json.dumps({'version': 1, 'after': 0, 'sent': 0, 'operations': []}).encode()
        with patch.object(history, 'DATABASE', self.root/'box'), \
             patch.object(decision, 'config', return_value={**POLICY, 'agent_source': True}), \
             patch.object(claude_status, 'withdraw') as withdraw, \
             patch('sys.stdin') as stdin, patch('sys.stdout', new_callable=io.StringIO) as stdout:
            stdin.buffer = io.BytesIO(request)
            sync.exchange()
        withdraw.assert_called_once()
        self.assertTrue(json.loads(stdout.getvalue())['agent_source'])

    def test_source_install_changes_no_services_or_desktop_settings(self):
        home = self.root/'home'
        paths = {name: home/name for name in install.locations()}
        with patch.object(install, 'locations', return_value=paths), \
             patch.object(install, 'MANIFEST', self.root/'manifest.json'), \
             patch.object(install, 'CONFIG_DIR', home/'config'), \
             patch.object(install, 'config', return_value={}), patch.object(install.os, 'getuid', return_value=1000), \
             patch.object(history, 'DATABASE', self.root/'fresh'), \
             patch.object(install.subprocess, 'run') as run, patch.object(install, 'Settings') as settings, \
             patch('sys.stdout', new_callable=io.StringIO):
            install.install(agent_source='Box')
        run.assert_not_called()
        settings.assert_not_called()
        self.assertEqual({p.name for p in home.iterdir()}, {'launcher', 'application', 'config'})
        self.assertTrue(json.loads((home/'config/config.json').read_text())['agent_source'])


if __name__ == '__main__':
    unittest.main()
