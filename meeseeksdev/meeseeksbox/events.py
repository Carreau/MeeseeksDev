"""
Send analytics events (commands, backport timings, crashes, GitHub rate
limits...) to a small HTTP collector, see ``events-worker/`` for a Cloudflare
Worker one, and, while we transition away from it, to keen.io.

Configured with environment variables:

``EVENTS_URL``
    Where to POST events, e.g. ``https://<worker>/events``.
``EVENTS_TOKEN``
    Sent as ``Authorization: Bearer <token>``.
``KEEN_PROJECT_ID`` and ``KEEN_WRITE_KEY``
    Also send every event to keen.io (set by the Heroku keen add-on). Remove
    the add-on to stop.

With neither set, events are only printed (except ``gh-rate``).

Events are queued and sent by a background thread, in batches, so that
recording one never slows down or breaks a command. When a collector is down,
its events are dropped (and printed) rather than piling up.
"""

import atexit
import json
import os
import queue
import threading
import uuid
from collections import defaultdict
from datetime import datetime, timezone
from typing import Any, Dict, List, Mapping, Optional

import httpx

MAX_QUEUE = 1000
MAX_BATCH = 100
TIMEOUT = httpx.Timeout(10.0)
# One per GitHub API call: too noisy to print when there is nowhere to send it.
QUIET = {"gh-rate"}

Event = Dict[str, Any]


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


class Sink:
    name = "sink"

    def post(self, batch: List[Event]) -> None:
        raise NotImplementedError


class WorkerSink(Sink):
    """events-worker/: a JSON list of events, bearer token."""

    name = "worker"

    def __init__(self, url: str, token: str = "") -> None:
        self.url = url
        self.token = token

    def post(self, batch: List[Event]) -> None:
        headers = {"Authorization": f"Bearer {self.token}"} if self.token else {}
        r = httpx.post(self.url, json=batch, headers=headers, timeout=TIMEOUT)
        r.raise_for_status()


class KeenSink(Sink):
    """keen.io batch API: ``{collection: [event, ...]}``, write key as Authorization."""

    name = "keen"

    def __init__(self, project_id: str, write_key: str, base_url: str = "") -> None:
        base = (base_url or "https://api.keen.io").rstrip("/")
        self.url = f"{base}/3.0/projects/{project_id}/events"
        self.write_key = write_key

    def post(self, batch: List[Event]) -> None:
        payload: Dict[str, List[Event]] = defaultdict(list)
        for event in batch:
            payload[event["collection"]].append(
                {**event["data"], "keen": {"timestamp": event["timestamp"]}}
            )
        r = httpx.post(
            self.url,
            json=payload,
            headers={"Authorization": self.write_key},
            timeout=TIMEOUT,
        )
        r.raise_for_status()


class EventSender:
    def __init__(self, sinks: Optional[List[Sink]] = None) -> None:
        self.sinks = sinks or []
        self._queue: "queue.Queue[Event]" = queue.Queue(MAX_QUEUE)
        self._thread: Optional[threading.Thread] = None
        self._lock = threading.Lock()

    def add_event(self, collection: str, data: Dict[str, Any]) -> None:
        event = {
            "id": uuid.uuid4().hex,
            "collection": collection,
            "timestamp": _now(),
            "data": data,
        }
        if not self.sinks:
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

    def _take_batch(self, block: bool = True) -> List[Event]:
        batch = [self._queue.get(block=block)] if block else []
        while len(batch) < MAX_BATCH:
            try:
                batch.append(self._queue.get_nowait())
            except queue.Empty:
                break
        return batch

    def send(self, batch: List[Event]) -> bool:
        """POST one batch to every sink; never raises. True if all succeeded."""
        ok = True
        for sink in self.sinks:
            try:
                sink.post(batch)
            except Exception as e:
                ok = False
                print(f"events: could not send {len(batch)} event(s) to {sink.name}: {e!r}")
                for event in batch:
                    print("   ", json.dumps(event, default=str))
        return ok

    def flush(self) -> None:
        """Send whatever is queued, from the calling thread."""
        while self.sinks:
            batch = self._take_batch(block=False)
            if not batch:
                return
            self.send(batch)

    def _run(self) -> None:
        while True:
            self.send(self._take_batch())


def sinks_from_env(env: Mapping[str, str] = os.environ) -> List[Sink]:
    sinks: List[Sink] = []
    if env.get("EVENTS_URL"):
        sinks.append(WorkerSink(env["EVENTS_URL"], env.get("EVENTS_TOKEN", "")))
    if env.get("KEEN_PROJECT_ID") and env.get("KEEN_WRITE_KEY"):
        sinks.append(
            KeenSink(env["KEEN_PROJECT_ID"], env["KEEN_WRITE_KEY"], env.get("KEEN_API_URL", ""))
        )
    return sinks


sender = EventSender(sinks_from_env())
print("events: sending to", [s.name for s in sender.sinks] or "the logs only")
# Dyno restarts: send what the background thread did not get to yet.
atexit.register(sender.flush)


def add_event(collection: str, data: Dict[str, Any]) -> None:
    """Record an event; never raises, never blocks on the network."""
    try:
        sender.add_event(collection, data)
    except Exception as e:
        print(f"events: failed to record {collection} {data}: {e!r}")
