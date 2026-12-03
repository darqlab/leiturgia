# Preparation gateway baseline inventory — 2026-11-30

PG-A1 implementation baseline, fetched and inspected on Forge. Original working trees remain unchanged; cloud's unrelated untracked `run.sh` is preserved.

| Repository | origin/main | Isolated branch/worktree |
|---|---|---|
| darqlab/leiturgia | ffefc0644c488baf26bf82431e9dc9d751537ff2 | feat/preparation-gateway; `/home/dennis/devops/projects/leiturgia/implementation/local` |
| darqlab/leiturgia-cloud | c68d277c8a090064d2d9f921c334e561a1ddd4d7 | feat/preparation-gateway; `/home/dennis/devops/projects/leiturgia/implementation/cloud` |

## Local writers and callers

- `app.py:save_program`: assigns missing item IDs then writes `DATA_FILE` directly. Called by POST `/api/program`, POST `/api/program/add`, DELETE `/api/programs/<id>`.
- `app.py:api_cloud_sync`: cloud-to-Pi branch directly replaces DATA_FILE. Pi-to-cloud reads file directly.
- `cloud_agent.py:_apply_program`: directly replaces DATA_FILE, sets pending page-reload notification. Agent push uses whole documents.
- `templates/index.html:collectProgram`: assembles full document, loses unknown root/program/item properties. Autosave fetch POST `/api/program`; program creation pre-saves via another POST then `/api/program/add`; deletion fetches `/api/programs/<id>`. All need revision/store/intent headers and conflict handling.
- `load_program`: silently converts legacy layouts/types during reads. Migrated store reads must bypass conversion; explicit initialization must assign missing IDs once.
- `_broadcast_order_of_service`: invoked by LAN save/add/delete; updates live CH2. New remote writes must never call it.
- `media_manager.py:referenced_media`: read-only program scan. `order_of_service.py` consumes program data but does not write it.
- Startup temp cleanup removes `.tmp-*.json`; must not interfere with active cross-process writes.
- Active item reference is `_active_item`, projection events and remote state handlers. Selection/deletion must share serialization without granting remote control.

## Schema and runtime

Root: church/date/pianist/song_leader/service_programs/service_team. Programs have opaque IDs, name/time/items. Participant/song/content/media and direct image/video types coexist. Stable item_id must survive merge; unknown stored fields/media properties remain authoritative. Existing jsonio has file fsync/replace but no directory fsync. Existing local tests are pure pytest; no Flask fixture.

Cloud: Program JSONB rows and version, independently editable; church/device IDs are PostgreSQL UUID. Church lacks mode/designated-store fields; Device token SHA256 lookup plus bcrypt verification. Auth JWT lacks revocable session table. New routes must not query Program. Current WS uses direct SessionLocal and coordinator query-token authentication; integration harness must inject the test DB into both HTTP and WS paths. Source models/schema and writers match contract baselines; no changed upstream baseline amendment needed.

## Status boundary

Inventory executed; implementation has started. No new protocol is enabled, no migration or paired updated-build bastion test has run. See TM for current evidence/status.
