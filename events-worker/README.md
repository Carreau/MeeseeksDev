# meeseeksdev-events

A small Cloudflare Worker that stores the bot's analytics events in D1 and
serves the public usage dashboard that https://meeseeksbox.github.io/ used to
draw from keen.io. Bot side: `meeseeksdev/meeseeksbox/events.py`.

| Path | Who | What |
| --- | --- | --- |
| `POST /events` | bot (`WRITE_TOKEN`) | store a batch of events |
| `GET /` | public | the dashboard (`src/dashboard.html`) |
| `GET /stats/<name>` | public, CORS, cached 1h | aggregates, no user names: `activity`, `backport-outcomes`, `backports-by-org`, `backports-total` |
| `GET /api/summary`, `GET /api/events?collection=` | `READ_TOKEN` | raw data |

`src/dashboard.html` also works copied to another site (meeseeksbox.github.io,
scientific-python.org): set `data-api` on its `<html>` to the Worker's URL.

## Cost

Free plan. The bot records about 4,000 events a day (mostly `post` and
`ignore_org_missing`, one per webhook) and sends them in batches, so the Worker
sees a few hundred requests and D1 a few thousand row writes a day (limits:
100,000 each). Rows are small; years of history stay far below D1's 5 GB.
Dashboard queries are cached for an hour.

## Transition from Keen

1. **Deploy the Worker** (below).

1. **Run both for a week**: on Heroku set `EVENTS_URL=https://<worker>/events`
   and `EVENTS_TOKEN=<WRITE_TOKEN>`, keep the keen add-on. With both
   configured the bot sends every event to Keen and to the Worker. Compare the
   new dashboard with the old page.

1. **Copy the history** from Keen, up to the time `EVENTS_URL` was set:

   ```sh
   KEEN_PROJECT_ID=... KEEN_READ_KEY=... EVENTS_TOKEN=<WRITE_TOKEN> \
     python import_keen.py https://<worker>/events --until <when EVENTS_URL was set>
   ```

   This copies `dispatch`, `backport_stats` and the other small collections
   (about 70,000 events, a few minutes). Events keep their Keen id, so
   re-running is safe. The `post`, `ignore_org_missing` and `gh-rate`
   collections (millions of rows, not on the dashboard) are skipped unless
   named with `--collections`.

1. **Point the page at the Worker**: replace meeseeksbox.github.io's
   `index.html` with `src/dashboard.html` (with `data-api` set), or redirect
   it, or host it on scientific-python.org.

1. **Turn Keen off**: `heroku addons:destroy keen` (removes the `KEEN_*`
   vars; the bot then sends to the Worker only).

## Deploy

```sh
cd events-worker
npx wrangler d1 create meeseeksdev-events      # paste the id into wrangler.toml
npx wrangler d1 execute meeseeksdev-events --remote --file schema.sql
python -c "import secrets; print(secrets.token_urlsafe(32))"   # twice
npx wrangler secret put WRITE_TOKEN
npx wrangler secret put READ_TOKEN
npx wrangler deploy
```

## Query

```sh
curl "$URL/stats/backports-by-org"
curl -H "Authorization: Bearer $READ_TOKEN" "$URL/api/summary?since=2026-12-01"
npx wrangler d1 execute meeseeksdev-events --remote --command \
  "SELECT json_extract(data, '$.reason') AS reason, count(*) FROM events
   WHERE collection = 'backport_stats' GROUP BY reason"
```

## Local test

```sh
printf 'WRITE_TOKEN=w\nREAD_TOKEN=r\n' > .dev.vars
npx wrangler d1 execute meeseeksdev-events --local --file schema.sql
npx wrangler dev --local     # then import_keen.py http://localhost:8787/events ...
```
