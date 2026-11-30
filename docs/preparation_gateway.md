# Local preparation gateway — feature branch status

Implemented on `feat/preparation-gateway`; independent review remains required. This is not a production cutover record. Cloud preparation uses this host's authoritative `data/program.json`. The cloud workspace is unavailable when this host/dispatcher/store is unavailable. Projection, media playback, channel roles and timers remain on the local LAN.

## Boundaries and storage

`preparation_store.py` provides strict JSON, digest quarantine, cross-process flock and durable single-file commits of content/revisions/receipts. Reads never initialize or repair a store. `preparation_schema.py` merges only canonical preparation fields while preserving local media/unknown fields. `preparation_service.py` handles program preparation, optional LAN-only locks, active-program deletion safety, seven-day receipts, 30-day recoverable deletion and 90-day attributed metadata history. Storage actions for the accepted follow-ups exist; the cloud follow-up UI is still a later phase.

`preparation_worker.py` is one bounded native worker. Eventlet routes bridge through tpool; the native outbound cloud agent uses an asyncio-safe callback bridge. `preparation_protocol.py` pins the cloud Ed25519 public key and verifies short-lived grants again under the store lock. One agent lifecycle selects legacy, preparation-v1 or disabled mode; migrated data cannot be overwritten through old sync paths.

## Operator behavior

PIN-authenticated Settings pairs through `/api/cloud/preparation-link`, pins church/device/public key/key ID and restarts the one agent. It does not copy programs. Unlink stops remote access while keeping LAN data/control. Existing churches require the reviewed maintenance migration; new preparation-mode churches select their verified connected host in cloud Settings.

LAN preparation writes require exact Origin, store/revision headers, UUID intent and original UTC timestamp. `/api/program` excludes server bookkeeping and returns no-store/revision headers. `/api/preparation/view` returns one coherent preparation snapshot/fragments; `/api/preparation/revision`, `/programs` and `/requests/<id>` support repair/lock summaries and receipt reconciliation. Lock writes remain LAN-only.

Clean preparation refreshes in place. Dirty forms pause autosave and offer latest/unsaved review. Explicit review also pauses dirty autosave. An uncertain write keeps its original identity until reconciled; retries reuse it. Screen refresh never replaces the current projection iframe, slide strip, captured live item or control panel. Operators can deliberately refresh slide previews. Unlocked preparation can change during a service; selecting an item does not automatically lock its program. The phone layout keeps preparation/review and LAN controls reachable.

## Migration and tests

`scripts/preparation_migrate.py` defaults to inspect and supports export/validate/apply/verify/rollback. Apply requires an acknowledged manifest, matching protected exports, disabled cloud sync and maintenance mode, and creates a private backup. Source/final hashes and a manifest marker constrain apply/replay/rollback. Initialized targets advance revisions so old LAN buffers cannot overwrite migration. Rollback refuses later writes and never re-enables sync. Source-only containers supply their exact `LEITURGIA_SOURCE_SHA` when exporting.

Run `python -m pytest -q` with installed requirements, pytest and Node. The current local suite has198 passing tests. It uses disposable runtime/config files; the HTTP/Eventlet probe needs loopback sockets. The companion cloud repository owns `tests/gateway.compose.yml` and `tests/run_gateway_on_bastion.sh`. Both updated apps, PostgreSQL, actual relay, two-church CLI migration/restore and exact receipt replay are exercised in that isolated stack. Existing bastion :5080 is not replaced. Final browser/service evidence and independent review remain separate gates.
