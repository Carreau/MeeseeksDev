"""
Send analytics events (backport timings, crashes, GitHub rate limits...) to a
small HTTP collector, see ``events-worker/`` for a Cloudflare Worker one.

Replaces keen.io. Configured with two environment variables:

``EVENTS_URL``
    Where to POST events. Unset: events are only printed (except ``gh-rate``).
``EVENTS_TOKEN``
    Sent as ``Authorization: Bearer <token>``.

Events are queued and sent by a background thread, in batches, so that
recording one never slows down or breaks a command. When the collector is
down, events are dropped (and printed) rather than piling up.
"""

import atexit
import json
import os
import queue
import threading
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

import httpx

MAX_QUEUE = 1000
MAX_BATCH = 100
TIMEOUT = httpx.Timeout(10.0)
# One per GitHub API call: too noisy to print when there is nowhere to send it.
QUIET = {"gh-rate"}


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


class EventSender:
    def __init__(self, url: str = "", token: str = "") -> None:
        self.url = url
        self.token = token
        self._queue: "queue.Queue[Dict[str, Any]]" = queue.Queue(MAX_QUEUE)
        self._thread: Optional[threading.Thread] = None
        self._lock = threading.Lock()

    def add_event(self, collection: str, data: Dict[str, Any]) -> None:
        event = {"collection": collection, "timestamp": _now(), "data": data}
        if not self.url:
            if collection not in QUIET:
                print("event:", json.dumps(event, default=str))
            return
        try:
            self._queue.put_nowait(event)
        except queue.Full:
            print("event queue full, dropping:", json.dumps(event, default=str))
            return
        self._ensure_thread()

    def _ensure_thread(self) -> None:
        with self._lock:
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(target=self._run, name="events", daemon=True)
                self._thread.start()

    def _take_batch(self, block: bool = True) -> List[Dict[str, Any]]:
        batch = [self._queue.get(block=block)] if block else []
        while len(batch) < MAX_BATCH:
            try:
                batch.append(self._queue.get_nowait())
            except queue.Empty:
                break
        return batch

    def send(self, batch: List[Dict[str, Any]]) -> bool:
        """POST one batch; never raises."""
        headers = {"Authorization": f"Bearer {self.token}"} if self.token else {}
        try:
            r = httpx.post(self.url, json=batch, headers=headers, timeout=TIMEOUT)
            r.raise_for_status()
            return True
        except Exception as e:
            print(f"events: could not send {len(batch)} event(s): {e!r}")
            for event in batch:
                print("   ", json.dumps(event, default=str))
            return False

    def flush(self) -> None:
        """Send whatever is queued, from the calling thread."""
        if not self.url:
            return
        while True:
            batch = self._take_batch(block=False)
            if not batch:
                return
            self.send(batch)

    def _run(self) -> None:
        while True:
            self.send(self._take_batch())


sender = EventSender(os.environ.get("EVENTS_URL", ""), os.environ.get("EVENTS_TOKEN", ""))
# Dyno restarts: send what the background thread did not get to yet.
atexit.register(sender.flush)


def add_event(collection: str, data: Dict[str, Any]) -> None:
    """Record an event; never raises, never blocks on the network."""
    try:
        sender.add_event(collection, data)
    except Exception as e:
        print(f"events: failed to record {collection} {data}: {e!r}")
