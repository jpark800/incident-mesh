"""The server's worker: runs escalation checks and investigation jobs, and delivers the outbox."""

import logging
import threading
from collections import deque
from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor

log = logging.getLogger(__name__)

Job = Mapping[str, str]


class Runner:
    """Runs investigation jobs on a thread pool, one at a time per incident, in the order given.

    A run can take minutes with a real model, so it never holds up escalation checks.
    """

    def __init__(self, handle: Callable[[Job], None], workers: int):
        self.handle = handle
        self.pool = ThreadPoolExecutor(workers, "investigation") if workers else None
        self.queues: dict[str, deque[Job]] = {}
        self.lock = threading.Lock()
        self.idle = threading.Condition(self.lock)

    def submit(self, job: Job) -> None:
        incident_id = job["incident_id"]
        with self.lock:
            if incident_id in self.queues:
                self.queues[incident_id].append(job)
                return
            self.queues[incident_id] = deque([job])
        if self.pool is None:
            self._drain(incident_id)
        else:
            self.pool.submit(self._drain, incident_id)

    def wait(self, timeout: float | None = None) -> bool:
        """Wait until no job is queued or running. False if the timeout passed first."""
        with self.lock:
            return self.idle.wait_for(lambda: not self.queues, timeout)

    def shutdown(self) -> None:
        if self.pool is not None:
            self.pool.shutdown()

    def _drain(self, incident_id: str) -> None:
        while True:
            with self.lock:
                queue = self.queues[incident_id]
                if not queue:
                    del self.queues[incident_id]
                    self.idle.notify_all()
                    return
                job = queue.popleft()
            try:
                self.handle(job)
            except Exception:  # one failed job must not stop the incident's later jobs
                log.exception("investigation job %s failed", dict(job))
