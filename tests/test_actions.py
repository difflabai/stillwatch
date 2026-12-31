"""Request details, answers and Later, with fictional requests only."""
import importlib.util
import io
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

from stillwatch import agent_cards, agents, decision, history, install, integrations, mesh

spec = importlib.util.spec_from_file_location('previous_mesh', Path(__file__).parent / 'fixtures/previous_mesh.py')
previous = importlib.util.module_from_spec(spec)
spec.loader.exec_module(previous)

DETAILS = dict(detail='New pull requests get no review until it is on: 2 of 3 are "waiting".',
               steps=['Open Settings > Automations', 'Switch on "Review" (50% & up)'],
               link='https://example.com/automations/12')
POLICY = {'enabled': True}


class Base(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.origin, self.laptop = self.connect('Studio'), self.connect('Laptop')
        for patcher in (patch.dict(os.environ, TMUX_PANE='', GROK_HOOK_EVENT='', CLAUDE_CONFIG_DIR=str(self.root)),
                        patch.object(history, 'DATABASE', self.root / 'Studio'),
                        patch.object(decision, 'config', return_value=POLICY)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def connect(self, label):
        with patch.object(history, 'DATABASE', self.root / label):
            db = history.connect()
        self.addCleanup(db.close)
        with db:
            mesh.identity(db, label)
        return db

    def transfer(self, src, dst):
        with dst:
            mesh.ingest(dst, mesh.export(src, 0)[1])

    def ping(self, kind='manual', session='hidden', **kwargs):
        return agents.ping(self.origin, POLICY, 'claude', kind, session=session, **kwargs)

    def ident(self, db, receipt):
        return db.execute('SELECT notification FROM mesh_events WHERE event=?', (receipt,)).fetchone()[0]

    def cli(self, *argv):
        from stillwatch.__main__ import main
        with patch('sys.argv', ['stillwatch', *argv]), patch('sys.stdout', new_callable=io.StringIO) as out, \
             patch('sys.stderr', new_callable=io.StringIO) as err:
            try:
                status = main()
            except SystemExit as stop:
                status = stop.code
        return status, out.getvalue(), err.getvalue()


class Validation(unittest.TestCase):
    def test_public_text_allows_plain_sentences_only(self):
        for text in ('Open Settings > Apps, then pick "Review".', 'Set it to 50% & save: step 2/3',
                     'It’s on example.com', 'Version 1.13 + later', 'Choose A - the small one'):
            self.assertEqual(agents.public_text(text, 140), text)
        for text in ('', ' ', 'a' * 141, 'two\nlines', 'x\u202ey', 'Tab\there', 'Send code 123456', 'x' * 25,
                     'Share the password', 'API_KEY here', 'Bearer abc', 'See https://example.com/a',
                     'See www.example.com', 'See example.com/page', 'Add --force', 'Use rm -rf', 'sudo it',
                     'Run $(this)', 'Run `this`', 'a | b', 'a && b', '１２３４５６', None, 7):
            self.assertEqual(agents.public_text(text, 140), '', text)

    def test_links_are_plain_https_pages(self):
        for link, host in (('https://example.com', 'example.com'), ('https://Docs.Example.com/a/b-c_1%20', 'docs.example.com'),
                           ('https://xn--bcher-kva.example/', 'xn--bcher-kva.example'), ('https://a.xn--p1ai/@me', 'a.xn--p1ai')):
            self.assertEqual(agents.link_host(link), host)
        for link in ('http://example.com', 'HTTPS//example.com', 'https://localhost/a', 'https://app.localhost', 'https://10.0.0.1/',
                     'https://0x7f.0x1/', 'https://[::1]/', 'https://user@example.com/', 'https://user:x@example.com',
                     'https://example.com:443/', 'https://example.com/?q=1', 'https://example.com?q', 'https://example.com/#a',
                     'https://example.com/a b', 'https://example.com/\n', 'https://example.com\n', 'https://example.com\\@other.example',
                     'https://bücher.example/', 'https://example.com./', 'https://-a.example/', 'https://example.com/' + 'a' * 300,
                     'javascript:alert(1)', 'file:///etc/hosts', '', None, 3):
            self.assertEqual(agents.link_host(link), '', link)

    def test_malformed_details_and_responses(self):
        good = dict(DETAILS, options=['Red', 'Blue'], reply=True)
        self.assertEqual(agents.clean_request('question', good), good)
        for bad in (dict(detail=3), dict(detail='x' * 241), dict(detail='a\nb'), dict(steps='open'), dict(steps=['a'] * 6),
                    dict(steps=[1]), dict(steps=['']), dict(steps=['a' * 141]), dict(link='https://10.0.0.1'),
                    dict(link=None), dict(options=['One']), dict(options=['A', 'a']), dict(options=list('abcde')),
                    dict(options=['a' * 41, 'b']), dict(reply=1), dict(reply='true')):
            self.assertIsNone(agents.clean_request('question', {**good, **bad}), bad)
        for bad in (None, [], 'x', {}, dict(DETAILS, link='', detail='', steps=[])):
            self.assertIsNone(agents.clean_request('question', bad))
        self.assertIsNone(agents.clean_request('manual', good))
        self.assertIsNone(agents.clean_request('approval', dict(reply=True)))
        self.assertIsNone(agents.clean_request(None, good))
        answer = dict(event='e', choice='option', option=1, at=5)
        self.assertEqual(agents.clean_response(answer, ['e']), answer)
        for bad in (dict(event='other'), dict(event=[]), dict(choice='approve'), dict(choice=[]), dict(option=None),
                    dict(option=True), dict(option='1'), dict(choice='done'), dict(at='now'), dict(at=True),
                    dict(at=float('nan')), dict(at=float('inf')), dict(at=10 ** 400), dict(at=-1)):
            self.assertIsNone(agents.clean_response({**answer, **bad}, ['e']), bad)


class Requests(Base):
    def test_card_carries_everything_needed_to_act(self):
        receipt = self.ping(action='Turn on the review automation', task='Repository setup', reply=True, **DETAILS)
        self.transfer(self.origin, self.laptop)
        request = agent_cards.read(self.laptop, self.ident(self.laptop, receipt))
        card = request.card()
        agent = card['agent']
        self.assertEqual(card['title'], 'Turn on the review automation')
        self.assertEqual({key: agent[key] for key in ('who', 'why', 'steps', 'link', 'linkHost', 'options', 'canReply',
                                                      'task', 'kind', 'missing')},
                         dict(who='Claude Code', why=DETAILS['detail'], steps=DETAILS['steps'], link=DETAILS['link'],
                              linkHost='example.com', options=[], canReply=True, task='Repository setup',
                              kind='manual', missing=False))
        self.assertEqual(agent['received'], int(self.origin.execute('SELECT received FROM notifications').fetchone()[0]))
        self.assertEqual(card, agent_cards.read(self.laptop, self.ident(self.laptop, receipt)).card())
        json.dumps(card)
        self.assertEqual(request.ref, agents.digest(receipt)[:32])
        # History text, which an older device shows, keeps its fixed format.
        self.assertNotIn('example.com', self.laptop.execute('SELECT body FROM notifications').fetchone()[0])

    def test_missing_directions_are_flagged_only_when_the_user_must_act(self):
        for kind in agents.KINDS:
            receipt = self.ping(kind, reply=True)
            agent = agent_cards.read(self.origin, self.ident(self.origin, receipt)).card()['agent']
            self.assertEqual(agent['missing'], kind not in ('approval', 'test'), kind)
            self.assertEqual(agent['canReply'], kind not in ('approval', 'test'), kind)
        requests = [item['payload'].get('request') for item in mesh.export(self.origin, 0)[1] if item['kind'] == 'event']
        self.assertEqual(requests.count(None), 2)

    def test_only_a_request_with_nothing_to_act_on_is_bare(self):
        def read(session, kind='question', **details):
            ident = self.ident(self.origin, self.ping(kind, session=session, **details))
            return ident, agent_cards.read(self.origin, ident)
        quiet, request = read('quiet')
        self.assertTrue(request.bare)
        self.assertTrue(request.card()['agent']['bare'])
        self.assertTrue(read('approval', 'approval')[1].bare)
        self.assertFalse(read('test', 'test')[1].bare)
        useful, request = read('useful', action='Pick a size')
        self.assertFalse(request.bare)
        for details in (dict(detail='It is blocked.'), dict(steps=['Open it']), dict(link='https://example.com/a'),
                        dict(options=['Red', 'Blue']), dict(reply=True)):
            self.assertFalse(read(str(details), **details)[1].bare, details)
        requests = {ident: agent_cards.read(self.origin, ident) for ident in (quiet, useful)}
        rows = [(quiet,), (useful,)]
        self.assertEqual(agent_cards.fallback_rows(rows, requests, True, False), rows[1:])
        self.assertEqual(agent_cards.fallback_rows(rows, requests, False, False), rows)

    def test_bare_ping_has_no_request_object(self):
        self.ping()
        self.assertNotIn('request', mesh.export(self.origin, 0)[1][0]['payload'])

    def test_a_new_question_never_receives_the_previous_answer(self):
        first = self.ping('question', options=['Red', 'Blue'], reply=True)
        self.assertEqual(self.ping('question', options=['Red', 'Blue'], reply=True), first)
        self.assertEqual(self.ping('question'), first)
        second = self.ping('question', options=['Large', 'Small'], reply=True)
        self.assertNotEqual(first, second)
        self.assertEqual(agents.outcome(self.origin, first), 'resolved')
        self.assertEqual(agents.outcome(self.origin, second), '')
        self.assertEqual(len(history.active_cards(self.origin)), 1)
        third = self.ping('question', action='Pick a size', options=['Large', 'Small'], reply=True)
        self.assertNotEqual(second, third)

    def test_bad_details_are_dropped_and_the_event_kept(self):
        receipt = self.ping(reply=True, **DETAILS)
        items = mesh.export(self.origin, 0)[1]
        items[0]['payload']['request']['link'] = 'https://user@example.com/'
        with self.laptop:
            mesh.ingest(self.laptop, items)
        request = agent_cards.read(self.laptop, self.ident(self.laptop, receipt))
        self.assertEqual((request.link, request.steps, request.can_reply), ('', (), False))
        self.assertNotIn('request', mesh.export(self.laptop, 0)[1][0]['payload'])
        self.assertIn('request', items[0]['payload'])

    def test_details_on_an_ordinary_event_are_ignored(self):
        self.ping(**DETAILS)
        items = mesh.export(self.origin, 0)[1][:1]
        items[0]['payload']['agent_wait'] = False
        with self.laptop:
            mesh.ingest(self.laptop, items)
        self.assertFalse(self.laptop.execute('SELECT * FROM agent_requests').fetchall())
        self.assertNotIn('request', mesh.export(self.laptop, 0)[1][0]['payload'])

    def test_existing_database_migrates(self):
        path = self.root / 'old'
        db = sqlite3.connect(path)
        with db:
            db.execute('CREATE TABLE notifications (id INTEGER PRIMARY KEY, received REAL NOT NULL, app TEXT NOT NULL, '
                       'title TEXT NOT NULL, body TEXT NOT NULL)')
            previous.initialize(db)
            db.execute("INSERT INTO agent_requests VALUES ('kept','scope')")
        db.close()
        with patch.object(history, 'DATABASE', path):
            history.connect().close()
            db = history.connect()
        self.assertEqual(db.execute('SELECT scope,extra,answer,hook,resolved FROM agent_requests').fetchall(),
                         [('scope', None, None, 0, 0)])
        db.close()


class Answers(Base):
    def test_answer_returns_to_the_origin_and_closes_everywhere(self):
        receipt = self.ping('decision', options=['Red', 'Blue'], reply=True)
        self.transfer(self.origin, self.laptop)
        ident = self.ident(self.laptop, receipt)
        for choice, option in (('option', None), ('option', 2), ('option', -1), ('option', True), ('done', 0), ('approve', None)):
            self.assertFalse(agents.answer(self.laptop, ident, choice, option))
        self.assertTrue(history.active_cards(self.laptop))
        self.assertTrue(agents.answer(self.laptop, ident, 'option', 1))
        self.assertFalse(agents.answer(self.laptop, ident, 'done'))
        self.assertFalse(history.active_cards(self.laptop))
        operations = [item for item in mesh.export(self.laptop, 0)[1] if item['kind'] == 'dismiss']
        self.assertEqual(len(operations), 1)
        self.assertEqual(set(operations[0]['payload']['response']), {'event', 'choice', 'option', 'at'})
        self.transfer(self.laptop, self.origin)
        self.assertEqual(agents.outcome(self.origin, receipt), 'option: Blue')
        self.assertFalse(history.active_cards(self.origin))

    def test_only_requests_that_take_a_reply(self):
        for kind, kwargs in (('manual', {}), ('manual', DETAILS), ('approval', dict(reply=True)), ('test', dict(reply=True))):
            receipt = self.ping(kind, session=str(kwargs), **kwargs)
            self.assertFalse(agents.answer(self.origin, self.ident(self.origin, receipt), 'done'))
            self.assertEqual(agents.outcome(self.origin, receipt), '')
        self.assertFalse(agents.answer(self.origin, 999, 'done'))
        with self.assertRaises(ValueError):
            self.ping('approval', options=['Yes', 'No'])

    def test_first_answer_wins_and_beats_a_dismissal(self):
        receipt = self.ping(reply=True)
        self.transfer(self.origin, self.laptop)
        phone = self.connect('Tablet')
        self.transfer(self.origin, phone)
        mesh.dismiss(self.origin, self.ident(self.origin, receipt))
        self.assertEqual(agents.outcome(self.origin, receipt), 'dismissed')
        agents.answer(self.laptop, self.ident(self.laptop, receipt), 'cannot')
        agents.answer(phone, self.ident(phone, receipt), 'done')
        self.transfer(self.laptop, self.origin)
        self.transfer(phone, self.origin)
        self.assertEqual(agents.outcome(self.origin, receipt), 'cannot')

    def test_malformed_or_inapplicable_response_still_dismisses(self):
        for change in (dict(choice='approve'), dict(option=9), dict(event='00000000-0000-4000-8000-000000000000'), None):
            receipt = self.ping('question', session=str(change), options=['Red', 'Blue'], reply=True)
            self.transfer(self.origin, self.laptop)
            agents.answer(self.laptop, self.ident(self.laptop, receipt), 'option', 0)
            items = mesh.export(self.laptop, 0)[1]
            response = items[-1]['payload']['response']
            items[-1]['payload']['response'] = {**response, **change} if change else 'yes'
            with self.origin:
                mesh.ingest(self.origin, items)
            self.assertEqual(agents.outcome(self.origin, receipt), 'dismissed')

    def test_an_older_peer_accepts_and_relays_details_and_answers(self):
        relay = self.connect('Relay')
        receipt = self.ping('decision', action='Pick a color', options=['Red', 'Blue'], reply=True, **DETAILS)
        with relay:
            previous.ingest(relay, mesh.export(self.origin, 0)[1])
        with self.laptop:
            mesh.ingest(self.laptop, previous.export(relay, 0)[1])
        ident = self.ident(self.laptop, receipt)
        self.assertEqual(agent_cards.read(self.laptop, ident).options, ('Red', 'Blue'))
        self.assertIn('Next: Pick a color', relay.execute('SELECT body FROM notifications').fetchone()[0])
        self.assertTrue(agents.answer(self.laptop, ident, 'option', 0))
        with relay:
            previous.ingest(relay, mesh.export(self.laptop, 0)[1])
        self.assertEqual(relay.execute('SELECT attention_dismissed FROM notifications').fetchone(), (1,))
        with self.origin:
            mesh.ingest(self.origin, previous.export(relay, 0)[1])
        self.assertEqual(agents.outcome(self.origin, receipt), 'option: Red')


class Commands(Base):
    def test_codex_choice_survives_a_timeout_and_a_reply_on_a_paired_device(self):
        with patch.dict(os.environ, CODEX_THREAD_ID='local-thread'):
            status, out, err = self.cli('ping', 'codex', 'question', '--action', 'Pick a color',
                                        '--option', 'Green', '--option', 'Gold', '--wait', '--timeout', '0')
        receipt, result = out.splitlines()
        self.assertEqual((status, result), (3, 'timeout'))
        self.assertIn('only question', err)
        self.assertIn('choice in chat', err)
        self.assertNotIn('local-thread', out + err)
        self.transfer(self.origin, self.laptop)
        ident = self.ident(self.laptop, receipt)
        self.assertTrue(agents.answer(self.laptop, ident, 'option', 0))
        self.transfer(self.laptop, self.origin)
        self.assertEqual(self.cli('wait', receipt, '--timeout', '0'), (0, 'option: Green\n', ''))
        self.assertFalse(history.active_cards(self.origin))
        self.assertFalse(history.active_cards(self.laptop))

    def test_codex_choice_tip_only_for_a_waiting_codex_session_with_options(self):
        options = ('--option', 'Green', '--option', 'Gold')
        wait = ('--wait', '--timeout', '0')
        for thread, client, kind, flags in [
                ('', 'codex', 'question', options + wait),
                ('thread', 'claude', 'question', options + wait),
                ('thread', 'codex', 'question', options),
                ('thread', 'codex', 'question', wait),
                ('thread', 'codex', 'approval', wait)]:
            with self.subTest(client=client, kind=kind, flags=flags), patch.dict(os.environ, CODEX_THREAD_ID=thread):
                status, _, err = self.cli('ping', client, kind, *flags)
                self.assertEqual((status, err), (3 if '--wait' in flags else 0, ''))

    def test_wait_reports_each_result(self):
        for line, act in (('done', lambda i, r: agents.answer(self.origin, i, 'done')),
                          ('cannot', lambda i, r: agents.answer(self.origin, i, 'cannot')),
                          ('dismissed', lambda i, r: mesh.dismiss(self.origin, i)),
                          ('resolved', lambda i, r: agents.resolve(self.origin, r))):
            receipt = self.ping(reply=True)
            self.assertEqual(self.cli('wait', receipt, '--timeout', '0'), (3, 'timeout\n', ''))
            act(self.ident(self.origin, receipt), receipt)
            self.assertEqual(self.cli('wait', receipt), (0, line + '\n', ''))
        self.assertEqual(self.cli('wait', 'unknown')[:2], (1, ''))

    def test_ping_waits_for_an_answer_from_another_process(self):
        def respond():
            with patch.object(history, 'DATABASE', self.root / 'Studio'):
                db = history.connect()
            while not (row := db.execute('SELECT id FROM notifications').fetchone()):
                time.sleep(0.02)
            agents.answer(db, row[0], 'option', 1)
            db.close()
        worker = threading.Thread(target=respond)
        worker.start()
        status, out, err = self.cli('ping', 'claude', 'question', '--option', 'Red', '--option', 'Blue: 2', '--wait', '--timeout', '20')
        worker.join()
        receipt, line = out.splitlines()
        self.assertEqual((status, line, err), (0, 'option: Blue: 2', ''))
        self.assertEqual(self.cli('resolve', receipt), (0, 'Ping closed.\noption: Blue: 2\n', ''))

    def test_a_label_only_ping_is_a_new_question(self):
        first = self.ping('question', action='Pick the button color', options=['Red', 'Blue'], reply=True)
        self.assertEqual(self.ping('question'), first)
        second = self.ping('question', action='Pick the region')
        self.assertNotEqual(first, second)
        self.assertEqual(agents.outcome(self.origin, first), 'resolved')
        self.assertEqual(self.ping('question', action='Pick the region'), second)
        third = self.ping('question', action='Pick the region', task='Deploy')
        self.assertNotEqual(second, third)

    def test_an_answer_to_an_old_card_survives_pruning(self):
        for old in (True, False):
            receipt = self.ping(session=str(old), **DETAILS, reply=True)
            ident = self.ident(self.origin, receipt)
            with self.origin:
                if old:
                    self.origin.execute('UPDATE notifications SET received=received-8*86400 WHERE id=?', (ident,))
                self.origin.executemany("INSERT INTO notifications(received,app,title,body) VALUES (?,'a','b','c')",
                                        [(time.time(),)] * (history.MAX_ROWS + 5))
            self.assertTrue(agents.answer(self.origin, ident, 'done'))
            history.prune(self.origin)
            self.assertEqual(agents.outcome(self.origin, receipt), 'done')
            with self.origin:
                self.origin.execute('UPDATE agent_requests SET closed=closed-8*86400')
            history.prune(self.origin)
            self.assertIsNone(agents.outcome(self.origin, receipt))

    def test_lookalike_hosts_are_not_links(self):
        for link in ('https://g\u0131thub.com/login', 'https://\u017flack.com', 'http\u017f://example.com', 'https://\u212aube.com'):
            self.assertEqual(agents.link_host(link), '')

    def test_outdated_guidance_is_reported(self):
        with patch.object(integrations, 'guidance_path', return_value=self.root / 'rules.md'):
            for block in integrations.previous_guidance('claude'):
                (self.root / 'rules.md').write_text('Mine.\n' + block)
                self.assertTrue(integrations.guidance_outdated('claude'))
                integrations.guidance('claude', 'install')
                self.assertFalse(integrations.guidance_outdated('claude'))

    def test_cleared_history_ends_the_wait(self):
        receipt = self.ping(reply=True)
        with patch.object(agents, 'outcome', side_effect=['', None]), patch('time.sleep'):
            self.assertEqual(self.cli('wait', receipt)[:2], (0, 'dismissed\n'))

    def test_rejections_name_the_option_and_never_its_value(self):
        for flag, *rest in (['--detail', 'Code 987654'], ['--step', 'Open it', '--step', 'Run --private987654'],
                            ['--link', 'https://me:private987654@example.com'], ['--action', 'Private code 987654'],
                            ['--option', 'ok', '--option', '987654321'], ['--option', 'Only one'],
                            ['--step', 'a', *['--step', 'a'] * 5]):
            status, out, err = self.cli('ping', 'claude', 'question', flag, *rest)
            self.assertEqual((status, out), (1, ''), rest)
            self.assertIn(flag.strip('-'), err)
            self.assertNotIn('987654', err)
        self.assertEqual(self.cli('ping', 'claude', 'approval', '--option', 'Yes', '--option', 'No')[0], 1)
        self.assertEqual(self.cli('ping', 'claude', '--timeout', '3')[0], 2)
        self.assertFalse(mesh.export(self.origin, 0)[1])

    def test_tip_stays_off_stdout(self):
        status, out, err = self.cli('ping', 'claude', 'sign-in')
        self.assertEqual((status, len(out.split())), (0, 1))
        self.assertIn('--step', err)
        self.assertEqual(len(err.splitlines()), 1)
        self.assertEqual(self.cli('ping', 'claude', 'manual', '--step', 'Open it')[2], '')

    def test_guidance_example_is_a_valid_ping(self):
        import shlex
        text = integrations.guidance_text('claude').split('```sh\n')[1].split('```')[0]
        argv = shlex.split(text.replace('\\\n', ' ').replace('REASON', 'manual'))
        self.assertEqual(self.cli(*argv[1:], '--timeout', '0')[0], 3)


class Hooks(Base):
    def test_hook_scope_is_not_a_ping(self):
        event = dict(hook_event_name='Notification', notification_type='permission_prompt', session_id='hidden',
                     message='Fictional prompt', cwd='/example/fixture')
        for _ in range(2):
            agents.hook('claude', io.BytesIO(json.dumps(event).encode()))
        rows = self.origin.execute('SELECT event,scope,hook FROM agent_requests').fetchall()
        self.assertEqual({row[1:] for row in rows}, {(agents.digest('claude', 'hook', 'hidden'), 1)})
        receipt = rows[0][0]
        self.assertFalse(agents.resolve(self.origin, receipt))
        self.assertIsNone(agents.outcome(self.origin, receipt))
        self.assertNotIn(self.ping('approval'), {row[0] for row in rows})
        # Repeated notifications of one prompt still have one stable target.
        request = agent_cards.read(self.origin, self.ident(self.origin, receipt))
        self.assertEqual(request.ref, agents.digest(receipt)[:32])
        self.assertNotIn(agents.digest('claude', 'hook', 'hidden'), json.dumps(mesh.export(self.origin, 0)[1]))


class Later(Base):
    def test_snooze_is_local_and_returns(self):
        receipt = self.ping(reply=True)
        self.transfer(self.origin, self.laptop)
        ident = self.ident(self.laptop, receipt)
        before = mesh.export(self.laptop, 0)
        for minutes in (0, 30, True, '15', None, 15.0):
            self.assertFalse(history.snooze(self.laptop, ident, minutes))
        self.assertTrue(history.snooze(self.laptop, ident, 15))
        self.assertFalse(history.active_cards(self.laptop))
        self.assertAlmostEqual(history.snoozes(self.laptop)[ident], time.time() + 900, delta=5)
        self.assertEqual(mesh.export(self.laptop, 0), before)
        self.assertEqual(len(history.search(self.laptop)), 1)
        self.assertTrue(history.active_cards(self.origin))
        self.assertEqual(agents.outcome(self.origin, receipt), '')
        with self.laptop:
            self.laptop.execute('UPDATE attention_snoozes SET until=?', (time.time() - 1,))
        self.assertEqual(len(history.active_cards(self.laptop)), 1)
        self.assertFalse(history.snoozes(self.laptop))
        self.assertTrue(history.snooze(self.laptop, ident, 60))
        self.assertTrue(agents.answer(self.laptop, ident, 'done'))
        self.assertFalse(history.snooze(self.laptop, ident, 15))
        with self.laptop:
            self.laptop.execute('DELETE FROM notifications')
        history.prune(self.laptop)
        self.assertFalse(self.laptop.execute('SELECT * FROM attention_snoozes').fetchall())

    def test_severe_cannot_wait(self):
        ident = self.ident(self.origin, self.ping())
        with self.origin:
            self.origin.execute("UPDATE notifications SET severity='severe'")
        self.assertFalse(history.snooze(self.origin, ident, 15))


class Routing(unittest.TestCase):
    def test_window_rows(self):
        rows, requests = [(1, 'agent'), (2, 'chat')], {1: Mock(bare=False), 2: None}
        self.assertEqual(agent_cards.fallback_rows(rows, {}, False, False), rows)
        self.assertEqual(agent_cards.fallback_rows(rows, requests, True, False), rows[:1])
        self.assertEqual(agent_cards.fallback_rows(rows, requests, True, True), [])

    def test_reload_always_reenables_the_extension(self):
        for states, expected in (([True, False, False, True], True), ([True] * 200, False)):
            clock = iter(range(1000))
            with patch.object(install, '_owned', side_effect=states), patch.object(install.subprocess, 'run') as run, \
                 patch.object(install.shutil, 'which', return_value='/usr/bin/gnome-extensions'), \
                 patch.object(install.time, 'sleep'), patch.object(install.time, 'monotonic', side_effect=clock):
                self.assertEqual(install._reload_extension(), expected)
            self.assertEqual([call.args[0][3] for call in run.call_args_list], ['disable', 'enable'])


if __name__ == '__main__':
    unittest.main()
