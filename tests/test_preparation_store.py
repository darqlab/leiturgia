from datetime import datetime, timedelta, timezone
import json
import multiprocessing
import subprocess
import sys
import uuid

import pytest
import jsonio
import preparation_store as storage
from preparation_service import PreparationService
from preparation_store import PreparationError, PreparationStore, canonical, content_digest, utc_string

NOW = datetime(2026, 11, 30, 8, tzinfo=timezone.utc)
ACTOR = {"source": "cloud", "id": "16a99fd4-77a4-4b85-96ce-165a53359dda"}


@pytest.fixture
def document():
    return {"church": "Test Church", "date": "", "root_extension": {"keep": True},
        "service_programs": [{"id": "service", "name": "Service", "time": "10:00", "extension": 5,
            "items": [{"item_id": "speaker", "type": "participant", "title": "Prayer",
                       "participant": "José", "extension": {"keep": 7}}]},
            {"id": "second", "name": "Second", "time": "", "items": []}]}


@pytest.fixture
def store(tmp_path, document):
    path = tmp_path / "program.json"
    path.write_bytes(canonical(document))
    store = PreparationStore(path, clock=lambda: NOW)
    store.initialize(expected_digest=content_digest(document))
    return store


def intent(store, **overrides):
    return {"actor": ACTOR, "role": "coordinator", "store_id": store.read()["_preparation"]["store_id"],
            "request_id": str(uuid.uuid4()), "created_at": utc_string(NOW), **overrides}


def payload(name="Changed", revision=1):
    return {"id": "service", "expected_revision": revision, "program": {"name": name, "time": "10:00", "items": [
        {"item_id": "speaker", "type": "participant", "title": "Prayer", "participant": "Ana"}]}}


def test_initialize_preserves_ids_unknown_fields_and_repeated_initialization(store, document):
    result = store.read()
    assert {k: v for k, v in result.items() if k != "_preparation"} == document
    assert result["_preparation"]["document_revision"] == 1
    assert store.initialize(expected_digest="already-initialized") == result


def test_explicit_initialization_assigns_missing_ids_once(tmp_path, document):
    del document["service_programs"][0]["items"][0]["item_id"]
    path = tmp_path / "program.json"
    path.write_bytes(canonical(document))
    store = PreparationStore(path)
    with pytest.raises(PreparationError, match="metadata"):
        store.read()
    first = store.initialize(expected_digest=content_digest(document))
    assert uuid.UUID(first["service_programs"][0]["items"][0]["item_id"]).version == 4
    assert first == store.read()


def test_changed_inspected_source_rejects_migration(tmp_path, document):
    path = tmp_path / "program.json"
    path.write_bytes(canonical(document))
    with pytest.raises(PreparationError) as error:
        PreparationStore(path).initialize(expected_digest="outdated")
    assert error.value.code == "document_conflict"
    assert json.loads(path.read_bytes()) == document


@pytest.mark.parametrize("damage", ["remove", "revision", "schema", "receipts", "manual_content", "program_meta"])
def test_corrupt_or_manual_changes_fail_closed(store, damage):
    doc = store.read()
    if damage == "remove": del doc["_preparation"]
    elif damage == "revision": doc["_preparation"]["document_revision"] = True
    elif damage == "schema": doc["_preparation"]["schema_version"] = 99
    elif damage == "receipts": doc["_preparation"]["receipts"] = {"bad": {}}
    elif damage == "program_meta": doc["_preparation"]["program_meta"] = {}
    else: doc["service_programs"][0]["name"] = "Manual edit"
    store.path.write_bytes(canonical(doc))
    with pytest.raises(PreparationError) as error:
        store.read()
    assert error.value.code == ("store_quarantined" if damage == "manual_content" else "store_invalid")


@pytest.mark.parametrize("raw", ['{"a":1,"a":2}', '{"a":NaN}', '{"a":Infinity}', '[]'])
def test_reader_rejects_duplicate_keys_nonfinite_and_nonobject(tmp_path, raw):
    path = tmp_path / "program.json"
    path.write_text(raw)
    with pytest.raises(PreparationError) as error:
        PreparationStore(path).read()
    assert error.value.code == "store_invalid"


