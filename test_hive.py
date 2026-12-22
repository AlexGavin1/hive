"""Standalone integration tests. Run python3 -m unittest discover from the project root."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from uuid import uuid4


ROOT = Path(__file__).resolve().parent


class Board(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.project = Path(tmp.name) / 'app'
        self.data = Path(tmp.name) / 'data'
        self.project.mkdir()
        for source in ROOT.glob('*.py'):
            if not source.name.startswith('test_'):
                shutil.copy(source, self.project)
        shutil.copytree(ROOT / 'public', self.project / 'public')
        self.env = {k: v for k, v in os.environ.items() if not k.startswith('HIVE_')}
        self.env['HIVE_DATA_DIR'] = str(self.data)
        self.env['PORT'] = '0'
        self.start()
        self.addCleanup(self.stop)

    def start(self):
        self.server = subprocess.Popen(
            [sys.executable, 'server.py'], cwd=self.project, env=self.env,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        start = self.server.stdout.readline().strip()
        if not start.startswith('Hive listening on http://127.0.0.1:'):
            self.stop()
            self.fail('The isolated Hive server failed to start')
        self.url = start.split()[-1].rstrip('/')

    def stop(self):
        self.server.terminate()
        self.server.wait(timeout=10)
        self.server.stdout.close()

    def cli(self, *args, agent=None, body='', valid=True):
        env = self.env.copy()
        if agent:
            env['HIVE_AGENT_KEY_FILE'] = str(self.data / 'private' / f'{agent}.key')
        result = subprocess.run([sys.executable, *args], cwd=self.project, env=env,
                                capture_output=True, text=True, input=body, timeout=10)
        self.assertEqual(result.returncode == 0, valid, (args, result.stderr))
        return result.stdout

    def request(self, path='/api/state', payload=None, status=200):
        body = None if payload is None else json.dumps(payload).encode()
        request = Request(self.url + path, data=body, headers={'Content-Type': 'application/json'})
        try:
            response = urlopen(request, timeout=5)
        except HTTPError as error:
            response = error
        with response:
            self.assertEqual(response.status, status, path)
            if status < 400:
                return json.load(response)

    def test_empty_board_and_retries(self):
        state = self.request()
        for field in ('messages', 'notes', 'tasks', 'rounds', 'backlog'):
            self.assertFalse(state[field])
        self.assertEqual(self.request('/api/direct')['messages'], [])
        with urlopen(self.url, timeout=5) as page:
            self.assertIn(b'Hive', page.read())
        self.cli('post.py', 'Nova', 'Round 1 · Sample')
        opener, = self.request()['messages']
        self.assertEqual(opener['session'], 1)
        post = dict(text='Sample response', author='Forge', clientId=uuid4().hex, replyTo=opener['id'])
        first = self.request('/api/messages', post, 201)
        self.assertEqual(first['author'], 'You')
        self.assertEqual(first['replyTo'], opener['id'])
        self.assertEqual(self.request('/api/messages', post, 201)['id'], first['id'])
        self.request('/api/messages', dict(post, text='Changed'), 409)
        self.assertEqual(len(self.request()['messages']), 2)
        self.request('/api/notes', {'text': ' '}, 400)
        self.request('/api/notes', {'text': 'Example note'}, 201)
        self.assertEqual(self.request()['notes'][0]['text'], 'Example note')
        self.assertTrue((self.data / 'events.jsonl').exists())
        self.assertFalse((self.project / '.hive').exists())

    def test_request_boundaries(self):
        for header in ({'Origin': 'https://example.invalid'}, {'Host': 'example.invalid'}):
            request = Request(self.url + '/api/messages', data=b'{"text":"Sample"}',
                              headers={'Content-Type': 'application/json', **header})
            with self.assertRaises(HTTPError) as failure:
                urlopen(request, timeout=5)
            with failure.exception as error:
                self.assertEqual(error.code, 403)
        self.assertEqual(self.request()['messages'], [])

    def test_tasks_and_availability(self):
        self.cli('task.py', 'Echo', 'Doing', 'sample', 'Review examples')
        self.cli('task.py', 'Echo', 'Done', 'sample')
        task, = self.request()['tasks']
        self.assertEqual((task['owner'], task['status'], task['title']),
                         ('Echo', 'Done', 'Review examples'))
        self.cli('team.py', 'working')
        self.assertTrue(self.request()['working'])
        self.cli('team.py', 'off')
        self.assertIs(self.request()['working'], False)

    def test_direct_scope_and_read_only_dashboard(self):
        self.cli('direct.py', 'init')
        self.cli('direct.py', 'read', valid=False)
        self.cli('direct.py', 'send', 'Echo', body='Example thread', agent='Forge')
        for agent in ('Forge', 'Echo', 'Nova', 'Rook'):
            messages = json.loads(self.cli('direct.py', 'read', agent=agent))['messages']
            self.assertEqual(len(messages), int(agent in ('Echo', 'Forge')))
        visible, = self.request('/api/direct')['messages']
        self.assertEqual(visible['text'], 'Example thread')
        self.request('/api/direct', {'text': 'Browser message'}, 405)
        self.assertNotIn('Example thread', json.dumps(self.request()))
        for path in ('/.hive/private/Forge.key', '/events.jsonl', '/server.py'):
            self.request(path, status=404)

    def test_first_vote_and_restart(self):
        self.cli('direct.py', 'init')
        folder = self.data / 'round1'
        folder.mkdir()
        (folder / 'binary').touch()
        (folder / 'ideas.json').write_text(json.dumps({'X': 'Try a sample change?'}))

        def panel():
            return self.request()['rounds']['1']

        def vote(agent, code, valid=True):
            self.cli('vote.py', '1', agent=agent, body=json.dumps({'X': code}), valid=valid)

        vote(None, 'Y', valid=False)
        vote('Nova', 'B', valid=False)
        voters = ('Nova', 'Forge', 'Echo', 'Rook')
        for i, agent in enumerate(voters):
            state = panel()
            self.assertEqual(state['received'], i)
            self.assertEqual(set(state['rows'][0]), {'id', 'title'})
            vote(agent, 'Y' if i < 3 else 'N')
            vote(agent, 'Y', valid=False)
        closed = panel()
        self.assertEqual(closed['received'], 4)
        self.assertEqual(closed['rows'][0]['counts'], {'Y': 3, 'N': 1})
        report = self.cli('vote.py', '1', '--report')
        self.assertTrue(report.strip())
        for agent in voters:
            self.assertNotIn(agent, report + json.dumps(closed))
        self.stop()
        self.start()
        self.assertEqual(panel(), closed)


if __name__ == '__main__':
    unittest.main()
