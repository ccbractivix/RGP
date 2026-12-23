CREATE TABLE IF NOT EXISTS library (
  id             TEXT PRIMARY KEY,
  title          TEXT NOT NULL,
  title_line2    TEXT,
  title_line3    TEXT,
  type           TEXT NOT NULL CHECK (type IN ('movie', 'live_event', 'video')),
  mpaa_rating    TEXT,
  runtime_min    INT,
  genres         TEXT[],
  imdb_rating    FLOAT,
  release_year   TEXT,
  poster_url     TEXT,
  ticket_url     TEXT,
  custom_art     TEXT,
  version_label  TEXT,
  parent_id      TEXT REFERENCES library(id) ON DELETE SET NULL,
  is_holiday     BOOLEAN NOT NULL DEFAULT false,
  kid_friendly_trailers_only BOOLEAN NOT NULL DEFAULT false,
  last_updated   TIMESTAMPTZ DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS schedule (
  id             UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  date           DATE NOT NULL,
  start_time     TIME NOT NULL,
  library_id     TEXT NOT NULL REFERENCES library(id) ON DELETE CASCADE,
  is_inherited   BOOLEAN DEFAULT false,
  notes          TEXT,
  UNIQUE(date, start_time)
);

CREATE TABLE IF NOT EXISTS trailer_inventory (
  clip_id       TEXT PRIMARY KEY,
  library_id    TEXT,
  filename      TEXT NOT NULL,
  duration_sec  DOUBLE PRECISION,
  state         TEXT NOT NULL CHECK (state IN ('available', 'unreadable', 'missing')),
  child_approved BOOLEAN NOT NULL DEFAULT false,
  disabled      BOOLEAN NOT NULL DEFAULT false,
  last_seen_at  TIMESTAMPTZ,
  updated_at    TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS main_features (
  date       DATE PRIMARY KEY,
  library_id TEXT NOT NULL REFERENCES library(id) ON DELETE CASCADE,
  start_time TIME NOT NULL
);

CREATE TABLE IF NOT EXISTS trailer_inventory_sync (
  id            BOOLEAN PRIMARY KEY DEFAULT true CHECK (id),
  scan_id       TEXT,
  completed_at  TIMESTAMPTZ,
  complete      BOOLEAN NOT NULL DEFAULT false
);

CREATE TABLE IF NOT EXISTS settings (
  key            TEXT PRIMARY KEY,
  value          TEXT
);

CREATE TABLE IF NOT EXISTS theater_closures (
  date             DATE PRIMARY KEY,
  type             TEXT NOT NULL CHECK (type IN ('maintenance', 'private_meeting')),
  expected_reopen  TEXT
);
