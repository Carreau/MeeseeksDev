"""Analytics events (meeseeksbox/events.py)."""

import json
import time

import httpx

from ..meeseeksbox import events
from ..meeseeksbox.events import EventSender, KeenSink, WorkerSink, sinks_from_env


class FakePost:
    def __init__(self, status=200):
        self.status = status
        self.calls = []

    def __call__(self, url, json=None, headers=None, timeout=None):
        self.calls.append((url, json, headers))
        return httpx.Response(self.status, request=httpx.Request("POST", url))


def event(i=0, collection="fork_wait"):
    return {"id": str(i), "collection": collection, "timestamp": "t", "data": {"n": i}}


def test_no_sink_prints(capsys):
    EventSender().add_event("error", {"git_crash": 1})
    out = capsys.readouterr().out
    assert out.startswith("event: ")
    e = json.loads(out.removeprefix("event: "))
    assert e["collection"] == "error"
    assert e["data"] == {"git_crash": 1}
    assert e["id"]


def test_no_sink_gh_rate_is_quiet(capsys):
    EventSender().add_event("gh-rate", {"limit": 5000})
    assert capsys.readouterr().out == ""


def test_sinks_from_env():
    assert sinks_from_env({}) == []
    sinks = sinks_from_env(
        {
            "EVENTS_URL": "https://w/events",
            "EVENTS_TOKEN": "tok",
            "KEEN_PROJECT_ID": "p",
            "KEEN_WRITE_KEY": "wk",
            "KEEN_API_URL": "https://api.keen.io:443",
        }
    )
    assert [s.name for s in sinks] == ["worker", "keen"]
    assert isinstance(sinks[1], KeenSink)
    assert sinks[1].url == "https://api.keen.io:443/3.0/projects/p/events"
    assert [s.name for s in sinks_from_env({"KEEN_PROJECT_ID": "p"})] == []


def test_worker_batches_and_token(monkeypatch):
    post = FakePost()
    monkeypatch.setattr(httpx, "post", post)
    s = EventSender([WorkerSink("https://events.example/events", "tok")])
    # Fill the queue without starting the thread, then flush synchronously.
    for i in range(events.MAX_BATCH + 3):
        s._queue.put_nowait(event(i))
    s.flush()
    assert [len(c[1]) for c in post.calls] == [events.MAX_BATCH, 3]
    url, body, headers = post.calls[0]
    assert url == "https://events.example/events"
    assert headers == {"Authorization": "Bearer tok"}
    assert body[0] == event(0)


def test_keen_payload(monkeypatch):
    post = FakePost()
    monkeypatch.setattr(httpx, "post", post)
    s = EventSender([KeenSink("p", "wk")])
    s.send([event(1), event(2, "error"), event(3)])
    url, body, headers = post.calls[0]
    assert url == "https://api.keen.io/3.0/projects/p/events"
    assert headers == {"Authorization": "wk"}
    assert body == {
        "fork_wait": [{"n": 1, "keen": {"timestamp": "t"}}, {"n": 3, "keen": {"timestamp": "t"}}],
        "error": [{"n": 2, "keen": {"timestamp": "t"}}],
    }


def test_one_sink_failing_does_not_stop_the_other(monkeypatch, capsys):
    calls = []

    def post(url, json=None, headers=None, timeout=None):
        calls.append(url)
        status = 500 if "keen" in url else 200
        return httpx.Response(status, request=httpx.Request("POST", url))

    monkeypatch.setattr(httpx, "post", post)
    s = EventSender([KeenSink("p", "wk"), WorkerSink("https://w/events")])
    assert s.send([event()]) is False
    assert calls == ["https://api.keen.io/3.0/projects/p/events", "https://w/events"]
    assert "could not send 1 event(s) to keen" in capsys.readouterr().out


def test_background_thread_sends(monkeypatch):
    post = FakePost()
    monkeypatch.setattr(httpx, "post", post)
    s = EventSender([WorkerSink("https://events.example/")])
    s.add_event("deploy", {"version": 3})
    for _ in range(100):
        if post.calls:
            break
        time.sleep(0.01)
    assert post.calls[0][1][0]["collection"] == "deploy"
    assert post.calls[0][2] == {}


def test_full_queue_drops(monkeypatch, capsys):
    s = EventSender([WorkerSink("https://events.example/")])
    monkeypatch.setattr(s, "_ensure_thread", lambda: None)
    for _ in range(events.MAX_QUEUE + 1):
        s.add_event("fork_wait", {})
    assert "queue full" in capsys.readouterr().out
    assert s._queue.qsize() == events.MAX_QUEUE
