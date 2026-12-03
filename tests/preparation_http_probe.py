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
os.environ['PYTHON_DOTENV_DISABLED'] = '1'
# Exercise production URL policy even when the parent acceptance runner permits test HTTP.
os.environ['PREPARATION_TEST_MODE'] = '0'
os.environ['DEPLOYMENT_ENV'] = 'production'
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
assert page.status_code == 200 and b'Block Cloud editing' in page.data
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
assert client.delete('/api/programs/service', headers=headers(4)).status_code == 200
assert store.read()['_preparation']['in_use_program_id'] is None
removed = client.delete('/api/programs/' + pid, headers=headers(5))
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
# Pairing pins a validated public key only through the authenticated LAN route.
# No real request is sent and no cloud thread starts in this smoke process.
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
public = Ed25519PrivateKey.generate().public_key().public_bytes(
    serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo).decode()
cloud = {'church_id': str(uuid.uuid4()), 'device_id': str(uuid.uuid4()),
         'preparation_public_key': public, 'preparation_key_id': 'synthetic-pinned-v1'}
restarts = []
local.cloud_agent.restart = lambda: restarts.append(True)
class PairResponse:
    status_code = 200
    def json(self): return dict(cloud)
def register(url, **kwargs):
    assert url == 'https://cloud.example/api/v1/devices/register'
    assert kwargs['json'] == {'preparation': True} and kwargs['allow_redirects'] is False
    return PairResponse()
local.requests.post = register
pair = {'cloud_url': 'https://cloud.example', 'cloud_token': 'ltrg_' + 'a'*64}
assert client.post('/api/cloud/preparation-link', json=pair).status_code == 403
bad = {**pair, 'cloud_url': 'http://cloud.example'}
assert client.post('/api/cloud/preparation-link', json=bad, headers={'Origin':'http://localhost'}).status_code == 422
linked = client.post('/api/cloud/preparation-link', json=pair, headers={'Origin':'http://localhost'})
assert linked.status_code == 200, linked.json
pinned = json.loads((runtime / 'config.json').read_text())
assert pinned['cloud_preparation_public_key'] == public and pinned['cloud_mode'] == 'preparation_v1'
assert 'PRIVATE KEY' not in linked.text and len(restarts) == 1
cloud['preparation_public_key'] = 'invalid-replacement'
assert client.post('/api/cloud/preparation-link', json=pair, headers={'Origin':'http://localhost'}).status_code == 503
assert json.loads((runtime / 'config.json').read_text()) == pinned
assert client.post('/api/cloud/unlink', json={}).status_code == 403
assert client.post('/api/cloud/unlink', json={}, headers={'Origin':'http://localhost'}).status_code == 200
assert not json.loads((runtime / 'config.json').read_text())['cloud_enabled']
assert client.get('/api/program').status_code == 200 and len(restarts) == 2
settings = client.get('/settings')
assert settings.status_code == 200 and 'preparationMode = true' in settings.text
assert '/api/cloud/preparation-link' in settings.text
assert client.get('/api/cloud/status').json['cloud_token'] == ''
assert client.put('/api/preparation/cloud-editing', json={'allowed': False}).status_code == 403
blocked = client.put('/api/preparation/cloud-editing', json={'allowed': False}, headers=headers())
assert blocked.status_code == 200 and blocked.json['cloud_editing_allowed'] is False
assert client.get('/api/preparation/programs').json['cloud_editing_allowed'] is False
enabled = client.put('/api/preparation/cloud-editing', json={'allowed': True}, headers=headers())
assert enabled.status_code == 200 and enabled.json['cloud_editing_allowed'] is True
operator = client.get('/').text
assert 'id="cloud-editing-toggle"' in operator and 'id="cloud-update-status"' in operator
assert 'id="preparationNotice"' not in operator
assert 'Refresh slide previews' not in operator
# Cloud-selected hymns resolve from the local DB without a prior lyrics-search/cache request.
uncached = client.get('/api/lyrics/en-690')
assert uncached.status_code == 200 and uncached.json['stanzas']
song = {'type':'song','hymn_number':'690','hymn_lang':'en','lyrics_key':'en-690'}
local._prepare_lyrics([song])
assert song['lyrics'] == uncached.json['stanzas']
(runtime / 'settings.html').write_text(settings.text)
local._preparation_worker.close()
print('HTTP/eventlet smoke: all assertions passed')
