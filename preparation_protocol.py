"""Pinned Ed25519 grants and strictly preparation-only local dispatch."""
import base64
from dataclasses import dataclass
import hashlib
import json
import re
import time
from urllib.parse import urlsplit
import uuid

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from preparation_service import READ_ACTIONS, WRITE_ACTIONS
from preparation_store import PreparationError, canonical, strict_loads, parse_utc

MAX_FRAME_BYTES = 1024 * 1024


def _uuid(value):
    try:
        return str(uuid.UUID(value)) == value
    except (ValueError, TypeError, AttributeError):
        return False


def parse_frame(raw):
    if len(raw.encode('utf-8') if isinstance(raw, str) else raw) > MAX_FRAME_BYTES:
        raise PreparationError(413, 'payload_too_large', 'Preparation frame exceeds 1 MiB.')
    try:
        value = strict_loads(raw)
    except (ValueError, UnicodeError, RecursionError):
        raise PreparationError(422, 'invalid_preparation', 'Invalid preparation JSON.') from None
    if not isinstance(value, dict):
        raise PreparationError(422, 'invalid_preparation', 'Preparation frame must be an object.')
    return value


def _decode(value):
    if not isinstance(value, str) or not re.fullmatch('[A-Za-z0-9_-]+', value):
        raise ValueError('Invalid base64url')
    return base64.b64decode(value + '=' * (-len(value) % 4), altchars=b'-_', validate=True)


@dataclass(frozen=True)
class Pairing:
    issuer: str
    church_id: str
    device_id: str
    public_key: str
    key_id: str

    def validate(self, *, test_mode=False):
        parsed = urlsplit(self.issuer)
        if ((parsed.scheme != 'https' and not (test_mode and parsed.scheme == 'http')) or not parsed.hostname
                or parsed.username or parsed.password or parsed.query or parsed.fragment or parsed.path not in ('', '/')):
            raise ValueError('Pairing requires the approved HTTPS cloud base URL')
        if not _uuid(self.church_id) or not _uuid(self.device_id) or not isinstance(self.key_id, str) or not 1 <= len(self.key_id) <= 128:
            raise ValueError('Invalid paired identity')
        key = serialization.load_pem_public_key(self.public_key.encode('ascii'))
        if not isinstance(key, Ed25519PublicKey):
            raise ValueError('Pairing requires an Ed25519 public key')
        return key


class GrantVerifier:
    def __init__(self, pairing, *, test_mode=False, clock=time.time, still_linked=None):
        self.pairing, self.clock, self.still_linked = pairing, clock, still_linked
        self.key = pairing.validate(test_mode=test_mode)

    def verify(self, message, connection_id):
        required = {'v', 'type', 'connection_id', 'message_id', 'request_id', 'created_at', 'store_id', 'action', 'payload', 'grant'}
        try:
            if (set(message) != required or type(message['v']) is not int or message['v'] != 1
                    or message['type'] != 'request' or message['connection_id'] != connection_id
                    or not all(_uuid(message[field]) for field in ('connection_id', 'message_id', 'request_id', 'store_id'))
                    or message['action'] not in READ_ACTIONS | WRITE_ACTIONS or not isinstance(message['payload'], dict)):
                raise ValueError()
            parse_utc(message['created_at'])
            if self.still_linked and not self.still_linked():
                raise ValueError()
            grant = message['grant']
            if not isinstance(grant, str) or len(grant) > 16_384:
                raise ValueError()
            head, body, signature = grant.split('.')
            header, claims = strict_loads(_decode(head)), strict_loads(_decode(body))
            if header != {'alg': 'EdDSA', 'typ': 'JWT', 'kid': self.pairing.key_id}:
                raise ValueError()
            self.key.verify(_decode(signature), (head + '.' + body).encode('ascii'))
            claim_fields = {'iss','aud','sub','church_id','store_id','connection_id','action','request_id','message_id',
                            'body_sha256','role','session_id','iat','exp','jti'}
            if not isinstance(claims, dict) or set(claims) != claim_fields:
                raise ValueError()
            if (claims['iss'] != self.pairing.issuer.rstrip('/') or claims['aud'] != self.pairing.device_id
                    or claims['church_id'] != self.pairing.church_id or not _uuid(claims['sub']) or not _uuid(claims['session_id'])
                    or claims['jti'] != message['message_id'] or claims['role'] not in ('viewer', 'coordinator', 'admin')
                    or (message['action'] in WRITE_ACTIONS and claims['role'] == 'viewer')):
                raise ValueError()
            for field in ('store_id', 'connection_id', 'action', 'request_id', 'message_id'):
                if claims[field] != message[field]:
                    raise ValueError()
            intent = {field: message[field] for field in ('action', 'request_id', 'created_at', 'store_id', 'payload')}
            if claims['body_sha256'] != hashlib.sha256(canonical(intent)).hexdigest():
                raise ValueError()
            if type(claims['iat']) is not int or type(claims['exp']) is not int or claims['exp'] - claims['iat'] != 10:
                raise ValueError()
            if abs(self.clock() - claims['iat']) > 30:
                raise PreparationError(503, 'protocol_mismatch', 'Host/cloud clock skew exceeds 30 seconds.', reason='clock_skew')
            if self.clock() >= claims['exp']:
                raise ValueError()
            return claims
        except PreparationError:
            raise
        except (ValueError, TypeError, KeyError, AttributeError, UnicodeError, InvalidSignature, RecursionError):
            raise PreparationError(403, 'permission_denied', 'Invalid, expired or unpaired preparation grant.') from None


class ProtocolSession:
    def __init__(self, worker, verifier, connection_id):
        if not _uuid(connection_id):
            raise ValueError('Invalid connection identity')
        self.worker, self.verifier, self.connection_id = worker, verifier, connection_id

    async def execute(self, message):
        response = {'v': 1, 'type': 'response', 'connection_id': self.connection_id,
                    'message_id': message.get('message_id'), 'request_id': message.get('request_id')}
        try:
            actor = self.verifier.verify(message, self.connection_id)
            status, result, _ = await self.worker.async_call('execute', message['action'], message['payload'],
                actor={'source': 'cloud', 'id': actor['sub']}, role=actor['role'], store_id=message['store_id'],
                request_id=message['request_id'], created_at=message['created_at'],
                authorize=lambda: self.verifier.verify(message, self.connection_id))
            return {**response, 'ok': True, 'status': status, 'result': result}
        except PreparationError as error:
            return {**response, 'ok': False, 'status': error.status, 'error': error.envelope(message.get('request_id'))}

    async def probe(self, message):
        if (set(message) != {'v', 'type', 'probe_id', 'connection_id'} or message['connection_id'] != self.connection_id
                or not _uuid(message['probe_id']) or message['type'] != 'probe' or type(message['v']) is not int or message['v'] != 1):
            raise PreparationError(403, 'permission_denied', 'Invalid host probe.')
        document = await self.worker.async_call('read')
        meta = document['_preparation']
        return {'v': 1, 'type': 'probe_ok', 'probe_id': message['probe_id'], 'connection_id': self.connection_id,
                'store_id': meta['store_id'], 'document_revision': meta['document_revision']}
