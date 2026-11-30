# Preparation gateway implementation

Phase A implements the local atomic store and LAN adapters. Cloud relay, migration tooling and both-app acceptance remain pending; this branch is not ready for church cutover.

- `preparation_store.py`: explicit digest-checked initialization, cross-process flock, strict JSON, content quarantine, durable single-file data/revision/receipt commits, seven-day successful-intent retention.
- `preparation_schema.py`: canonical remote allowlists and local full-document merge, bundled hymn/song metadata catalogs, preservation of stored extensions and opaque media rows. Remote `minutes` also updates the existing local `allotted_minutes` field.
- `preparation_service.py`: preparation actions, revisions, local-only lock and active-program deletion guard; trash/audit persistence is present before its cloud UI. No projection/timer/media-control imports.
- `preparation_worker.py`: one native worker and bounded command/metadata queues. Eventlet routes bridge via tpool; events emit from the green-thread pump only.

`preparation_store_enabled: true` (or `cloud_mode: preparation_v1`) requires an explicitly initialized program store. No read auto-migrates or resets metadata. Leave the setting absent/false on existing churches until the migration/relay phases are ready. Existing legacy operation retains its old routes; all old file writers now take the same store lock and refuse to overwrite migrated metadata. Copy-sync agent startup is disabled for a preparation-enabled host pending the new transport.

Migrated LAN API: GET `/api/program` keeps its content shape, excludes server bookkeeping and returns X-Preparation-Store/X-Preparation-Revision and no-store. Mutations require those headers plus Idempotency-Key and X-Preparation-Created-At and an exact same-origin Origin header. GET `/api/preparation/revision` and `/api/preparation/programs` expose read-only revision/lock summaries to PIN-authenticated operators. PUT `/api/preparation/programs/<id>/lock` is LAN-only. All browser callers, including add-program pre-save/delete, send preconditions; a conflict pauses autosave and retains the in-memory form. Conflict comparison/reload and automatic clean-screen refresh are Phase D.

Preparation writes do not update live output, timers or slide selection. Only the existing local live item action updates the live program reference. Remote action dispatch cannot call internal lock/live methods. Duplicate/readiness/restore storage actions are tested here; user-facing cloud follow-up screens remain Phase F.

## Tests

Install the application requirements plus pytest and have Node available for rendered JS syntax verification. From this isolated worktree:

```bash
python -m pytest -q
```

The HTTP test runs a separate process with disposable config/data. For a pre-existing application venv, `LEITURGIA_APP_TEST_PYTHON=/path/to/venv/bin/python` can select its interpreter for that process without skipping the test. Eventlet needs loopback sockets even for Flask's test client; a socket-restricted sandbox cannot run that layer. The worker and store tests use temporary files only. Tests never load church runtime config, launch cloud sync or modify staging.

Updated local/cloud paired testing on bastion remains mandatory, beyond these local tests. See the shared `Cloud_PreparationGateway_Bastion_TestPlan.md`. No release, production migration or existing :5080 staging replacement is authorized by these tests.
