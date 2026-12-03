"""Atomic, cross-process preparation storage. Call from a native worker, not a hub.

Initialization is an explicit migration, never a side effect of reading. Programs,
metadata and successful-intent receipts share one durable JSON replacement.
"""
from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import time
import uuid

from jsonio import atomic_write_json

MAX_DOCUMENT_BYTES = 32 * 1024 * 1024
MAX_PROGRAM_BYTES = 768 * 1024
MAX_RECEIPTS = 10_000
UTC = timezone.utc


class PreparationError(Exception):
    def __init__(self, status, code, message, **details):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.details = details

    def envelope(self, request_id=None):
        return {"error": {"code": self.code, "message": self.message,
                          "request_id": request_id, "retryable": False, **self.details}}


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False, allow_nan=False).encode("utf-8")


def digest(value):
    return hashlib.sha256(canonical(value)).hexdigest()


def content_digest(document):
    return digest({k: v for k, v in document.items() if k != "_preparation"})


def _unique_object(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise ValueError("duplicate JSON key")
        value[key] = item
    return value


def _nonfinite(value):
    raise ValueError("non-finite JSON number")


def strict_loads(raw):
    return json.loads(raw, object_pairs_hook=_unique_object, parse_constant=_nonfinite)


def utc_string(now):
    return now.astimezone(UTC).isoformat().replace("+00:00", "Z")


def parse_utc(value):
    try:
        if not isinstance(value, str):
            raise ValueError()
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None or parsed.utcoffset() != timedelta(0):
            raise ValueError()
        return parsed.astimezone(UTC)
    except (TypeError, ValueError, OverflowError):
        raise PreparationError(422, "invalid_preparation", "Expected a UTC timestamp.") from None


def valid_id(value):
    return (isinstance(value, str) and 0 < len(value) <= 128
            and not any(ord(c) < 32 or ord(c) == 127 or c in "/\\" for c in value))


def require_uuid(value):
    try:
        return str(uuid.UUID(value)) == value
    except (ValueError, TypeError, AttributeError):
        return False


def require_int(value, minimum=1):
    return type(value) is int and value >= minimum


def validate_document(document):
    """Structural checks also apply to LAN saves/migration, without stripping fields."""
    if not isinstance(document, dict):
        raise PreparationError(422, "invalid_preparation", "Program store must be an object.")
    programs = document.get("service_programs")
    if not isinstance(programs, list) or not programs or len(programs) > 200:
        raise PreparationError(422, "invalid_preparation", "Store requires 1–200 programs.")
    program_ids, item_ids = set(), set()
    for program in programs:
        if not isinstance(program, dict) or not valid_id(program.get("id")):
            raise PreparationError(422, "invalid_preparation", "Invalid program ID.")
        if program["id"] in program_ids:
            raise PreparationError(422, "invalid_preparation", "Duplicate program ID.")
        program_ids.add(program["id"])
        if (not isinstance(program.get("name"), str) or not program["name"].strip() or len(program["name"]) > 200
                or not isinstance(program.get("time", ""), str) or len(program.get("time", "")) > 64):
            raise PreparationError(422, "invalid_preparation", "Invalid stored program name/time.")
        items = program.get("items")
        if not isinstance(items, list) or len(items) > 500:
            raise PreparationError(422, "invalid_preparation", "Program requires at most 500 items.")
        for item in items:
            if not isinstance(item, dict) or not valid_id(item.get("item_id")):
                raise PreparationError(422, "invalid_preparation", "Missing or invalid item ID.")
            item_type = item.get("type", "participant")
            if not isinstance(item_type, str) or not item_type or len(item_type) > 64:
                raise PreparationError(422, "invalid_preparation", "Invalid stored item type.")
            if item["item_id"] in item_ids:
                raise PreparationError(422, "invalid_preparation", "Item IDs must be unique across programs.")
            item_ids.add(item["item_id"])
        if len(canonical(program)) > MAX_PROGRAM_BYTES:
            raise PreparationError(413, "payload_too_large", "Program exceeds 768 KiB.")
    if len(canonical(document)) > MAX_DOCUMENT_BYTES:
        raise PreparationError(413, "store_capacity", "Program store exceeds 32 MiB.")


class PreparationStore:
    def __init__(self, path="data/program.json", *, clock=None, lock_timeout=2.0, sleeper=None):
        self.path = Path(path)
        self.lock_path = self.path.parent / "preparation.lock"
        self.clock = clock or (lambda: datetime.now(UTC))
        self.lock_timeout = lock_timeout
        self.sleep = sleeper or time.sleep

    @contextmanager
    def locked(self):
        # No monkey-patched threading primitives: caller owns native worker dispatch.
        try:
            fd = os.open(self.lock_path, os.O_CREAT | os.O_RDWR, 0o600)
        except OSError:
            raise PreparationError(507, "local_write_failed", "Cannot open preparation lock.") from None
        acquired = False
        try:
            deadline = time.monotonic() + self.lock_timeout
            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    acquired = True
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        raise PreparationError(503, "host_busy", "Preparation store is busy.") from None
                    self.sleep(0.01)
            yield
        finally:
            if acquired:
                fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)

    def _read_raw(self):
        try:
            with self.path.open("rb") as stream:
                raw = stream.read(MAX_DOCUMENT_BYTES + 1)
            if len(raw) > MAX_DOCUMENT_BYTES:
                raise PreparationError(413, "store_capacity", "Program store exceeds 32 MiB.")
            value = strict_loads(raw)
            if not isinstance(value, dict):
                raise ValueError()
            return value
        except (OSError, ValueError, UnicodeError):
            raise PreparationError(503, "store_invalid", "Program store is unreadable; LAN repair required.") from None

    def _validate(self, document):
        try:
            validate_document(document)
            meta = document["_preparation"]
            if not (isinstance(meta, dict) and type(meta["schema_version"]) is int and meta["schema_version"] == 1):
                raise ValueError("invalid metadata")
            if not (require_uuid(meta["store_id"]) and require_int(meta["document_revision"])):
                raise ValueError("invalid metadata")
            if not (isinstance(meta["program_meta"], dict)):
                raise ValueError("invalid metadata")
            if not (isinstance(meta["receipts"], dict) and isinstance(meta["trash"], dict)):
                raise ValueError("invalid metadata")
            if not (isinstance(meta["history"], list)):
                raise ValueError("invalid metadata")
            if type(meta.get("cloud_editing_allowed", True)) is not bool:
                raise ValueError("invalid cloud editing permission")
            if not (set(meta["program_meta"]) == {p["id"] for p in document["service_programs"]}):
                raise ValueError("invalid metadata")
            for entry in meta["program_meta"].values():
                if not (require_int(entry["revision"]) and type(entry["locked"]) is bool):
                    raise ValueError("invalid metadata")
                if not (entry["readiness"] in ("draft", "ready")):
                    raise ValueError("invalid metadata")
                parse_utc(entry["updated_at"])
                if not (entry["updated_by"]["source"] in ("local", "cloud")):
                    raise ValueError("invalid metadata")
                if not (valid_id(entry["updated_by"]["id"])):
                    raise ValueError("invalid metadata")
                if not (isinstance(entry["service_date"], str) and isinstance(entry["service_type"], str)):
                    raise ValueError("invalid metadata")
            selected = meta.get("in_use_program_id")
            if selected is not None and selected not in meta["program_meta"]:
                raise ValueError("invalid active reference")
            for pid, entry in meta["trash"].items():
                if not valid_id(pid) or entry["program"]["id"] != pid or not require_int(entry["trash_revision"]):
                    raise ValueError("invalid trash entry")
                parse_utc(entry["deleted_at"])
                parse_utc(entry["expires_at"])
                if not require_int(entry["meta"]["revision"]):
                    raise ValueError("invalid trash revision")
                validate_document({"service_programs": [entry["program"]]})
            for entry in meta["history"]:
                parse_utc(entry["at"])
                if (not isinstance(entry["program_ids"], list)
                        or not all(valid_id(pid) for pid in entry["program_ids"])
                        or not require_int(entry["document_revision"])
                        or not isinstance(entry["revisions"], dict)
                        or not isinstance(entry["action"], str)
                        or entry["actor"]["source"] not in ("local", "cloud")
                        or not valid_id(entry["actor"]["id"])):
                    raise ValueError("invalid history")
            for entry in meta["receipts"].values():
                parse_utc(entry["created_at"])
                parse_utc(entry["committed_at"])
                if not (isinstance(entry["body_sha256"], str) and len(entry["body_sha256"]) == 64):
                    raise ValueError("invalid metadata")
                if not (isinstance(entry["action"], str) and require_int(entry["status"])):
                    raise ValueError("invalid metadata")
                if not (isinstance(entry["result"], dict)):
                    raise ValueError("invalid metadata")
        except (ValueError, KeyError, TypeError, PreparationError):
            raise PreparationError(503, "store_invalid", "Preparation metadata is invalid; LAN repair required.") from None
        if meta.get("content_digest") != content_digest(document):
            raise PreparationError(503, "store_quarantined", "Program file changed outside preparation; LAN repair required.")

    def read(self):
        with self.locked():
            document = self._read_raw()
            self._validate(document)
            return document

    def _write(self, document):
        validate_document(document)
        try:
            # Compact encoding makes on-disk and enforced canonical size agree.
            atomic_write_json(self.path, document, indent=None, durable=True)
        except (OSError, ValueError, TypeError):
            # Replace may already be visible: never roll back or acknowledge success.
            raise PreparationError(507, "local_write_failed", "Save was not confirmed; reconcile its request receipt.") from None

    def initialize(self, *, expected_digest):
        """Explicit migration after inspection. Existing metadata is never reset."""
        with self.locked():
            document = self._read_raw()
            if "_preparation" in document:
                self._validate(document)
                return document
            if content_digest(document) != expected_digest:
                raise PreparationError(409, "document_conflict", "Store changed since migration inspection.")
            document = deepcopy(document)
            for program in document.get("service_programs", []):
                if not program.get("id"):
                    program["id"] = str(uuid.uuid4())
                for item in program.get("items", []):
                    if not item.get("item_id"):
                        item["item_id"] = str(uuid.uuid4())
            validate_document(document)
            now = utc_string(self.clock())
            document["_preparation"] = {
                "schema_version": 1, "store_id": str(uuid.uuid4()), "document_revision": 1,
                "content_digest": content_digest(document),
                "program_meta": {p["id"]: self.new_program_meta(now, {"source": "local", "id": "lan-operator"})
                                 for p in document["service_programs"]},
                "receipts": {}, "trash": {}, "history": [],
            }
            self._write(document)
            return document

    @staticmethod
    def new_program_meta(now, actor):
        return {"revision": 1, "locked": False, "readiness": "draft", "updated_at": now,
                "updated_by": deepcopy(actor), "service_date": "", "service_type": ""}

    @staticmethod
    def intent_hash(action, request_id, created_at, store_id, payload):
        return digest({"action": action, "request_id": request_id, "created_at": created_at,
                       "store_id": store_id, "payload": payload})

    def request_result(self, actor, request_id, created_at, store_id):
        age = self.clock() - parse_utc(created_at)
        document = self.read()
        if document["_preparation"]["store_id"] != store_id:
            raise PreparationError(409, "store_changed", "Church host changed. Reload to continue.")
        if age > timedelta(days=7):
            return {"state": "expired"}
        receipt = document["_preparation"]["receipts"].get(actor["id"] + ":" + request_id)
        if not receipt or receipt["created_at"] != created_at:
            return {"state": "not_found"}
        return {"state": "committed", "status": receipt["status"], "result": deepcopy(receipt["result"])}

    def mutate(self, *, action, actor, request_id, created_at, store_id, payload,
               apply, authorize=None):
        """apply(doc, now) -> (status, result, event); it checks revisions/locks.

        authorize is re-run *inside* the critical section (grant expiry/bindings).
        Event is returned after commit; emit it only after this method releases lock.
        Duplicate intents return their original status/result and no new event.
        """
        if (not valid_id(actor.get("id")) or actor.get("source") not in ("local", "cloud")
                or (actor["source"] == "local" and actor["id"] != "lan-operator")
                or (actor["source"] == "cloud" and not require_uuid(actor["id"]))):
            raise PreparationError(403, "permission_denied", "Invalid preparation actor.")
        try:
            parsed_id = uuid.UUID(request_id)
            if parsed_id.version != 4 or str(parsed_id) != request_id:
                raise ValueError()
        except (ValueError, TypeError, AttributeError):
            raise PreparationError(422, "invalid_preparation", "Expected a UUIDv4 request ID.") from None
        timestamp = parse_utc(created_at)
        try:
            body_hash = self.intent_hash(action, request_id, created_at, store_id, payload)
        except (ValueError, TypeError, UnicodeError):
            raise PreparationError(422, "invalid_preparation", "Invalid JSON intent.") from None
        with self.locked():
            document = self._read_raw()
            self._validate(document)
            if authorize:
                authorize()
            now = self.clock()
            if timestamp > now + timedelta(seconds=30):
                raise PreparationError(422, "invalid_preparation", "Request timestamp is in the future.")
            meta = document["_preparation"]
            if meta["store_id"] != store_id:
                raise PreparationError(409, "store_changed", "Church host changed. Reload to continue.")
            key = actor["id"] + ":" + request_id
            receipt = meta["receipts"].get(key)
            if receipt and now - parse_utc(receipt["created_at"]) <= timedelta(days=7):
                if receipt["body_sha256"] != body_hash:
                    raise PreparationError(409, "idempotency_conflict", "Request ID was used for a different intent.")
                return receipt["status"], deepcopy(receipt["result"]), None
            if now - timestamp > timedelta(hours=24):
                raise PreparationError(410, "request_expired", "Request is too old to execute.")
            # Expired bookkeeping may be pruned only as part of a successful commit.
            meta["receipts"] = {k: v for k, v in meta["receipts"].items()
                                if now - parse_utc(v["created_at"]) <= timedelta(days=7)}
            if len(meta["receipts"]) >= MAX_RECEIPTS:
                raise PreparationError(429, "request_capacity", "Receipt storage is full; retry after retention expires.")
            status, result, event = apply(document, utc_string(now))
            meta["content_digest"] = content_digest(document)
            meta["receipts"][key] = {"action": action, "body_sha256": body_hash,
                "created_at": created_at, "committed_at": utc_string(now), "status": status, "result": deepcopy(result)}
            self._write(document)
        return status, result, event

    def write_legacy(self, document):
        """Guard old writers with the SAME lock; never overwrite migrated metadata."""
        with self.locked():
            if self.path.exists() and "_preparation" in self._read_raw():
                raise PreparationError(410, "legacy_sync_disabled", "Legacy writes cannot replace a preparation store.")
            try:
                atomic_write_json(self.path, {k: v for k, v in document.items() if k != "_preparation"}, durable=True)
            except (OSError, ValueError, TypeError):
                raise PreparationError(507, "local_write_failed", "Legacy save was not confirmed.") from None
