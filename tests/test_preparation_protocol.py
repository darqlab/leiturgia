import asyncio
import base64
from copy import deepcopy
import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
import threading
import uuid

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from preparation_protocol import Pairing, GrantVerifier, ProtocolSession, parse_frame
from preparation_store import canonical, PreparationError, utc_string
from preparation_worker import PreparationWorker
from test_preparation_store import ACTOR, NOW, document, store


def b64(raw): return base64.urlsafe_b64encode(raw).rstrip(b'=').decode()


@pytest.fixture
def signed(store):
    key = Ed25519PrivateKey.generate()
    pairing = Pairing('https://cloud.example', str(uuid.uuid4()), str(uuid.uuid4()), key.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo).decode(), 'test-kid')
    connection_id = str(uuid.uuid4())
    message = {'v': 1, 'type': 'request', 'connection_id': connection_id, 'message_id': str(uuid.uuid4()),
        'request_id': str(uuid.uuid4()), 'created_at': utc_string(NOW), 'store_id': store.read()['_preparation']['store_id'],
        'action': 'program.update', 'payload': {'id': 'service', 'expected_revision': 1,
            'program': {'name': 'Remote', 'time': '', 'items': []}}}
    claims = {'iss': pairing.issuer, 'aud': pairing.device_id, 'sub': ACTOR['id'], 'church_id': pairing.church_id,
        'store_id': message['store_id'], 'connection_id': connection_id, 'action': message['action'],
        'request_id': message['request_id'], 'message_id': message['message_id'],
        'body_sha256': hashlib.sha256(canonical({k: message[k] for k in ('action','request_id','created_at','store_id','payload')})).hexdigest(),
        'role': 'coordinator', 'session_id': str(uuid.uuid4()), 'iat': int(NOW.timestamp()), 'exp': int(NOW.timestamp()) + 10,
        'jti': message['message_id']}
    def sign(claims=claims, header=None, signing_key=key):
        head = b64(canonical(header or {'alg': 'EdDSA', 'typ': 'JWT', 'kid': pairing.key_id}))
        body = b64(canonical(claims))
        unsigned = (head + '.' + body).encode()
        return unsigned.decode() + '.' + b64(signing_key.sign(unsigned))
    message['grant'] = sign()
    return message, claims, pairing, sign


def verifier(pairing, **options): return GrantVerifier(pairing, clock=options.pop('clock', lambda: NOW.timestamp()), **options)


def test_correct_bound_grant_dispatches_once_through_worker(store, signed):
    message, _, pairing, _ = signed
    worker = PreparationWorker(store.path, clock=lambda: NOW)
    try:
        protocol = ProtocolSession(worker, verifier(pairing), message['connection_id'])
        first = asyncio.run(protocol.execute(message))
        second = asyncio.run(protocol.execute(message))
        assert first['ok'] and first == second and first['result']['revision'] == 2
        assert len(store.read()['_preparation']['receipts']) == 1
        assert store.read()['_preparation']['history'][0]['actor'] == ACTOR
    finally: worker.close()


@pytest.mark.parametrize('field', ['iss','aud','sub','church_id','store_id','connection_id','action','request_id',
                                   'message_id','body_sha256','role','session_id','jti'])
def test_authentic_but_wrong_claims_are_rejected(signed, field):
    message, claims, pairing, sign = signed
    changed = {**claims, field: 'wrong'}
    message['grant'] = sign(changed)
    with pytest.raises(PreparationError) as error: verifier(pairing).verify(message, message['connection_id'])
    assert error.value.status == 403


@pytest.mark.parametrize('field', ['action','request_id','created_at','store_id','payload','connection_id'])
def test_body_tampering_or_other_connection_rejected(signed, field):
    message, _, pairing, _ = signed
    message[field] = {'name': 'tampered'} if field == 'payload' else str(uuid.uuid4())
    with pytest.raises(PreparationError): verifier(pairing).verify(message, message['connection_id'])


