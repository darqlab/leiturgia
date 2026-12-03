"""Preparation-only operations. No imports of projection, timer, media or Flask.

This synchronous boundary must run in a native worker. Transport authenticates
before entry and supplies authorize to revalidate grants under the file lock.
"""
from copy import deepcopy
from datetime import timedelta

from preparation_schema import catalog, merge_program, new_uuid, object_fields, invalid
from preparation_store import PreparationError, PreparationStore, parse_utc, require_int, utc_string, valid_id, require_uuid

READ_ACTIONS = {"program.list", "program.get", "revision.get", "catalog.list", "request.get",
                "trash.list", "history.list"}
WRITE_ACTIONS = {"program.create", "program.update", "program.delete", "program.reorder",
                 "program.duplicate", "program.readiness", "program.restore"}


class PreparationService:
    def __init__(self, store):
        self.store = store

    @staticmethod
    def _program(document, program_id):
        for program in document["service_programs"]:
            if program["id"] == program_id:
                return program
        raise PreparationError(404, "program_not_found", "Program not found.")

    @staticmethod
    def _in_use(document):
        return document["_preparation"].get("in_use_program_id")

    @classmethod
    def detail(cls, document, program_id):
        program = cls._program(document, program_id)
        meta = document["_preparation"]
        return {"store_id": meta["store_id"], "document_revision": meta["document_revision"],
                "cloud_editing_allowed": meta.get("cloud_editing_allowed", True),
                "program": deepcopy(program), **deepcopy(meta["program_meta"][program_id]),
                "in_use": cls._in_use(document) == program_id}

    @classmethod
    def listing(cls, document):
        meta = document["_preparation"]
        return {"store_id": meta["store_id"], "document_revision": meta["document_revision"],
                "cloud_editing_allowed": meta.get("cloud_editing_allowed", True),
                "context": {key: deepcopy(document.get(key, "")) for key in ("church", "date", "pianist", "song_leader")},
                "programs": [{"id": p["id"], "name": p.get("name", ""), "time": p.get("time", ""),
                              "item_count": len(p["items"]), **deepcopy(meta["program_meta"][p["id"]]),
                              "in_use": cls._in_use(document) == p["id"]} for p in document["service_programs"]]}

    @staticmethod
    def _expected(actual, expected, *, document=False):
        if expected is None:
            raise PreparationError(428, "precondition_required", "A current preparation revision is required.")
        if not require_int(expected):
            invalid("Revision must be a positive integer.")
        if actual != expected:
            raise PreparationError(409, "document_conflict" if document else "revision_conflict",
                                   "Program changed. Review the latest version.", current_revision=actual)

    def execute(self, action, payload, *, actor, role="viewer", store_id=None,
                request_id=None, created_at=None, authorize=None):
        if not isinstance(action, str) or action not in READ_ACTIONS | WRITE_ACTIONS:
            raise PreparationError(403, "permission_denied", "Action is outside preparation permissions.")
        if not isinstance(payload, dict):
            invalid("Preparation payload must be an object.")
        if "id" in payload and not valid_id(payload["id"]):
            invalid("Invalid program ID.")
        if role not in ("viewer", "coordinator", "admin") or (action in WRITE_ACTIONS and role == "viewer"):
            raise PreparationError(403, "permission_denied", "Preparation role cannot perform this action.")
        if action in READ_ACTIONS:
            with self.store.locked():
                document = self.store._read_raw()
                self.store._validate(document)
                if authorize:
                    authorize()
                meta = document["_preparation"]
                if store_id is not None and store_id != meta["store_id"]:
                    raise PreparationError(409, "store_changed", "Church host changed. Reload to continue.")
                result = self._read(action, payload, document, actor)
            return 200, result, None
        if not store_id or not request_id or not created_at:
            raise PreparationError(428, "precondition_required", "Store and request metadata are required.")
        return self.store.mutate(action=action, actor=actor, store_id=store_id,
            request_id=request_id, created_at=created_at, payload=payload, authorize=authorize,
            apply=lambda doc, now: self._apply(action, payload, doc, now, actor, request_id))

    def _read(self, action, payload, document, actor):
        meta = document["_preparation"]
        if action == "program.list":
            object_fields(payload, set())
            return self.listing(document)
        if action == "revision.get":
            object_fields(payload, set())
            return {"store_id": meta["store_id"], "document_revision": meta["document_revision"],
                    "cloud_editing_allowed": meta.get("cloud_editing_allowed", True),
                    "in_use_program_id": self._in_use(document)}
        if action == "program.get":
            object_fields(payload, {"id"}, {"id"})
            return self.detail(document, payload["id"])
        if action == "catalog.list":
            object_fields(payload, {"kind", "lang", "offset", "limit", "query"}, {"kind"})
            return catalog(document, **payload)
        if action == "request.get":
            object_fields(payload, {"request_id", "created_at"}, {"request_id", "created_at"})
            if not require_uuid(payload['request_id']):
                invalid('Invalid request ID.')
            age = self.store.clock() - parse_utc(payload["created_at"])
            if age > timedelta(days=7):
                return {"state": "expired"}
            receipt = meta["receipts"].get(actor["id"] + ":" + payload["request_id"])
            if not receipt or receipt["created_at"] != payload["created_at"]:
                return {"state": "not_found"}
            return {"state": "committed", "status": receipt["status"], "result": deepcopy(receipt["result"])}
        if action == "trash.list":
            object_fields(payload, set())
            return {"entries": [{"id": pid, "name": entry["program"].get("name", ""),
                    "trash_revision": entry["trash_revision"], "deleted_at": entry["deleted_at"],
                    "expires_at": entry["expires_at"]} for pid, entry in meta["trash"].items()
                    if parse_utc(entry["expires_at"]) > self.store.clock()]}
        object_fields(payload, {"id"}, {"id"})
        return {"entries": [deepcopy(entry) for entry in meta["history"] if payload["id"] in entry["program_ids"]
                            and self.store.clock() - parse_utc(entry["at"]) <= timedelta(days=90)]}

    @staticmethod
    def _event(document, ids, request_id, source, kind):
        meta = document["_preparation"]
        return {"v": 1, "type": "changed", "store_id": meta["store_id"],
                "document_revision": meta["document_revision"], "program_ids": ids,
                "cloud_editing_allowed": meta.get("cloud_editing_allowed", True),
                "request_id": request_id, "source": source, "kind": kind}

    def _apply(self, action, payload, document, now, actor, request_id):
        meta = document["_preparation"]
        remote = actor["source"] == "cloud"
        if remote and not meta.get("cloud_editing_allowed", True):
            raise PreparationError(423, "cloud_editing_blocked", "Cloud editing is blocked by the local operator.")
        status, kind = 200, "content"
        program_id = payload.get("id") if isinstance(payload, dict) else None
        if action in {"program.update", "program.delete", "program.duplicate", "program.readiness", "lock.set"}:
            allowed = {"id", "expected_revision"}
            allowed |= {"program"} if action == "program.update" else set()
            allowed |= {"new_id", "name"} if action == "program.duplicate" else set()
            allowed |= {"readiness"} if action == "program.readiness" else set()
            allowed |= {"locked"} if action == "lock.set" else set()
            object_fields(payload, allowed, allowed)
            original = self._program(document, program_id)
            pm = meta["program_meta"][program_id]
            self._expected(pm["revision"], payload["expected_revision"])
            if remote and pm["locked"]:
                raise PreparationError(423, "program_locked", "Locked by the local operator.")
        if action == "program.create":
            object_fields(payload, {"id", "program"}, {"id", "program"})
            program = merge_program(document, program_id, payload["program"], creating=True, followups=True)
            document["service_programs"].append(program)
            meta["program_meta"][program_id] = self.store.new_program_meta(now, actor)
            status, ids = 201, [program_id]
        elif action == "program.update":
            program = merge_program(document, program_id, payload["program"], followups=True)
            document["service_programs"] = [program if p["id"] == program_id else p for p in document["service_programs"]]
            pm["revision"] += 1
            pm["readiness"] = "draft"
            ids = [program_id]
        elif action == "program.delete":
            if len(document["service_programs"]) <= 1:
                raise PreparationError(409, "last_program", "Keep at least one program.")
            if remote and self._in_use(document) == program_id:
                raise PreparationError(409, "active_program", "The selected live program cannot be deleted.")
            meta["trash"] = {pid: entry for pid, entry in meta["trash"].items()
                             if parse_utc(entry["expires_at"]) > parse_utc(now)}
            if len(meta["trash"]) >= 100:
                raise PreparationError(413, "store_capacity", "Recently deleted is full.")
            meta["trash"][program_id] = {"program": deepcopy(original), "meta": deepcopy(pm),
                "trash_revision": pm["revision"] + 1, "deleted_at": now, "deleted_by": deepcopy(actor),
                "expires_at": utc_string(parse_utc(now) + timedelta(days=30))}
            document["service_programs"] = [p for p in document["service_programs"] if p["id"] != program_id]
            del meta["program_meta"][program_id]
            if self._in_use(document) == program_id:
                meta["in_use_program_id"] = None
            ids, kind = [program_id], "delete"
        elif action == "program.reorder":
            object_fields(payload, {"expected_document_revision", "ids"}, {"expected_document_revision", "ids"})
            self._expected(meta["document_revision"], payload["expected_document_revision"], document=True)
            old = [p["id"] for p in document["service_programs"]]
            order = payload["ids"]
            if (not isinstance(order, list) or any(not isinstance(v, str) for v in order)
                    or len(order) != len(old) or set(order) != set(old)):
                invalid("Program order must include every program exactly once.")
            ids = [pid for index, pid in enumerate(order) if pid != old[index]]
            if remote and any(meta["program_meta"][pid]["locked"] for pid in ids):
                raise PreparationError(423, "program_locked", "A locked program would move.")
            by_id = {p["id"]: p for p in document["service_programs"]}
            document["service_programs"] = [by_id[pid] for pid in order]
            for pid in ids:
                meta["program_meta"][pid]["revision"] += 1
                meta["program_meta"][pid]["readiness"] = "draft"
        elif action == "program.duplicate":
            program_id = new_uuid(payload["new_id"])
            if program_id in meta["program_meta"] or program_id in meta["trash"]:
                raise PreparationError(409, "id_exists", "Program ID already exists.")
            from preparation_schema import text
            from uuid import uuid4
            program = deepcopy(original)
            program["id"] = program_id
            program["name"] = text(payload["name"], "program name", 200, nonempty=True).strip()
            for item in program["items"]:
                item["item_id"] = str(uuid4())
            document["service_programs"].append(program)
            meta["program_meta"][program_id] = self.store.new_program_meta(now, actor)
            for field in ("service_date", "service_type"):
                meta["program_meta"][program_id][field] = pm[field]
            status, ids = 201, [program_id]
        elif action == "program.readiness":
            if payload["readiness"] not in ("draft", "ready"):
                invalid("Readiness must be draft or ready.")
            pm["readiness"] = payload["readiness"]
            pm["revision"] += 1
            ids = [program_id]
        elif action == "program.restore":
            object_fields(payload, {"id", "expected_trash_revision"}, {"id", "expected_trash_revision"})
            entry = meta["trash"].get(program_id)
            if entry is None or parse_utc(entry["expires_at"]) <= parse_utc(now):
                raise PreparationError(410, "trash_expired", "Deleted program is no longer retained.")
            self._expected(entry["trash_revision"], payload["expected_trash_revision"])
            if program_id in meta["program_meta"]:
                raise PreparationError(409, "id_exists", "Program ID already exists.")
            document["service_programs"].append(deepcopy(entry["program"]))
            restored = self.store.new_program_meta(now, actor)
            restored["revision"] = entry["meta"]["revision"] + 1
            for field in ("service_date", "service_type"):
                restored[field] = entry["meta"][field]
            meta["program_meta"][program_id] = restored
            del meta["trash"][program_id]
            ids, kind = [program_id], "restore"
        elif action == "lock.set":
            if remote:
                raise PreparationError(403, "permission_denied", "Only LAN operators can set locks.")
            if type(payload["locked"]) is not bool:
                invalid("Locked must be boolean.")
            pm["locked"] = payload["locked"]
            pm["revision"] += 1
            ids, kind = [program_id], "lock"
        else:
            raise PreparationError(403, "permission_denied", "Unsupported preparation action.")
        if action in ("program.create", "program.update"):
            for field in ("service_date", "service_type"):
                if field in payload["program"]:
                    meta["program_meta"][program_id][field] = payload["program"][field].strip()
        meta["document_revision"] += 1
        for pid in ids:
            if pid in meta["program_meta"]:
                meta["program_meta"][pid].update(updated_at=now, updated_by=deepcopy(actor))
        history = {"action": action, "program_ids": ids, "document_revision": meta["document_revision"],
                   "revisions": {pid: meta["program_meta"][pid]["revision"] for pid in ids if pid in meta["program_meta"]},
                   "actor": deepcopy(actor), "at": now, "request_id": request_id}
        meta["history"] = [entry for entry in meta["history"]
                           if parse_utc(now) - parse_utc(entry["at"]) <= timedelta(days=90)][-9999:] + [history]
        if action == "program.delete":
            result = {"id": program_id, "deleted": True, "document_revision": meta["document_revision"]}
        elif action == "program.reorder":
            result = {"document_revision": meta["document_revision"], "ids": payload["ids"]}
        else:
            result = self.detail(document, program_id)
        return status, result, self._event(document, ids, request_id, actor["source"], kind)

    def set_lock(self, program_id, *, expected_revision, locked, **intent):
        """LAN-only entry point; deliberately absent from remote action allowlist."""
        if not valid_id(program_id):
            invalid("Invalid program ID.")
        actor = {"source": "local", "id": "lan-operator"}
        payload = {"id": program_id, "expected_revision": expected_revision, "locked": locked}
        return self.store.mutate(action="lock.set", actor=actor, payload=payload, **intent,
            apply=lambda doc, now: self._apply("lock.set", payload, doc, now, actor, intent["request_id"]))

    def set_live_program(self, program_id):
        """Internal LAN call: serialize active selection with delete. No live outputs."""
        with self.store.locked():
            document = self.store._read_raw()
            self.store._validate(document)
            if program_id is not None:
                self._program(document, program_id)
            document["_preparation"]["in_use_program_id"] = program_id
            self.store._write(document)
        return self._event(document, [program_id] if program_id else [], None, "local", "availability")

    def set_cloud_editing(self, allowed, *, store_id, request_id, created_at):
        """LAN-only host permission, serialized against every remote commit."""
        if type(allowed) is not bool:
            invalid("Cloud editing permission must be a boolean.")
        actor = {"source": "local", "id": "lan-operator"}
        def apply(document, now):
            meta = document["_preparation"]
            meta["cloud_editing_allowed"] = allowed
            # The single host switch replaces older per-program UI locks.
            if allowed:
                for pm in meta["program_meta"].values():
                    if pm["locked"]:
                        pm["locked"] = False
                        pm["revision"] += 1
            meta["document_revision"] += 1
            result = {"store_id": meta["store_id"], "document_revision": meta["document_revision"],
                      "cloud_editing_allowed": allowed}
            return 200, result, self._event(document, list(meta["program_meta"]), request_id, "local", "permission")
        return self.store.mutate(action="cloud_editing.set", actor=actor, payload={"allowed": allowed},
            store_id=store_id, request_id=request_id, created_at=created_at, apply=apply)

    def save_document(self, incoming, *, expected_document_revision, store_id, request_id, created_at):
        """LAN full-document adapter; checks revision before merging ANY collected fields."""
        from preparation_schema import merge_local_document
        actor = {"source": "local", "id": "lan-operator"}
        payload = {"expected_document_revision": expected_document_revision, "document": incoming}
        def apply(document, now):
            meta = document["_preparation"]
            self._expected(meta["document_revision"], expected_document_revision, document=True)
            merged = merge_local_document(document, incoming)
            old = {p["id"]: p for p in document["service_programs"]}
            new = {p["id"]: p for p in merged["service_programs"]}
            removed = set(old) - set(new)
            if self._in_use(document) in removed:
                meta["in_use_program_id"] = None
            meta["trash"] = {pid: entry for pid, entry in meta["trash"].items()
                             if parse_utc(entry["expires_at"]) > parse_utc(now)}
            if len(meta["trash"]) + len(removed) > 100:
                raise PreparationError(413, "store_capacity", "Recently deleted is full.")
            old_order, new_order = list(old), list(new)
            changed = [pid for pid in new if pid not in old or new[pid] != old[pid]
                       or old_order.index(pid) != new_order.index(pid)]
            for pid in removed:
                pm = meta["program_meta"].pop(pid)
                meta["trash"][pid] = {"program": deepcopy(old[pid]), "meta": deepcopy(pm),
                    "trash_revision": pm["revision"] + 1, "deleted_at": now, "deleted_by": actor,
                    "expires_at": utc_string(parse_utc(now) + timedelta(days=30))}
            for pid in changed:
                if pid in meta["program_meta"]:
                    pm = meta["program_meta"][pid]
                    pm["revision"] += 1
                    pm.update(readiness="draft", updated_at=now, updated_by=actor)
                else:
                    meta["program_meta"][pid] = self.store.new_program_meta(now, actor)
            document.clear()
            document.update(merged)
            # merged contains a deep copy of old metadata; use the updated original.
            document["_preparation"] = meta
            meta["document_revision"] += 1
            affected = changed + sorted(removed)
            meta["history"] = [entry for entry in meta["history"]
                               if parse_utc(now) - parse_utc(entry["at"]) <= timedelta(days=90)][-9999:] + [{
                "action": "document.save", "program_ids": affected, "document_revision": meta["document_revision"],
                "revisions": {pid: meta["program_meta"][pid]["revision"] for pid in changed},
                "actor": actor, "at": now, "request_id": request_id}]
            result = {"status": "saved", "store_id": store_id, "document_revision": meta["document_revision"],
                      "revisions": {pid: meta["program_meta"][pid]["revision"] for pid in changed}}
            return 200, result, self._event(document, affected, request_id, "local", "content")
        return self.store.mutate(action="document.save", actor=actor, payload=payload, store_id=store_id,
                                 request_id=request_id, created_at=created_at, apply=apply)

    def execute_lan(self, action, payload, *, expected_document_revision, store_id, request_id, created_at):
        """LAN add/delete with document precondition and stable minimal intent hash."""
        if action not in {"program.create", "program.delete"}:
            raise PreparationError(403, "permission_denied", "Unsupported LAN operation.")
        actor = {"source": "local", "id": "lan-operator"}
        intent_payload = {"expected_document_revision": expected_document_revision, "payload": payload}
        def apply(document, now):
            self._expected(document["_preparation"]["document_revision"], expected_document_revision, document=True)
            body = deepcopy(payload)
            if action == "program.delete":
                self._program(document, body.get("id"))
                body["expected_revision"] = document["_preparation"]["program_meta"][body["id"]]["revision"]
            return self._apply(action, body, document, now, actor, request_id)
        return self.store.mutate(action="lan." + action, actor=actor, payload=intent_payload,
            store_id=store_id, request_id=request_id, created_at=created_at, apply=apply)
