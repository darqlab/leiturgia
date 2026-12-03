# Local preparation gateway — feature branch status

Implemented on `feat/preparation-gateway`; independent review remains required. This is not a production cutover record. Cloud preparation uses this host's authoritative `data/program.json`. The cloud workspace is unavailable when this host/dispatcher/store is unavailable. Projection, media playback, channel roles and timers remain on the local LAN.

## Boundaries and storage

`preparation_store.py` provides strict JSON, digest quarantine, cross-process flock and durable single-file commits of content/revisions/receipts. Reads never initialize or repair a store. `preparation_schema.py` merges only canonical preparation fields while preserving local media/unknown fields. `preparation_service.py` handles program preparation, optional LAN-only locks, active-program deletion safety, seven-day receipts, 30-day recoverable deletion and 90-day attributed metadata history. Storage actions for the accepted follow-ups exist; the cloud follow-up UI is still a later phase.

`preparation_worker.py` is one bounded native worker. Eventlet routes bridge through tpool; the native outbound cloud agent uses an asyncio-safe callback bridge. `preparation_protocol.py` pins the cloud Ed25519 public key and verifies short-lived grants again under the store lock. One agent lifecycle selects legacy, preparation-v1 or disabled mode; migrated data cannot be overwritten through old sync paths.

## Operator behavior

Cloud hymn selections are resolved to local `en-N` / `tl-N` lyrics keys when saved. Uncached keyed hymns load directly from the local hymnal database for lyrics display and generation; an already open song form reloads its lyrics on preparation refresh. This needs no extra Local Search Lyrics action and does not change the projected item. Metadata catalog queries accept hymn numbers or `#N` prefixes as well as titles.

PIN-authenticated Settings pairs through `/api/cloud/preparation-link`, pins church/device/public key/key ID and restarts the one agent. It does not copy programs. Unlink stops remote access while keeping LAN data/control. Existing churches require the reviewed maintenance migration; new preparation-mode churches select their verified connected host in cloud Settings.

LAN preparation writes require exact Origin, store/revision headers, UUID intent and original UTC timestamp. `/api/program` excludes server bookkeeping and returns no-store/revision headers. `/api/preparation/view` returns one coherent preparation snapshot/fragments; `/api/preparation/revision`, `/programs` and `/requests/<id>` support repair/lock summaries and receipt reconciliation. Lock writes remain LAN-only.

The header beside DISPLAY contains one host-wide Allow/Block Cloud editing toggle and a compact notice for Cloud changes. The authenticated same-origin `PUT /api/preparation/cloud-editing` route persists `cloud_editing_allowed` under the store lock; blocked Cloud writes return423, including create, while Local remains editable. Old stores retain their enabled behavior until toggled. Enabling the host switch clears old per-program locks.

Clean preparation and slide previews refresh automatically in place, preserving the captured live item, projection iframe, playback, timer and control panel. Local dirty forms retain input and automatically rebase stale saves, with operator changes winning field collisions and unrelated Cloud fields preserved. Ordinary revision conflicts require no review dialog. Local may remove the selected program without changing captured live output; Cloud may not. An uncertain write keeps its original identity until reconciled; retries reuse it. The old top banner and manual preview-refresh button are removed. Hymn searches do not autosave search text; selecting/clearing a reference explicitly saves it.

## Migration and tests

`scripts/preparation_migrate.py` defaults to inspect and supports export/validate/apply/verify/rollback. Apply requires an acknowledged manifest, matching protected exports, disabled cloud sync and maintenance mode, and creates a private backup. Source/final hashes and a manifest marker constrain apply/replay/rollback. Initialized targets advance revisions so old LAN buffers cannot overwrite migration. Rollback refuses later writes and never re-enables sync. Source-only containers supply their exact `LEITURGIA_SOURCE_SHA` when exporting.

Run `python -m pytest -q` with installed requirements, pytest and Node. Operator-priority validation passed202 non-HTTP tests plus the separate real HTTP/Eventlet probe on Bastion. It uses disposable runtime/config files; the HTTP/Eventlet probe needs loopback sockets. The companion cloud repository owns `tests/gateway.compose.yml` and `tests/run_gateway_on_bastion.sh`. Both updated apps, PostgreSQL, actual relay, two-church CLI migration/restore and exact receipt replay are exercised in that isolated stack. Existing bastion :5080 is not replaced. Final browser/service evidence and independent review remain separate gates.