@pytest.mark.parametrize('header', [{'alg':'HS256','typ':'JWT','kid':'test-kid'},
    {'alg':'none','typ':'JWT','kid':'test-kid'}, {'alg':'EdDSA','typ':'JWT','kid':'new-key'},
    {'alg':'EdDSA','typ':'JWT','kid':'test-kid','jku':'https://attacker.invalid/key'}])
def test_algorithm_key_rotation_and_external_key_headers_rejected(signed, header):
    message, claims, pairing, sign = signed
    message['grant'] = sign(header=header)
    with pytest.raises(PreparationError): verifier(pairing).verify(message, message['connection_id'])


def test_wrong_signing_key_not_trusted(signed):
    message, _, pairing, sign = signed
    message['grant'] = sign(signing_key=Ed25519PrivateKey.generate())
    with pytest.raises(PreparationError): verifier(pairing).verify(message, message['connection_id'])


def test_expiry_and_clock_skew_are_explicit(signed):
    message, _, pairing, _ = signed
    with pytest.raises(PreparationError) as error:
        verifier(pairing, clock=lambda: NOW.timestamp() + 10).verify(message, message['connection_id'])
    assert error.value.code == 'permission_denied'
    for offset in (-31,31):
        with pytest.raises(PreparationError) as error:
            verifier(pairing, clock=lambda: NOW.timestamp()+offset).verify(message, message['connection_id'])
        assert error.value.code == 'protocol_mismatch' and error.value.details['reason'] == 'clock_skew'


def test_viewer_cannot_write_or_expand_grant_lifetime(signed):
    message, claims, pairing, sign = signed
    for changed in ({**claims,'role':'viewer'}, {**claims,'exp':claims['iat']+11}):
        message['grant'] = sign(changed)
        with pytest.raises(PreparationError): verifier(pairing).verify(message, message['connection_id'])


def test_unlink_or_relink_invalidates_even_a_valid_old_grant(signed):
    message, _, pairing, _ = signed
    with pytest.raises(PreparationError):
        verifier(pairing, still_linked=lambda: False).verify(message, message['connection_id'])


def test_grant_is_rechecked_under_store_lock_after_queueing(store, signed):
    message, _, pairing, _ = signed
    reads = [0]
    def still_linked():
        reads[0] += 1
        return reads[0] == 1
    worker = PreparationWorker(store.path, clock=lambda: NOW)
    before = store.path.read_bytes()
    try:
        protocol = ProtocolSession(worker, verifier(pairing, still_linked=still_linked), message['connection_id'])
        response = asyncio.run(protocol.execute(message))
        assert not response['ok'] and response['status'] == 403
        assert store.path.read_bytes() == before
    finally: worker.close()


def test_probe_uses_same_responsive_service_and_store(store, signed):
    message, _, pairing, _ = signed
    worker = PreparationWorker(store.path, clock=lambda: NOW)
    try:
        protocol = ProtocolSession(worker, verifier(pairing), message['connection_id'])
        probe = {'v': 1, 'type': 'probe', 'probe_id': str(uuid.uuid4()), 'connection_id': message['connection_id']}
        response = asyncio.run(protocol.probe(probe))
        assert response['type'] == 'probe_ok' and response['store_id'] == message['store_id']
        assert response['document_revision'] == 1
    finally: worker.close()


@pytest.mark.parametrize('raw', ['{"v":1,"v":2}', '{"number":NaN}', '[]', ' '*(1024*1024+1)])
def test_invalid_frames_rejected(raw):
    with pytest.raises(PreparationError): parse_frame(raw)


def test_concurrent_start_calls_create_one_agent_thread(monkeypatch):
    from cloud_agent import CloudAgent
    agent = CloudAgent()
    monkeypatch.setattr(agent, '_load_config', lambda: {'cloud_enabled': True})
    stop, started = threading.Event(), threading.Event()
    count = []
    def run():
        count.append(1)
        started.set()
        stop.wait(5)
    monkeypatch.setattr(agent, '_run_loop', run)
    try:
        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(lambda _: agent.start(), range(20)))
        assert started.wait(2)
        original = agent._thread
        agent.restart()
        assert agent._thread is original and len(count) == 1
    finally:
        stop.set()
        agent._thread.join(5)
