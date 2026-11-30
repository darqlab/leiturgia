"""Isolated app test process: real eventlet/native boundary, disposable runtime only."""
from copy import deepcopy
import json
import os
from pathlib import Path
import sys
import uuid

SOURCE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SOURCE))
os.environ['EVENTLET_NO_GREENDNS'] = 'yes'
runtime = Path(sys.argv[1])
os.chdir(runtime)
(runtime / 'data').mkdir()
(runtime / 'media' / 'images').mkdir(parents=True)
(runtime / 'media' / 'videos').mkdir()
(runtime / 'output').mkdir()
(runtime / 'config.json').write_text(json.dumps({'pin': '1234', 'session_secret': 'synthetic-test-only',
    'cloud_enabled': False, 'preparation_store_enabled': True}))
original = {'church': 'Synthetic Test Church', 'date': '', 'pianist': '', 'song_leader': '',
    'service_team': [], 'extension': {'preserve': True}, 'service_programs': [
    {'id': 'service', 'name': 'Service', 'time': '', 'items': [
        {'item_id': 'speaker', 'type': 'participant', 'title': 'Prayer', 'participant': 'José'}]},
    {'id': 'second', 'name': 'Second', 'time': '', 'items': []}]}
(runtime / 'data' / 'program.json').write_text(json.dumps(original))
from preparation_store import PreparationStore, content_digest, utc_string
from datetime import datetime, timezone
store = PreparationStore(runtime / 'data' / 'program.json')
store.initialize(expected_digest=content_digest(original))
import app as local
local._server_ip = lambda: '127.0.0.1'
client = local.app.test_client()
assert client.get('/api/program').status_code == 401
with client.session_transaction() as session:
    session['operator'] = True
get = client.get('/api/program')
assert get.status_code == 200 and '_preparation' not in get.json
assert get.headers['Cache-Control'] == 'no-store'
store_id = get.headers['X-Preparation-Store']
def headers(revision=1):
    return {'Origin': 'http://localhost', 'Content-Type': 'application/json',
        'X-Preparation-Store': store_id, 'X-Preparation-Revision': str(revision),
        'Idempotency-Key': str(uuid.uuid4()), 'X-Preparation-Created-At': utc_string(datetime.now(timezone.utc))}
body = {k: v for k, v in get.json.items() if k != 'extension'}
assert client.post('/api/program', json=body).status_code == 403
no_revision = headers()
del no_revision['X-Preparation-Revision']
assert client.post('/api/program', json=body, headers=no_revision).status_code == 428
wrong_origin = headers()
wrong_origin['Origin'] = 'https://foreign.invalid'
assert client.post('/api/program', json=body, headers=wrong_origin).status_code == 403
saved = client.post('/api/program', json=body, headers=headers())
assert saved.status_code == 200, saved.json
assert saved.headers['X-Preparation-Revision'] == '2'
assert store.read()['extension'] == {'preserve': True}
stale = client.post('/api/program', json=body, headers=headers())
assert stale.status_code == 409 and stale.json['error']['code'] == 'document_conflict'
assert client.get('/api/preparation/revision').json['document_revision'] == 2
page = client.get('/')
assert page.status_code == 200 and b'Lock remote preparation' in page.data
(runtime / 'operator.html').write_bytes(page.data)
lock = client.put('/api/preparation/programs/service/lock', json={'expected_revision': 1, 'locked': True}, headers=headers(2))
assert lock.status_code == 200 and lock.json['locked'] is True
assert client.get('/api/preparation/programs').json['programs'][0]['locked'] is True
add_headers, pid = headers(3), str(uuid.uuid4())
added = client.post('/api/program/add', json={'id': pid, 'name': 'New'}, headers=add_headers)
assert added.status_code == 200, added.json
assert client.post('/api/program/add', json={'id': pid, 'name': 'New'}, headers=add_headers).json == added.json
assert len(store.read()['service_programs']) == 3
# Selected program safety is serialized with delete without touching live controls.
local._preparation_call('set_live_program', 'service')
assert client.delete('/api/programs/service', headers=headers(4)).json['error']['code'] == 'active_program'
removed = client.delete('/api/programs/' + pid, headers=headers(4))
assert removed.status_code == 200 and pid in store.read()['_preparation']['trash']
assert client.post('/api/cloud/sync', json={'direction': 'cloud_to_pi'}).status_code == 410
# Exercise waiting on cross-process flock in the real native worker, not eventlet hub.
import subprocess
held = subprocess.Popen([sys.executable, '-c', '''
import fcntl, sys, time
with open('data/preparation.lock', 'a') as lock:
 fcntl.flock(lock, fcntl.LOCK_EX)
 print('locked', flush=True)
 time.sleep(0.3)
'''], stdout=subprocess.PIPE, text=True)
assert held.stdout.readline().strip() == 'locked'
assert client.get('/api/program').status_code == 200
held.wait(timeout=5)
local._preparation_worker.close()
print('HTTP/eventlet smoke: all assertions passed')
