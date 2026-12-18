CREATE TABLE IF NOT EXISTS events (
  id TEXT UNIQUE,            -- sender's id (keen.id for imported history); dedupes retries
  collection TEXT NOT NULL,
  ts TEXT NOT NULL,          -- when the bot recorded it (UTC, ISO 8601)
  received TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
  data TEXT NOT NULL         -- JSON object, query with json_extract()
);
CREATE INDEX IF NOT EXISTS events_collection_ts ON events (collection, ts);
