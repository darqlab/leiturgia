from copy import deepcopy
from datetime import timedelta
import multiprocessing
import uuid

import pytest
from preparation_service import PreparationService
from preparation_store import PreparationError, PreparationStore, utc_string
from test_preparation_store import ACTOR, NOW, document, store, intent, payload


def lock(service, store, locked=True, revision=1):
    params = intent(store)
    return service.set_lock("service", expected_revision=revision, locked=locked,
                           **{k: params[k] for k in ("store_id", "request_id", "created_at")})


def reject(store, action, body, code, **params):
    before = store.path.read_bytes()
    with pytest.raises(PreparationError) as error:
        PreparationService(store).execute(action, body, **intent(store, **params))
    assert error.value.code == code
    assert store.path.read_bytes() == before


@pytest.mark.parametrize("action", ["projection.update", "timer.start", "media.delete", "config.set", "lock.set", "shell", "set_live_program"])
def test_remote_action_boundary_rejects_controls(store, action):
    reject(store, action, {}, "permission_denied")


def test_host_cloud_editing_toggle_blocks_all_remote_writes_and_keeps_local_available(store):
    service = PreparationService(store)
    params = intent(store)
    local_intent = {k: params[k] for k in ('store_id', 'request_id', 'created_at')}
    service.set_cloud_editing(False, **local_intent)
    assert PreparationService(PreparationStore(store.path, clock=lambda: NOW)).execute(
        'program.list', {}, actor=ACTOR)[1]['cloud_editing_allowed'] is False
    from preparation_service import WRITE_ACTIONS
    for action in WRITE_ACTIONS:
        reject(store, action, {}, 'cloud_editing_blocked')
    local = {'source': 'local', 'id': 'lan-operator'}
    assert service.execute('program.update', payload(), **intent(store, actor=local))[1]['revision'] == 2
    params = intent(store)
    service.set_cloud_editing(True, **{k: params[k] for k in ('store_id','request_id','created_at')})
    assert service.execute('program.update', payload(revision=2), **intent(store))[1]['revision'] == 3


def test_local_can_delete_selected_program_while_cloud_cannot(store):
    service = PreparationService(store)
    service.set_live_program('service')
    reject(store, 'program.delete', {'id':'service','expected_revision':1}, 'active_program')
    local = {'source':'local','id':'lan-operator'}
    service.execute('program.delete', {'id':'service','expected_revision':1}, **intent(store, actor=local))
    assert store.read()['_preparation']['in_use_program_id'] is None


@pytest.mark.parametrize("action,body", [("program.update", payload()), ("program.delete", {"id": "service", "expected_revision": 1}),
    ("program.create", {"id": str(uuid.uuid4()), "program": {"name": "New", "time": "", "items": []}})])
def test_viewer_cannot_mutate(store, action, body):
    reject(store, action, body, "permission_denied", role="viewer")


def test_wrong_store_stale_revision_and_missing_metadata(store):
    reject(store, "program.update", payload(), "store_changed", store_id=str(uuid.uuid4()))
    reject(store, "program.update", payload(revision=4), "revision_conflict")
    reject(store, "program.update", payload(), "precondition_required", store_id=None)
    reject(store, "program.update", payload(), "precondition_required", request_id=None)


def test_optional_lock_persisted_remote_denied_local_edit_allowed(store):
    service = PreparationService(store)
    result = lock(service, store)
    assert result[1]["locked"] is True and result[1]["revision"] == 2
    assert result[2]["kind"] == "lock"
    restarted = PreparationStore(store.path, clock=lambda: NOW)
    assert PreparationService(restarted).execute("program.get", {"id": "service"}, actor=ACTOR)[1]["locked"]
    reject(store, "program.update", payload(revision=2), "program_locked")
    reject(store, "program.delete", {"id": "service", "expected_revision": 2}, "program_locked")
    local = {"source": "local", "id": "lan-operator"}
    assert service.execute("program.update", payload(revision=2), **intent(store, actor=local))[1]["revision"] == 3
    lock(service, store, False, revision=3)
    assert service.execute("program.update", payload(revision=4), **intent(store))[1]["revision"] == 5


def test_unrelated_program_editable_when_service_locked(store):
    service = PreparationService(store)
    lock(service, store)
    body = {"id": "second", "expected_revision": 1, "program": {"name": "Other changed", "time": "", "items": []}}
    assert service.execute("program.update", body, **intent(store))[1]["revision"] == 2


def test_remote_reorder_cannot_move_locked_program(store):
    service = PreparationService(store)
    lock(service, store)
    reject(store, "program.reorder", {"expected_document_revision": 2, "ids": ["second", "service"]}, "program_locked")


@pytest.mark.parametrize("ids", [["service"], ["service", "service"], ["second", "other"], [[], "second"]])
def test_program_order_requires_exact_unique_ids(store, ids):
    reject(store, "program.reorder", {"expected_document_revision": 1, "ids": ids}, "invalid_preparation")


def test_reorder_changes_revisions_and_resets_ready(store):
    service = PreparationService(store)
    service.execute("program.readiness", {"id": "service", "expected_revision": 1, "readiness": "ready"}, **intent(store))
    result = service.execute("program.reorder", {"expected_document_revision": 2, "ids": ["second", "service"]}, **intent(store))
    doc = store.read()
    assert result[1] == {"document_revision": 3, "ids": ["second", "service"]}
    assert doc["_preparation"]["program_meta"]["service"]["revision"] == 3
    assert doc["_preparation"]["program_meta"]["service"]["readiness"] == "draft"


