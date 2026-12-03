"""One native command worker with bounded queue; no Socket.IO in its OS thread."""
import sys

from preparation_service import PreparationService, WRITE_ACTIONS
from preparation_store import PreparationError, PreparationStore


def _native(name):
    if "eventlet.patcher" in sys.modules:
        return sys.modules["eventlet.patcher"].original(name)
    return __import__(name)


class PreparationWorker:
    def __init__(self, path="data/program.json", *, clock=None):
        self.threading, self.queue, self.time = (_native(name) for name in ("threading", "queue", "time"))
        self.store = PreparationStore(path, clock=clock, sleeper=self.time.sleep)
        self.service = PreparationService(self.store)
        self.commands = self.queue.Queue(maxsize=32)
        self.events = self.queue.Queue(maxsize=32)
        self.thread = self.threading.Thread(target=self._run, name="preparation-store", daemon=True)
        self.thread.start()

    def call(self, method, *args, timeout=10, **kwargs):
        """Blocking native caller. Eventlet callers MUST wrap with tpool.execute."""
        job = {"done": self.threading.Event(), "method": method, "args": args, "kwargs": kwargs,
               "deadline": self.time.monotonic() + timeout}
        try:
            self.commands.put_nowait(job)
        except self.queue.Full:
            raise PreparationError(503, "host_busy", "Preparation command queue is full.") from None
        if not job["done"].wait(max(0, job["deadline"] - self.time.monotonic())):
            # A native file commit may still finish; its receipt is authoritative.
            mutation = method in ("save_document", "set_lock", "set_cloud_editing", "execute_lan") or (method == "execute" and args and args[0] in WRITE_ACTIONS)
            raise PreparationError(504, "outcome_unknown" if mutation else "host_timeout",
                                   "Preparation command did not respond before its deadline.")
        if "error" in job:
            raise job["error"]
        return job.get("result")

    async def async_call(self, method, *args, timeout=10, **kwargs):
        import asyncio
        loop = asyncio.get_running_loop()
        future = loop.create_future()
        def resolve(job):
            if not future.done():
                if 'error' in job:
                    future.set_exception(job['error'])
                else:
                    future.set_result(job.get('result'))
        job = {'done': self.threading.Event(), 'method': method, 'args': args, 'kwargs': kwargs,
               'deadline': self.time.monotonic() + timeout,
               'callback': lambda job: loop.call_soon_threadsafe(resolve, job)}
        try:
            self.commands.put_nowait(job)
        except self.queue.Full:
            raise PreparationError(503, 'host_busy', 'Preparation command queue is full.') from None
        try:
            return await asyncio.wait_for(future, timeout=timeout)
        except asyncio.TimeoutError:
            mutation = method in ('save_document', 'set_lock', 'set_cloud_editing', 'execute_lan') or (method == 'execute' and args and args[0] in WRITE_ACTIONS)
            raise PreparationError(504, 'outcome_unknown' if mutation else 'host_timeout', 'Preparation command deadline elapsed.') from None

    def _run(self):
        while True:
            job = self.commands.get()
            if job is None:
                return
            try:
                if self.time.monotonic() >= job["deadline"]:
                    raise PreparationError(503, "host_busy", "Preparation command expired in the queue.")
                method = job["method"]
                if method in {"read", "initialize", "write_legacy"}:
                    target = getattr(self.store, method)
                elif method in {"execute", "save_document", "set_lock", "set_cloud_editing", "set_live_program", "execute_lan"}:
                    target = getattr(self.service, method)
                else:
                    raise PreparationError(403, "permission_denied", "Unsupported worker operation.")
                # Grant/deadline is checked again after file-lock acquisition.
                kwargs = dict(job["kwargs"])
                if method == "execute":
                    authorize = kwargs.get("authorize")
                    def check():
                        if self.time.monotonic() >= job["deadline"]:
                            raise PreparationError(503, "host_busy", "Command expired before execution.")
                        if authorize:
                            authorize()
                    kwargs["authorize"] = check
                result = target(*job["args"], **kwargs)
                event = result[2] if isinstance(result, tuple) and len(result) == 3 else (
                    result if method == "set_live_program" else None)
                if event:
                    self._publish(event)
                job["result"] = result
            except Exception as error:
                job["error"] = error
            finally:
                job["done"].set()
                callback = job.get("callback")
                if callback:
                    try:
                        callback(job)
                    except RuntimeError:
                        pass  # Disconnected/closed event loop; committed receipt remains authoritative.

    def _publish(self, event):
        try:
            self.events.put_nowait(event)
        except self.queue.Full:
            # Coalesce only metadata, retaining all changed IDs and latest revision.
            ids = set(event["program_ids"])
            while True:
                try:
                    ids.update(self.events.get_nowait()["program_ids"])
                except self.queue.Empty:
                    break
            self.events.put_nowait({**event, "program_ids": sorted(ids)})

    def close(self):
        self.commands.put(None, timeout=2)
        self.thread.join(timeout=12)
        if self.thread.is_alive():
            raise RuntimeError("Preparation worker did not stop")
