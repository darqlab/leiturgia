from copy import deepcopy
import uuid
import pytest
from preparation_service import PreparationService
from preparation_store import PreparationError, PreparationStore
from preparation_worker import PreparationWorker
from test_preparation_store import ACTOR, NOW, document, store, intent, payload


def local_body(store):
    doc = store.read()
    return {"church": doc["church"], "service_programs": [
        {k: deepcopy(p[k]) for k in ("id", "name", "time", "items")} for p in doc["service_programs"]]}


def local_intent(store):
    return {k: v for k, v in intent(store).items() if k in {"store_id", "request_id", "created_at"}}


def test_stale_lan_document_cannot_replace_cloud_commit(store):
    body = local_body(store)
    # Form includes supported fields only, not unknown stored extensions.
    del body["service_programs"][0]["items"][0]["extension"]
    service = PreparationService(store)
    service.execute("program.update", payload(), **intent(store))
    before = store.path.read_bytes()
    with pytest.raises(PreparationError) as error:
        service.save_document(body, expected_document_revision=1, **local_intent(store))
    assert error.value.code == "document_conflict" and store.path.read_bytes() == before
    assert store.read()["service_programs"][0]["items"][0]["participant"] == "Ana"


def test_lan_merge_preserves_hidden_fields_and_ignores_caller_metadata(store):
    body = local_body(store)
    del body["service_programs"][0]["items"][0]["extension"]
    body["service_programs"][0]["items"][0]["participant"] = "New operator entry"
    body["_preparation"] = {"document_revision": 9000, "store_id": "forged"}
    saved = PreparationService(store).save_document(body, expected_document_revision=1, **local_intent(store))
    doc = store.read()
    assert saved[1]["document_revision"] == 2 and saved[1]["revisions"] == {"service": 2}
    assert doc["root_extension"] == {"keep": True} and doc["service_programs"][0]["extension"] == 5
    assert doc["service_programs"][0]["items"][0]["extension"] == {"keep": 7}
    assert doc["_preparation"]["store_id"] != "forged"


def test_legacy_writer_cannot_replace_initialized_store(store):
    before = store.path.read_bytes()
    with pytest.raises(PreparationError) as error:
        store.write_legacy({"service_programs": []})
    assert error.value.code == "legacy_sync_disabled" and store.path.read_bytes() == before


def test_legacy_uninitialized_store_keeps_local_operation(tmp_path, document):
    path = tmp_path / "program.json"
    store = PreparationStore(path)
    store.write_legacy(document)
    assert path.exists() and b'_preparation' not in path.read_bytes()


def test_lan_add_retry_uses_same_receipt_and_revision_precondition(store):
    service, params, new_id = PreparationService(store), local_intent(store), str(uuid.uuid4())
    body = {"id": new_id, "program": {"name": "New", "time": "", "items": []}}
    first = service.execute_lan("program.create", body, expected_document_revision=1, **params)
    assert service.execute_lan("program.create", body, expected_document_revision=1, **params)[:2] == first[:2]
    assert len(store.read()["service_programs"]) == 3
    with pytest.raises(PreparationError) as error:
        service.execute_lan("program.delete", {"id": new_id}, expected_document_revision=1, **local_intent(store))
    assert error.value.code == "document_conflict"


def test_worker_serializes_commands_and_emits_metadata_only(store):
    worker = PreparationWorker(store.path, clock=lambda: NOW)
    try:
        result = worker.call("execute", "program.update", payload(), **intent(store))
        event = worker.events.get(timeout=1)
        assert result[1]["revision"] == 2 and event["document_revision"] == 2
        assert "program" not in event and "items" not in event
        with pytest.raises(PreparationError): worker.call("shell", "whoami")
        assert worker.call("execute", "revision.get", {}, actor=ACTOR)[1]["document_revision"] == 2
    finally:
        worker.close()