def test_internal_selection_prevents_delete_and_does_not_lock_or_change_content(store):
    service = PreparationService(store)
    before = deepcopy(store.read())
    event = service.set_live_program("service")
    after = store.read()
    assert event["kind"] == "availability"
    assert after["service_programs"] == before["service_programs"]
    assert after["_preparation"]["document_revision"] == 1
    assert after["_preparation"]["program_meta"]["service"]["locked"] is False
    reject(store, "program.delete", {"id": "service", "expected_revision": 1}, "active_program")
    # Unlocked edits during a running service remain allowed and selection stays fixed.
    assert service.execute("program.update", payload(), **intent(store))[1]["in_use"] is True
    assert store.read()["_preparation"]["in_use_program_id"] == "service"


def test_recoverable_delete_last_program_guard_restore_and_history(store):
    service = PreparationService(store)
    result = service.execute("program.delete", {"id": "service", "expected_revision": 1}, **intent(store))
    assert result[2]["kind"] == "delete" and result[1]["document_revision"] == 2
    doc = store.read()
    assert doc["_preparation"]["trash"]["service"]["program"]["items"][0]["participant"] == "José"
    reject(store, "program.delete", {"id": "second", "expected_revision": 1}, "last_program")
    restored = service.execute("program.restore", {"id": "service", "expected_trash_revision": 2}, **intent(store))
    assert restored[1]["revision"] == 2 and restored[1]["readiness"] == "draft"
    assert restored[1]["locked"] is False and restored[1]["in_use"] is False
    assert service.execute("trash.list", {}, actor=ACTOR)[1] == {"entries": []}
    history = service.execute("history.list", {"id": "service"}, actor=ACTOR)[1]["entries"]
    assert [h["action"] for h in history] == ["program.delete", "program.restore"]
    assert all(h["actor"] == ACTOR and "program" not in h for h in history)


def test_restore_checks_revision_and_retention(store):
    service = PreparationService(store)
    service.execute("program.delete", {"id": "service", "expected_revision": 1}, **intent(store))
    reject(store, "program.restore", {"id": "service", "expected_trash_revision": 7}, "revision_conflict")
    store.clock = lambda: NOW + timedelta(days=31)
    reject(store, "program.restore", {"id": "service", "expected_trash_revision": 2}, "trash_expired", created_at=utc_string(store.clock()))


def test_duplicate_fresh_ids_draft_unlocked_preserves_unknown_fields(store):
    service = PreparationService(store)
    service.execute("program.readiness", {"id": "service", "expected_revision": 1, "readiness": "ready"}, **intent(store))
    new_id = str(uuid.uuid4())
    result = service.execute("program.duplicate", {"id": "service", "expected_revision": 2, "new_id": new_id, "name": "Next service"}, **intent(store))
    assert result[0] == 201 and result[1]["revision"] == 1 and not result[1]["locked"]
    assert result[1]["readiness"] == "draft" and result[1]["program"]["extension"] == 5
    assert result[1]["program"]["items"][0]["item_id"] != "speaker"
    assert store.read()["_preparation"]["program_meta"]["service"]["readiness"] == "ready"


def test_create_and_update_metadata_date_type(store):
    service, new_id = PreparationService(store), str(uuid.uuid4())
    body = {"id": new_id, "program": {"name": "Test", "time": "", "items": [], "service_date": "2026-12-01", "service_type": " Sabbath "}}
    result = service.execute("program.create", body, **intent(store))
    assert result[0] == 201 and result[1]["service_date"] == "2026-12-01" and result[1]["service_type"] == "Sabbath"
    assert "service_date" not in result[1]["program"]
    reject(store, "program.create", body, "id_exists")


@pytest.mark.parametrize("date", ["2026-02-30", "20261201", "2026-1-1"])
def test_invalid_calendar_date(store, date):
    body = payload()
    body["program"]["service_date"] = date
    reject(store, "program.update", body, "invalid_preparation")


def _safety_race(path, params, command, gate, results):
    store = PreparationStore(path, clock=lambda: NOW)
    service = PreparationService(store)
    gate.wait(5)
    try:
        if command == "select": service.set_live_program("service")
        elif command == "lock": lock(service, store)
        elif command == "update": service.execute("program.update", payload(), **params)
        else: service.execute("program.delete", {"id": "service", "expected_revision": 1}, **params)
        results.put((command, "ok"))
    except PreparationError as error: results.put((command, error.code))


@pytest.mark.parametrize("commands", [("select", "delete"), ("lock", "update")])
def test_selection_delete_and_lock_write_races_serialize(store, commands):
    context = multiprocessing.get_context("spawn")
    gate, results = context.Event(), context.Queue()
    workers = [context.Process(target=_safety_race, args=(str(store.path), intent(store), command, gate, results)) for command in commands]
    for worker in workers: worker.start()
    gate.set()
    outcomes = dict(results.get(timeout=10) for _ in workers)
    for worker in workers:
        worker.join(10)
        assert worker.exitcode == 0
    doc = store.read()
    if commands[0] == "select":
        assert outcomes in ({"select": "ok", "delete": "active_program"}, {"select": "program_not_found", "delete": "ok"})
        assert doc["_preparation"].get("in_use_program_id") in {p["id"] for p in doc["service_programs"]} | {None}
    else:
        # Both start at rev1. The serialized winner commits; the loser sees rev2.
        assert sorted(outcomes.values()) == ["ok", "revision_conflict"]
        assert doc["_preparation"]["document_revision"] == 2
