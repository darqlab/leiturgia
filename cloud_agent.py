import asyncio
import json
import logging
import random
import os
import threading
import time
from urllib.parse import urlsplit

from jsonio import atomic_write_json
from preparation_store import PreparationStore
from preparation_worker import _native

import websockets

logger = logging.getLogger('leiturgia.cloud')

CONFIG_FILE = "config.json"
DATA_FILE = "data/program.json"

_BACKOFF = [2, 4, 8, 16, 30]
_HEARTBEAT_INTERVAL = 30
_SYNC_DEBOUNCE = 0.8  # seconds


class CloudAgent:
    """WebSocket client that maintains the Pi-to-cloud connection."""

    def __init__(self):
        self._status = "not_linked"   # not_linked | connecting | connected | reconnecting
        self._loop = None
        self._ws = None
        self._on_program_update = None  # callback(data) when cloud pushes sync:program
        self._cloud_version = 0         # last known cloud program version

        # Outbound sync state — written by Flask thread, read by asyncio loop.
        # Plain attribute assignment is GIL-safe; no asyncio.run_coroutine_threadsafe needed.
        self._notify_data = None   # latest data queued by notify_program_saved()
        self._notify_time = 0.0    # monotonic timestamp of last notify
        self._force_data = None    # set by force_push_program(); sent on next poll tick

        # Set True by _apply_program (asyncio thread); cleared by app.py pump (eventlet thread).
        self._pending_ui_notify = False

        # Restart signal — set() from Flask thread, checked by heartbeat task.
        self._restart_event = _native('threading').Event()
        self._thread = None
        self._lifecycle_lock = _native('threading').Lock()
        self._preparation_worker = None
        self._preparation_events = _native('queue').Queue(maxsize=32)

    # ── Public API ────────────────────────────────────────────────────────────

    @property
    def status(self):
        return self._status

    @property
    def linked(self):
        cfg = self._load_config()
        return bool(cfg.get("cloud_enabled") and cfg.get("cloud_url") and cfg.get("cloud_token"))

    def set_program_update_callback(self, cb):
        self._on_program_update = cb

    def set_preparation_worker(self, worker):
        self._preparation_worker = worker

    def notify_preparation_changed(self, event):
        if self._load_config().get('cloud_mode') != 'preparation_v1':
            return
        try:
            self._preparation_events.put_nowait(event)
        except _native('queue').Full:
            # Metadata only; current revisions are fetched after reconnect/poll.
            while True:
                try:
                    self._preparation_events.get_nowait()
                except _native('queue').Empty:
                    break
            self._preparation_events.put_nowait(event)

    def notify_program_saved(self, data):
        """Called by Flask thread after saving program.json; debounced 800ms before push."""
        if self._load_config().get('cloud_mode', 'legacy_sync') != 'legacy_sync':
            return
        self._notify_data = data
        self._notify_time = time.monotonic()

    def force_push_program(self, data):
        """Send sync:program immediately, bypassing debounce — used by manual sync."""
        if self._load_config().get('cloud_mode', 'legacy_sync') != 'legacy_sync':
            return
        self._force_data = data

    def start(self):
        if not self._lifecycle_lock.acquire(False):
            return
        try:
            self._start_once()
        finally:
            self._lifecycle_lock.release()

    def _start_once(self):
        """Start at most one real OS thread; restarts switch the existing loop."""
        cfg = self._load_config()
        if not cfg.get("cloud_enabled"):
            return

        if cfg.get('cloud_mode') == 'disabled':
            return
        if self._thread is not None and self._thread.is_alive():
            return
        self._restart_event.clear()
        _Thread = _native("threading").Thread
        self._thread = _Thread(target=self._run_loop, daemon=True, name="leiturgia-cloud")
        self._thread.start()

    def restart(self):
        """Reload config and reconnect — called after successful /api/cloud/link."""
        self._restart_event.set()
        self.start()

    # ── Internal ──────────────────────────────────────────────────────────────

    def _load_config(self):
        try:
            with open(CONFIG_FILE) as f:
                return json.load(f)
        except Exception:
            return {}

    def _run_loop(self):
        self._loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self._loop)
        try:
            self._loop.run_until_complete(self._connect_loop())
        finally:
            self._loop.close()
            self._loop = None
            self._status = "not_linked"

    async def _connect_loop(self):
        backoff_idx = 0
        while True:
            cfg = self._load_config()
            if not cfg.get("cloud_enabled") or cfg.get("cloud_mode") == "disabled":
                break

            cloud_url = cfg.get("cloud_url", "").strip().rstrip("/")
            cloud_token = cfg.get("cloud_token", "").strip()
            if not cloud_url or not cloud_token:
                break

            preparation = cfg.get('cloud_mode') == 'preparation_v1'
            if cfg.get('preparation_store_enabled') and not preparation:
                self._status = 'protocol_mismatch'
                break
            issuer = cloud_url if '://' in cloud_url else 'https://' + cloud_url
            parsed = urlsplit(issuer)
            if parsed.scheme != 'https' and not self._test_transport():
                self._status = 'protocol_mismatch'
                break
            ws_url = ('wss' if parsed.scheme == 'https' else 'ws') + '://' + parsed.netloc + (
                '/ws/preparation/device' if preparation else '/ws/device')
            self._status = "connecting"

            try:
                async with websockets.connect(
                    ws_url,
                    additional_headers={"Authorization": f"Bearer {cloud_token}"},
                    ping_interval=None,  # application probes determine preparation health
                    max_size=1024 * 1024,
                    max_queue=32,
                ) as ws:
                    self._ws = ws
                    backoff_idx = 0
                    if preparation:
                        await self._preparation_session(ws, cfg, issuer)
                    else:
                        self._status = 'connected'
                        await self._session(ws)
            except Exception as exc:
                logger.warning("Cloud WebSocket disconnected: %s", exc)
            finally:
                self._ws = None

            if self._restart_event.is_set():
                self._restart_event.clear()
                backoff_idx = 0
                await asyncio.sleep(0.5)
                continue

            self._status = "reconnecting"
            delay = _BACKOFF[min(backoff_idx, len(_BACKOFF) - 1)] * random.uniform(1, 1.2)
            backoff_idx = min(backoff_idx + 1, len(_BACKOFF) - 1)
            for _ in range(int(delay * 10)):
                if self._restart_event.is_set() or not self._load_config().get('cloud_enabled'):
                    self._restart_event.clear()
                    break
                await asyncio.sleep(0.1)

        self._status = "not_linked"

    @staticmethod
    def _test_transport():
        enabled = os.environ.get('PREPARATION_TEST_MODE') == '1'
        if enabled and os.environ.get('DEPLOYMENT_ENV') != 'test':
            raise RuntimeError('PREPARATION_TEST_MODE requires DEPLOYMENT_ENV=test')
        return enabled

    async def _preparation_session(self, ws, cfg, issuer):
        from preparation_protocol import Pairing, GrantVerifier, ProtocolSession, parse_frame
        if self._preparation_worker is None:
            raise RuntimeError('Preparation worker is not configured')
        pairing = Pairing(issuer=issuer, church_id=cfg.get('cloud_church_id'), device_id=cfg.get('cloud_device_id'),
                          public_key=cfg.get('cloud_preparation_public_key', ''), key_id=cfg.get('cloud_preparation_key_id', ''))
        def still_linked():
            current = self._load_config()
            return (current.get('cloud_enabled') and current.get('cloud_mode') == 'preparation_v1'
                    and all(current.get(field) == cfg.get(field) for field in
                        ('cloud_token', 'cloud_url', 'cloud_church_id', 'cloud_device_id',
                         'cloud_preparation_public_key', 'cloud_preparation_key_id')))
        verifier = GrantVerifier(pairing, test_mode=self._test_transport(), still_linked=still_linked)
        document = await self._preparation_worker.async_call('read')
        meta = document['_preparation']
        await ws.send(json.dumps({'v': 1, 'type': 'hello', 'store_id': meta['store_id'],
                                  'capabilities': ['preparation_v1'], 'document_revision': meta['document_revision']}))
        welcome = parse_frame(await asyncio.wait_for(ws.recv(), timeout=5))
        if set(welcome) != {'v', 'type', 'connection_id'} or welcome['v'] != 1 or welcome['type'] != 'welcome':
            raise RuntimeError('Invalid preparation welcome')
        protocol = ProtocolSession(self._preparation_worker, verifier, welcome['connection_id'])
        async def watch():
            while True:
                await asyncio.sleep(0.1)
                if self._restart_event.is_set() or not still_linked():
                    await ws.close()
                    return
                while True:
                    try:
                        event = self._preparation_events.get_nowait()
                    except _native('queue').Empty:
                        break
                    if event['store_id'] == meta['store_id']:
                        await ws.send(json.dumps(event, ensure_ascii=False, allow_nan=False))
        watcher = asyncio.create_task(watch())
        try:
            async for raw in ws:
                message = parse_frame(raw)
                if message.get('type') == 'probe':
                    response = await protocol.probe(message)
                    self._status = 'connected'
                elif message.get('type') == 'request':
                    response = await protocol.execute(message)
                else:
                    raise RuntimeError('Unsupported preparation protocol message')
                await ws.send(json.dumps(response, ensure_ascii=False, allow_nan=False))
        finally:
            watcher.cancel()
            try:
                await watcher
            except asyncio.CancelledError:
                pass

    async def _session(self, ws):
        heartbeat = asyncio.create_task(self._heartbeat(ws))
        poller = asyncio.create_task(self._sync_poller(ws))
        try:
            async for raw in ws:
                try:
                    msg = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                await self._handle_event(msg)
        finally:
            heartbeat.cancel()
            poller.cancel()
            for t in (heartbeat, poller):
                try:
                    await t
                except asyncio.CancelledError:
                    pass

    async def _heartbeat(self, ws):
        elapsed = 0.0
        while True:
            await asyncio.sleep(1.0)
            elapsed += 1.0
            if self._restart_event.is_set():
                await ws.close()
                return
            if elapsed >= _HEARTBEAT_INTERVAL:
                elapsed = 0.0
                try:
                    await ws.send(json.dumps({"event": "device:status"}))
                except Exception:
                    break

    async def _sync_poller(self, ws):
        """Poll for outbound sync requests every 100ms; implements debounce for notify."""
        while True:
            await asyncio.sleep(0.1)

            # Force push — send immediately
            if self._force_data is not None:
                data = self._force_data
                self._force_data = None
                self._notify_data = None  # discard any pending notify for same data
                await self._send_payload(ws, data)
                continue

            # Debounced notify push
            if self._notify_data is not None:
                if time.monotonic() - self._notify_time >= _SYNC_DEBOUNCE:
                    data = self._notify_data
                    self._notify_data = None
                    await self._send_payload(ws, data)

    async def _send_payload(self, ws, data):
        try:
            await ws.send(json.dumps({
                "event": "sync:program",
                "data": data,
                "version": self._cloud_version,
            }))
        except Exception as exc:
            logger.warning("Failed to send sync:program: %s", exc)

    async def _handle_event(self, msg):
        cfg = self._load_config()
        if cfg.get('cloud_mode', 'legacy_sync') != 'legacy_sync' or cfg.get('preparation_store_enabled'):
            return
        event = msg.get("event")
        data = msg.get("data", {})
        if event == "sync:program":
            await self._apply_program(data, msg.get("version", 0))
        elif event == "sync:media:add":
            asyncio.get_event_loop().run_in_executor(None, self._download_media, data)
        elif event == "sync:media:delete":
            self._delete_media(data)

    async def _apply_program(self, data, version: int = 0):
        try:
            store = PreparationStore(DATA_FILE, sleeper=_native("time").sleep)
            await asyncio.get_running_loop().run_in_executor(None, store.write_legacy, data)
            self._cloud_version = version
            logger.info("sync:program applied from cloud (version %s)", version)
        except Exception as exc:
            logger.error("Failed to apply sync:program: %s", exc)
            return
        # Signal the app.py eventlet background pump instead of calling socketio.emit
        # directly — calling it from this asyncio OS thread causes greenlet cross-thread crash.
        self._pending_ui_notify = True

    # ── Media helpers (run in executor) ──────────────────────────────────────

    def _download_media(self, data):
        import urllib.request
        url = data.get("url", "")
        filename = os.path.basename(data.get("filename", ""))
        if not url or not filename:
            return
        dest_dir = os.path.join("media", "images")
        os.makedirs(dest_dir, exist_ok=True)
        dest = os.path.join(dest_dir, filename)
        try:
            urllib.request.urlretrieve(url, dest)
            logger.info("Downloaded media: %s", filename)
        except Exception as exc:
            logger.error("Failed to download %s: %s", filename, exc)

    def _delete_media(self, data):
        filename = os.path.basename(data.get("filename", ""))
        if not filename:
            return
        for subdir in ("images", "videos"):
            path = os.path.join("media", subdir, filename)
            if os.path.exists(path):
                try:
                    os.remove(path)
                    logger.info("Deleted media: %s", filename)
                except Exception as exc:
                    logger.error("Failed to delete %s: %s", filename, exc)
                break


# Singleton — imported and used by app.py
agent = CloudAgent()
