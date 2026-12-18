#!/usr/bin/env python3
"""
Copy the bot's event history from keen.io into the events Worker.

    KEEN_PROJECT_ID=... KEEN_READ_KEY=... EVENTS_TOKEN=<WRITE_TOKEN> \\
        python import_keen.py https://<worker>/events --until 2026-12-14T00:00:00Z

Events are fetched month by month with Keen's extraction API and posted in
batches. Each keeps its keen.id, so running the script again (to resume after
an error, or to top up) does not duplicate anything.

--until should be when the bot started sending to the Worker (EVENTS_URL set):
during the overlap the bot writes to both, and the Worker already has those.

The very large, low-value collections (``post``, ``ignore_org_missing``,
``gh-rate``: millions of rows) are skipped unless named with --collections.
Standard library only.
"""

import argparse
import json
import os
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from typing import Any, Dict, Iterator, List, Tuple, Union

DEFAULT_COLLECTIONS = [
    "dispatch",
    "backport_stats",
    "fork_wait",
    "backport_infering_branch",
    "error",
    "deploy",
    "status",
    "started",
    "stopping",
    "gh-rate-limit",
]
BATCH = 500
KEEN = "https://api.keen.io/3.0/projects/{project}/queries/extraction"


def months(start: datetime, end: datetime) -> Iterator[Tuple[datetime, datetime]]:
    cur = datetime(start.year, start.month, 1, tzinfo=timezone.utc)
    while cur < end:
        nxt = datetime(cur.year + cur.month // 12, cur.month % 12 + 1, 1, tzinfo=timezone.utc)
        yield cur, min(nxt, end)
        cur = nxt


def iso(d: datetime) -> str:
    return d.strftime("%Y-%m-%dT%H:%M:%S.000Z")


def request(req: Union[str, urllib.request.Request], tries: int = 4) -> Any:
    for i in range(tries):
        try:
            with urllib.request.urlopen(req, timeout=120) as r:
                return json.load(r)
        except Exception as e:
            if i == tries - 1:
                raise
            print(f"   retrying after {e!r}", file=sys.stderr)
            time.sleep(2**i * 5)


def extract(
    project: str, key: str, collection: str, start: datetime, end: datetime
) -> List[Dict[str, Any]]:
    params = urllib.parse.urlencode(
        {
            "api_key": key,
            "event_collection": collection,
            "timeframe": json.dumps({"start": iso(start), "end": iso(end)}),
        }
    )
    result: List[Dict[str, Any]] = request(KEEN.format(project=project) + "?" + params)["result"]
    return result


def to_event(collection: str, e: Dict[str, Any]) -> Dict[str, Any]:
    meta = e.pop("keen")
    return {
        "id": f"keen:{meta['id']}",
        "collection": collection,
        "timestamp": meta["timestamp"],
        "data": e,
    }


def post(url: str, token: str, batch: List[Dict[str, Any]]) -> Any:
    req = urllib.request.Request(
        url,
        data=json.dumps(batch).encode(),
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        method="POST",
    )
    return request(req)


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    p.add_argument("url", help="the Worker's /events URL")
    p.add_argument("--until", required=True, help="ISO time to stop at (when EVENTS_URL was set)")
    p.add_argument("--since", default="2017-10-01T00:00:00Z")
    p.add_argument("--collections", default=",".join(DEFAULT_COLLECTIONS))
    p.add_argument("--dry-run", action="store_true", help="count, do not post")
    args = p.parse_args()

    project = os.environ["KEEN_PROJECT_ID"]
    key = os.environ["KEEN_READ_KEY"]
    token = os.environ.get("EVENTS_TOKEN", "")
    if not token and not args.dry_run:
        sys.exit("set EVENTS_TOKEN to the Worker's WRITE_TOKEN")

    since = datetime.fromisoformat(args.since.replace("Z", "+00:00"))
    until = datetime.fromisoformat(args.until.replace("Z", "+00:00"))
    for collection in args.collections.split(","):
        total = stored = 0
        for start, end in months(since, until):
            events = [
                to_event(collection, e) for e in extract(project, key, collection, start, end)
            ]
            total += len(events)
            for i in range(0, len(events), BATCH):
                if not args.dry_run:
                    stored += post(args.url, token, events[i : i + BATCH])["stored"]
            if events:
                print(f"{collection} {start:%Y-%m}: {len(events)}", file=sys.stderr)
        print(f"{collection}: {total} from keen, {stored} new in the Worker")


if __name__ == "__main__":
    main()