def test_duplicate_intent_returns_original_result_without_commit(store):
    service, params = PreparationService(store), intent(store)
    first = service.execute("program.update", payload(), **params)
    after = store.path.read_bytes()
    second = service.execute("program.update", payload(), **params)
    assert first[:2] == second[:2]
    assert first[2]["document_revision"] == 2 and second[2] is None
    assert store.path.read_bytes() == after
    assert first[1]["program"]["extension"] == 5
    assert first[1]["program"]["items"][0]["extension"] == {"keep": 7}
    assert store.read()["root_extension"] == {"keep": True}


@pytest.mark.parametrize("change", ["body", "created_at", "action"])
def test_same_key_different_intent_conflicts(store, change):
    service, params = PreparationService(store), intent(store)
    service.execute("program.update", payload(), **params)
    before, action, body = store.path.read_bytes(), "program.update", payload()
    if change == "body": body["program"]["name"] = "Other"
    elif change == "created_at": params["created_at"] = utc_string(NOW - timedelta(seconds=1))
    else: action, body = "program.delete", {"id": "service", "expected_revision": 1}
    with pytest.raises(PreparationError) as error:
        service.execute(action, body, **params)
    assert error.value.code == "idempotency_conflict"
    assert store.path.read_bytes() == before


def test_retained_receipt_replays_after_24h_but_not_after_seven_days(store):
    service, params = PreparationService(store), intent(store)
    result = service.execute("program.update", payload(), **params)
    store.clock = lambda: NOW + timedelta(days=6)
    assert service.execute("program.update", payload(), **params)[:2] == result[:2]
    store.clock = lambda: NOW + timedelta(days=8)
    with pytest.raises(PreparationError) as error:
        service.execute("program.update", payload(), **params)
    assert error.value.code == "request_expired"


@pytest.mark.parametrize("delta,code", [(timedelta(hours=-25), "request_expired"), (timedelta(seconds=31), "invalid_preparation")])
def test_rejects_old_and_future_intents(store, delta, code):
    params, before = intent(store, created_at=utc_string(NOW + delta)), store.path.read_bytes()
    with pytest.raises(PreparationError) as error:
        PreparationService(store).execute("program.update", payload(), **params)
    assert error.value.code == code and store.path.read_bytes() == before


def test_capacity_does_not_evict_receipts(store, monkeypatch):
    monkeypatch.setattr(storage, "MAX_RECEIPTS", 1)
    service = PreparationService(store)
    service.execute("program.update", payload(), **intent(store))
    before = store.path.read_bytes()
    with pytest.raises(PreparationError) as error:
        service.execute("program.update", payload(revision=2), **intent(store))
    assert error.value.code == "request_capacity" and store.path.read_bytes() == before


def test_actor_scoped_lookup_requires_original_timestamp(store):
    service, params = PreparationService(store), intent(store)
    saved = service.execute("program.update", payload(), **params)
    query = {k: params[k] for k in ("request_id", "created_at")}
    assert service.execute("request.get", query, actor=ACTOR)[1]["result"] == saved[1]
    assert service.execute("request.get", query, actor={"source": "cloud", "id": str(uuid.uuid4())})[1] == {"state": "not_found"}
    query["created_at"] = utc_string(NOW - timedelta(seconds=1))
    assert service.execute("request.get", query, actor=ACTOR)[1] == {"state": "not_found"}


def test_grant_is_rechecked_under_lock(store):
    def expired(): raise PreparationError(403, "permission_denied", "Grant expired while queued.")
    before = store.path.read_bytes()
    with pytest.raises(PreparationError, match="expired"):
        PreparationService(store).execute("program.update", payload(), **intent(store), authorize=expired)
    assert store.path.read_bytes() == before


