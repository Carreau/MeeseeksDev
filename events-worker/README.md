# meeseeksdev-events

A small Cloudflare Worker that stores the bot's analytics events in D1. It
replaces keen.io (see `meeseeksdev/meeseeksbox/events.py` for the bot side).

Events recorded today: `deploy`, `backport_stats` (clone/fork/clean timings,
success, failure reason), `backport_infering_branch`, `fork_wait`, `error`
(`git_crash`, `unknown_crash`) and `gh-rate` (GitHub rate limit, one per API
call).

## Cost

Fits in the Workers free plan: 100,000 requests/day, and D1 free gives
100,000 written rows/day and 5 GB. The bot sends events in batches, so the
Worker sees far fewer requests than there are events.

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

Then on Heroku set `EVENTS_URL` to the Worker's URL (for example
`https://meeseeksdev-events.<account>.workers.dev/`) and `EVENTS_TOKEN` to
the WRITE_TOKEN, and remove the keen add-on.

## Query

```sh
curl -H "Authorization: Bearer $READ_TOKEN" "$URL/summary?since=2026-12-01"
curl -H "Authorization: Bearer $READ_TOKEN" "$URL/?collection=backport_stats&limit=20"
npx wrangler d1 execute meeseeksdev-events --remote --command \
  "SELECT json_extract(data, '$.reason') AS reason, count(*) FROM events
   WHERE collection = 'backport_stats' GROUP BY reason"
```
