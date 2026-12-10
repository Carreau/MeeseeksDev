"""Analytics events (meeseeksbox/events.py)."""

import json
import time

import httpx

from ..meeseeksbox import events
from ..meeseeksbox.events import EventSender


class FakePost:
    def __init__(self, status=200):
        self.status = status
        self.calls = []

    def __call__(self, url, json=None, headers=None, timeout=None):
        self.calls.append((url, json, headers))
        return httpx.Response(self.status, request=httpx.Request("POST", url))


def test_no_url_prints(capsys):
    EventSender().add_event("error", {"git_crash": 1})
    out = capsys.readouterr().out
    assert out.startswith("event: ")
    event = json.loads(out.removeprefix("event: "))
    assert event["collection"] == "error"
    assert event["data"] == {"git_crash": 1}


def test_no_url_gh_rate_is_quiet(capsys):
    EventSender().add_event("gh-rate", {"limit": 5000})
    assert capsys.readouterr().out == ""


def test_batches_and_token(monkeypatch):
    post = FakePost()
    monkeypatch.setattr(httpx, "post", post)
    s = EventSender("https://events.example/", "tok")
    # Fill the queue without starting the thread, then flush synchronously.
    for i in range(events.MAX_BATCH + 3):
        s._queue.put_nowait({"collection": "fork_wait", "timestamp": "t", "data": {"n": i}})
    s.flush()
    assert [len(c[1]) for c in post.calls] == [events.MAX_BATCH, 3]
    url, body, headers = post.calls[0]
    assert url == "https://events.example/"
    assert headers == {"Authorization": "Bearer tok"}
    assert body[0]["data"] == {"n": 0}


def test_background_thread_sends(monkeypatch):
    post = FakePost()
    monkeypatch.setattr(httpx, "post", post)
    s = EventSender("https://events.example/")
    s.add_event("deploy", {"version": 3})
    for _ in range(100):
        if post.calls:
            break
        time.sleep(0.01)
    assert post.calls[0][1][0]["collection"] == "deploy"
    assert post.calls[0][2] == {}


def test_failure_never_raises(monkeypatch, capsys):
    monkeypatch.setattr(httpx, "post", FakePost(status=500))
    s = EventSender("https://events.example/")
    assert s.send([{"collection": "error", "data": {}}]) is False
    assert "could not send 1 event" in capsys.readouterr().out


def test_full_queue_drops(monkeypatch, capsys):
    s = EventSender("https://events.example/")
    monkeypatch.setattr(s, "_ensure_thread", lambda: None)
    for _ in range(events.MAX_QUEUE + 1):
        s.add_event("fork_wait", {})
    assert "queue full" in capsys.readouterr().out
    assert s._queue.qsize() == events.MAX_QUEUE
