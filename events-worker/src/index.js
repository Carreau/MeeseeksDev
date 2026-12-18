// Minimal keen.io replacement for MeeseeksDev: stores events in D1 and serves
// the public usage dashboard (what meeseeksbox.github.io showed from Keen).
//
//   POST /events          Authorization: Bearer WRITE_TOKEN
//                         body: [{"id": "...", "collection": "...", "timestamp": "...", "data": {...}}, ...]
//   GET  /                the dashboard
//   GET  /stats/<name>    public aggregates used by the dashboard (no user names), cached
//   GET  /api/summary?since=2026-12-01                  counts per collection   } Authorization:
//   GET  /api/events?collection=backport_stats&limit=20 raw events             } Bearer READ_TOKEN
//
// Anything fancier: `wrangler d1 execute meeseeksdev-events --remote --command "SELECT ..."`.

import DASHBOARD from "./dashboard.html";

const MAX_BATCH = 500;
const COLLECTION_RE = /^[\w.-]{1,64}$/;
const STATS_TTL = 3600; // seconds

const CORS = {
  "access-control-allow-origin": "*",
  "access-control-allow-methods": "GET",
};

function json(body, status = 200, headers = {}) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json", ...headers },
  });
}

async function sameToken(given, expected) {
  if (!expected || !given) return false;
  // Compare digests so the comparison does not leak the token's length or prefix.
  const enc = new TextEncoder();
  const [a, b] = await Promise.all([
    crypto.subtle.digest("SHA-256", enc.encode(given)),
    crypto.subtle.digest("SHA-256", enc.encode(expected)),
  ]);
  return crypto.subtle.timingSafeEqual(a, b);
}

function bearer(request) {
  const h = request.headers.get("authorization") || "";
  return h.startsWith("Bearer ") ? h.slice(7) : "";
}

function daysAgo(days) {
  return new Date(Date.now() - days * 86400 * 1000).toISOString();
}

async function ingest(request, env) {
  if (!(await sameToken(bearer(request), env.WRITE_TOKEN))) {
    return json({ error: "unauthorized" }, 401);
  }
  let events;
  try {
    events = await request.json();
  } catch {
    return json({ error: "body must be JSON" }, 400);
  }
  if (!Array.isArray(events)) events = [events];
  if (events.length > MAX_BATCH) {
    return json({ error: `at most ${MAX_BATCH} events per request` }, 413);
  }
  const now = new Date().toISOString();
  const stmts = [];
  for (const e of events) {
    if (!e || typeof e.collection !== "string" || !COLLECTION_RE.test(e.collection)) {
      return json({ error: "each event needs a collection name" }, 400);
    }
    const id = typeof e.id === "string" && e.id ? e.id : null;
    const ts = typeof e.timestamp === "string" ? e.timestamp : now;
    stmts.push(
      env.DB.prepare(
        "INSERT OR IGNORE INTO events (id, collection, ts, data) VALUES (?, ?, ?, ?)",
      ).bind(id, e.collection, ts, JSON.stringify(e.data ?? {})),
    );
  }
  let stored = 0;
  if (stmts.length) {
    const results = await env.DB.batch(stmts);
    stored = results.reduce((n, r) => n + (r.meta?.changes ?? 0), 0);
  }
  return json({ received: stmts.length, stored });
}

async function api(request, env, url) {
  if (!(await sameToken(bearer(request), env.READ_TOKEN))) {
    return json({ error: "unauthorized" }, 401);
  }
  const since = url.searchParams.get("since") || "1970-01-01";
  if (url.pathname === "/api/summary") {
    const { results } = await env.DB.prepare(
      "SELECT collection, count(*) AS n, min(ts) AS first, max(ts) AS last " +
        "FROM events WHERE ts >= ? GROUP BY collection ORDER BY n DESC",
    )
      .bind(since)
      .all();
    return json(results);
  }
  if (url.pathname === "/api/events") {
    const collection = url.searchParams.get("collection");
    if (!collection) return json({ error: "collection is required" }, 400);
    const limit = Math.min(parseInt(url.searchParams.get("limit") || "100", 10) || 100, 1000);
    const { results } = await env.DB.prepare(
      "SELECT id, ts, data FROM events WHERE collection = ? AND ts >= ? ORDER BY ts DESC LIMIT ?",
    )
      .bind(collection, since, limit)
      .all();
    return json(results.map((r) => ({ id: r.id, timestamp: r.ts, data: JSON.parse(r.data) })));
  }
  return json({ error: "not found" }, 404);
}