@pytest.mark.parametrize("stage", ["file_fsync", "replace", "directory_fsync"])
def test_disk_failure_never_acknowledges_unconfirmed_commit(store, monkeypatch, stage):
    before, params = store.path.read_bytes(), intent(store)
    original_fsync, original_replace, count = jsonio.os.fsync, jsonio.os.replace, 0
    def fsync(fd):
        nonlocal count
        count += 1
        if (stage == "file_fsync" and count == 1) or (stage == "directory_fsync" and count == 2): raise OSError("disk failure")
        original_fsync(fd)
    def replace(*args):
        if stage == "replace": raise OSError("replace failure")
        original_replace(*args)
    with monkeypatch.context() as context:
        context.setattr(jsonio.os, "fsync", fsync)
        context.setattr(jsonio.os, "replace", replace)
        with pytest.raises(PreparationError) as error:
            PreparationService(store).execute("program.update", payload(), **params)
        assert error.value.code == "local_write_failed" and error.value.status == 507
    doc = store.read()
    if stage == "directory_fsync":
        assert doc["_preparation"]["document_revision"] == 2
        assert PreparationService(store).execute("program.update", payload(), **params)[2] is None
    else: assert store.path.read_bytes() == before
    assert not list(store.path.parent.glob(".tmp-*.json"))


@pytest.mark.parametrize("stage", ["before_replace", "after_replace"])
def test_process_death_preserves_complete_document_and_receipt(store, stage):
    params = intent(store)
    script = '''
import os, json, sys
from datetime import datetime
import jsonio
from preparation_store import PreparationStore
from preparation_service import PreparationService
params, body, path, stage = json.loads(sys.argv[1])
original = jsonio.os.replace
def replace(*args):
    if stage == "before_replace": os._exit(91)
    original(*args)
    os._exit(92)
jsonio.os.replace = replace
store = PreparationStore(path, clock=lambda: datetime.fromisoformat(params["created_at"].replace("Z", "+00:00")))
PreparationService(store).execute("program.update", body, **params)
'''
    result = subprocess.run([sys.executable, "-c", script, json.dumps([params, payload(), str(store.path), stage])])
    assert result.returncode == (91 if stage == "before_replace" else 92)
    assert store.read()["_preparation"]["document_revision"] == (1 if stage == "before_replace" else 2)
    result = PreparationService(store).execute("program.update", payload(), **params)
    assert result[1]["revision"] == 2 and len(store.read()["_preparation"]["receipts"]) == 1


def _race_worker(path, params, gate, results):
    store = PreparationStore(path, clock=lambda: NOW)
    gate.wait(5)
    try: results.put(("ok", PreparationService(store).execute("program.update", payload(), **params)[1]["revision"]))
    except PreparationError as error: results.put((error.code, error.status))


def test_separate_processes_cannot_overwrite_same_revision(store):
    context = multiprocessing.get_context("spawn")
    gate, results = context.Event(), context.Queue()
    workers = [context.Process(target=_race_worker, args=(str(store.path), intent(store), gate, results)) for _ in range(2)]
    for worker in workers: worker.start()
    gate.set()
    outcomes = [results.get(timeout=10) for _ in workers]
    for worker in workers:
        worker.join(10)
        assert worker.exitcode == 0
    assert sorted(outcomes) == [("ok", 2), ("revision_conflict", 409)]
    assert len(store.read()["_preparation"]["receipts"]) == 1


def test_cross_process_lock_timeout(store):
    with store.locked():
        result = subprocess.run([sys.executable, "-c", '''
import sys
from preparation_store import PreparationStore, PreparationError
try: PreparationStore(sys.argv[1], lock_timeout=0.05).read()
except PreparationError as error:
    print(error.code)
    sys.exit(0 if error.code == "host_busy" else 1)
sys.exit(2)
''', str(store.path)], capture_output=True, text=True, timeout=5)
    assert result.returncode == 0 and result.stdout.strip() == "host_busy"


def test_document_limit_rejects_without_truncation(store, monkeypatch):
    before, params = store.path.read_bytes(), intent(store)
    monkeypatch.setattr(storage, "MAX_DOCUMENT_BYTES", len(before) + 1)
    with pytest.raises(PreparationError) as error:
        PreparationService(store).execute("program.update", payload("A" * 200), **params)
    assert error.value.code == "store_capacity" and store.path.read_bytes() == before
