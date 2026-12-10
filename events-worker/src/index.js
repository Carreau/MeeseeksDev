// Minimal keen.io replacement for MeeseeksDev: stores events in D1.
//
//   POST /   Authorization: Bearer WRITE_TOKEN
//            body: [{"collection": "...", "timestamp": "...", "data": {...}}, ...]
//   GET  /?collection=backport_stats&since=2026-12-01&limit=100
//            Authorization: Bearer READ_TOKEN
//   GET  /summary?since=2026-12-01   counts per collection
//
// Anything fancier: `wrangler d1 execute meeseeksdev-events --remote --command "SELECT ..."`.

const MAX_BATCH = 500;
const COLLECTION_RE = /^[\w.-]{1,64}$/;

function json(body, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json" },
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
    const ts = typeof e.timestamp === "string" ? e.timestamp : now;
    stmts.push(
      env.DB.prepare("INSERT INTO events (collection, ts, data) VALUES (?, ?, ?)").bind(
        e.collection,
        ts,
        JSON.stringify(e.data ?? {}),
      ),
    );
  }
  if (stmts.length) await env.DB.batch(stmts);
  return json({ stored: stmts.length });
}

async function query(request, env, url) {
  if (!(await sameToken(bearer(request), env.READ_TOKEN))) {
    return json({ error: "unauthorized" }, 401);
  }
  const since = url.searchParams.get("since") || "1970-01-01";
  if (url.pathname === "/summary") {
    const { results } = await env.DB.prepare(
      "SELECT collection, count(*) AS n, min(ts) AS first, max(ts) AS last " +
        "FROM events WHERE ts >= ? GROUP BY collection ORDER BY n DESC",
    )
      .bind(since)
      .all();
    return json(results);
  }
  const collection = url.searchParams.get("collection");
  if (!collection) return json({ error: "collection is required" }, 400);
  const limit = Math.min(parseInt(url.searchParams.get("limit") || "100", 10) || 100, 1000);
  const { results } = await env.DB.prepare(
    "SELECT ts, data FROM events WHERE collection = ? AND ts >= ? ORDER BY ts DESC LIMIT ?",
  )
    .bind(collection, since, limit)
    .all();
  return json(results.map((r) => ({ timestamp: r.ts, data: JSON.parse(r.data) })));
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    if (request.method === "POST" && url.pathname === "/") return ingest(request, env);
    if (request.method === "GET" && (url.pathname === "/" || url.pathname === "/summary")) {
      return query(request, env, url);
    }
    return json({ error: "not found" }, 404);
  },
};