// Public aggregates. Test repositories (".../test1...") are left out, as on
// the Keen dashboard. Weeks start on Monday (UTC).
const WEEK = "date(ts, 'weekday 0', '-6 days')";
const REPO = "json_extract(data, '$.mention.repository')";
const IS_BACKPORT = "json_extract(data, '$.mention.command') LIKE '%backport%'";

const STATS = {
  // Commands per repository per week, last 52 weeks.
  activity: (db) =>
    db
      .prepare(
        `SELECT ${WEEK} AS week, ${REPO} AS repo, count(*) AS n FROM events
         WHERE collection = 'dispatch' AND ts >= ? AND ${REPO} NOT LIKE '%test1%'
         GROUP BY week, repo ORDER BY week`,
      )
      .bind(daysAgo(364)),
  // Backport requests per organisation, last 5 years.
  "backports-by-org": (db) =>
    db
      .prepare(
        `SELECT json_extract(data, '$.mention.organisation') AS org, count(*) AS n FROM events
         WHERE collection = 'dispatch' AND ts >= ? AND ${IS_BACKPORT}
         GROUP BY org ORDER BY n DESC`,
      )
      .bind(daysAgo(5 * 365)),
  // All backport requests ever, and per year.
  "backports-total": (db) =>
    db.prepare(
      `SELECT substr(ts, 1, 4) AS year, count(*) AS n FROM events
       WHERE collection = 'dispatch' AND ${IS_BACKPORT} AND ${REPO} NOT LIKE '%test1%'
       GROUP BY year ORDER BY year`,
    ),
  // Backport outcome (reason) per week, last 52 weeks.
  "backport-outcomes": (db) =>
    db
      .prepare(
        `SELECT ${WEEK} AS week, json_extract(data, '$.reason') AS reason, count(*) AS n
         FROM events
         WHERE collection = 'backport_stats' AND ts >= ?
           AND json_extract(data, '$.slug') NOT LIKE '%test1%'
         GROUP BY week, reason ORDER BY week`,
      )
      .bind(daysAgo(364)),
};

async function stats(request, env, ctx, name) {
  const query = STATS[name];
  if (!query) return json({ error: "not found" }, 404, CORS);
  const cache = caches.default;
  const key = new Request(new URL(request.url).toString(), { method: "GET" });
  const hit = await cache.match(key);
  if (hit) return hit;
  const { results } = await query(env.DB).all();
  const response = json(results, 200, {
    ...CORS,
    "cache-control": `public, max-age=${STATS_TTL}`,
  });
  ctx.waitUntil(cache.put(key, response.clone()));
  return response;
}

export default {
  async fetch(request, env, ctx) {
    const url = new URL(request.url);
    const path = url.pathname;
    if (request.method === "POST" && (path === "/events" || path === "/")) {
      return ingest(request, env);
    }
    if (request.method === "OPTIONS") return new Response(null, { headers: CORS });
    if (request.method !== "GET") return json({ error: "method not allowed" }, 405);
    if (path === "/" || path === "/index.html") {
      return new Response(DASHBOARD, {
        headers: { "content-type": "text/html; charset=utf-8", "cache-control": "max-age=300" },
      });
    }
    if (path.startsWith("/stats/")) return stats(request, env, ctx, path.slice(7));
    if (path.startsWith("/api/")) return api(request, env, url);
    return json({ error: "not found" }, 404);
  },
};
