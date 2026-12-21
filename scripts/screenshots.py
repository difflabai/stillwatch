#!/usr/bin/env python3
"""Render only Stillwatch's widgets with isolated, fictional notification data."""
import datetime as dt
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import uuid

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = Path(os.environ.get('STILLWATCH_SCREENSHOT_DIR') or ROOT / 'docs/screenshots')
TARGET = dict(task='Garden planner release', destination='alex@studio', position='7.0', id='a' * 20)
SCENES = {
    'agent-request': dict(
        client='cursor', kind='manual', action='Turn on the nightly backup', task='Garden planner release',
        detail='The new version can’t go out until backups run every night.',
        steps=['Open the backup page and sign in with the garden account', 'Switch “Nightly backup” on',
               'Check that it says “Next run: 02:00”'],
        link='https://backups.example.com/garden', reply=True),
    'agent-decision': dict(
        client='codex', kind='decision', action='Choose how to number the plant labels', task='Label printer',
        detail='Both work. Printed labels can’t be renumbered later.',
        options=['By garden bed', 'By planting date'], reply=True),
    'agent-sparse': dict(client='claude', kind='manual', action='Check the watering schedule'),
    'agent-longest': dict(
        client='claude', kind='question', reply=True,
        action='Confirm which of the seventeen community garden beds should get the new watering timers first',
        task='Community garden watering timers and seasonal planting plan',
        detail=('The installer arrives on Thursday at 9:30 and can fit only one row per visit, so the order decides '
                'which seedlings get water during the dry week. Choosing late means the next visit is in three '
                'weeks, after the first planting has dried out.'),
        steps=[f'{start} of the shared garden plan, then compare the soil notes there with the photo that was '
               'taken of the same row last Tuesday morning' for start in (
                   'Open page 1', 'Open page 2', 'Open page 3', 'Open page 4', 'Open page 5')],
        link='https://watering-timers.community-garden-planning.example.com/beds/' + 'north-row/' * 22,
        options=['North row, because it dries out first', 'South row, since seedlings are youngest',
                 'Both rows, with half of the timers each', 'Neither, wait for the following delivery']),
}


def scene(name):
    """Show one request in the attention window and capture it."""
    from stillwatch import agents, go_mode, history, install, mesh, popup
    details = dict(SCENES[name])
    client, kind = details.pop('client'), details.pop('kind')
    db = history.connect()
    with db:
        mesh.identity(db, 'Laptop')
    os.environ.pop('TMUX_PANE', None)
    folder = Path(os.environ['XDG_STATE_HOME']) / 'garden-app'
    folder.mkdir()
    os.chdir(folder)
    receipt = agents.ping(db, {**install.default_config(), 'present_attention': True}, client, kind,
                          session='fictional', **details)
    with db:
        db.execute('UPDATE notifications SET received=received-130')
    db.close()
    # A pretend task picker, so that named tasks offer Open conversation.
    ref = agents.digest(receipt)[:32]
    go_mode.targets = lambda refs: {ref: dict(TARGET, task=details['task'])} if 'task' in details and ref in refs else {}
    popup.run(smoke=True, capture=True)


if '--scene' in sys.argv:
    scene(sys.argv[-1])
    sys.exit()
OUTPUT.mkdir(parents=True, exist_ok=True)
with tempfile.TemporaryDirectory(prefix='stillwatch-screenshots-') as temporary:
    os.environ.update(XDG_STATE_HOME=temporary, XDG_CONFIG_HOME=temporary, TZ='UTC')
    if hasattr(__import__('time'), 'tzset'):
        __import__('time').tzset()
    sys.path.insert(0, str(ROOT / 'src'))
    from stillwatch.history import connect, record
    from stillwatch import agents, install, mesh
    db = connect()
    mesh.identity(db, 'Laptop')
    examples = [
        ('Service Monitor', 'Example: checkout service is down', 'The checkout service is unavailable and customers cannot complete orders.', 'downtime', 'severe', 'immediate'),
        ('Team Chat', 'Example: a direct ping', 'Can you review the deployment plan?', 'slack', 'attention', 'immediate'),
        ('Calendar', 'Example: meeting in 10 minutes', 'Project sync starts in 10 minutes.', 'meeting', 'attention', 'immediate'),
        ('Files', 'Example: copy completed', 'Copied the sample files successfully.', 'other', 'attention', 'quiet'),
    ]
    # Fixed fictional clock times; never copy a real notification timestamp.
    today = dt.datetime.now(dt.timezone.utc).date()
    for index, (app,title,body,category,severity,decision) in enumerate(examples):
        ident = record(db,app,title,body)
        stamp = dt.datetime.combine(today,dt.time(9,30+index),tzinfo=dt.timezone.utc).timestamp()
        db.execute('UPDATE notifications SET received=?,category=?,severity=?,decision=? WHERE id=?',(stamp,category,severity,decision,ident))
        if index == 0:
            mesh.ingest(db,[{'operation':str(uuid.uuid4()),'kind':'event','payload':{
                'event':str(uuid.uuid4()),'device':str(uuid.uuid4()),'label':'Workstation',
                'received':stamp,'app':app,'title':title,'body':body,
            }}])
        db.commit()
    os.environ.pop('TMUX_PANE', None)
    policy = {**install.default_config(), 'present_attention': True}
    for index, name in enumerate(('agent-decision', 'agent-request')):
        details = dict(SCENES[name])
        receipt = agents.ping(db, policy, details.pop('client'), details.pop('kind'), session='fictional', **details)
        ident = db.execute('SELECT notification FROM mesh_events WHERE event=?', (receipt,)).fetchone()[0]
        db.execute('UPDATE notifications SET received=? WHERE id=?',
                   (dt.datetime.combine(today, dt.time(9, 36 + index), tzinfo=dt.timezone.utc).timestamp(), ident))
        db.commit()
        if not index:
            agents.answer(db, ident, 'option', 0)
    db.close()
    env = {**os.environ, 'PYTHONPATH': str(ROOT/'src'), 'STILLWATCH_SCREENSHOT_DIR': str(OUTPUT)}
    for args in [('view','--smoke-test','--capture'), ('demo','--smoke-test','--capture'), ('demo','--severe','--smoke-test','--capture')]:
        subprocess.run([sys.executable,'-m','stillwatch',*args],env=env,check=True)
    # Real requests in the real window, each with its own empty database.
    for name, scene in SCENES.items():
        state = Path(temporary) / name
        subprocess.run([sys.executable, __file__, '--scene', name], check=True, env={
            **env, 'XDG_STATE_HOME': str(state), 'XDG_CONFIG_HOME': str(state), 'STILLWATCH_SCREENSHOT_NAME': name})
    names = ['history.png', 'attention.png', 'severe.png', *(name + '.png' for name in SCENES)]
    for filename in names:
        file=OUTPUT/filename
        if not file.exists() or file.stat().st_size < 1000:
            raise RuntimeError('Screenshot generation failed: '+filename)
        file.chmod(0o644)
print(f'Rendered {len(names)} screenshots with fictional data in an isolated state directory.')
