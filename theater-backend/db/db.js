'use strict';
const { Pool, types } = require('pg');

// pg parses DATE columns (OID 1082) into JavaScript Date objects by default.
// The rest of the codebase expects plain 'YYYY-MM-DD' strings, so override
// the parser to return the raw string from PostgreSQL.
types.setTypeParser(types.builtins.DATE, (val) => val);

const pool = new Pool({ connectionString: process.env.DATABASE_URL, ssl: process.env.NODE_ENV === 'production' ? { rejectUnauthorized: false } : false });

// Lightweight schema migrations — add columns if missing
(async () => {
  try {
    await pool.query('ALTER TABLE library ADD COLUMN IF NOT EXISTS release_year TEXT');
    await pool.query('ALTER TABLE library ADD COLUMN IF NOT EXISTS title_line2 TEXT');
    await pool.query('ALTER TABLE library ADD COLUMN IF NOT EXISTS title_line3 TEXT');
    await pool.query(`CREATE TABLE IF NOT EXISTS theater_closures (
      date             DATE PRIMARY KEY,
      type             TEXT NOT NULL CHECK (type IN ('maintenance', 'private_meeting')),
      expected_reopen  TEXT
    )`);
    await pool.query('ALTER TABLE library ADD COLUMN IF NOT EXISTS version_label TEXT');
    await pool.query('ALTER TABLE library ADD COLUMN IF NOT EXISTS parent_id TEXT REFERENCES library(id) ON DELETE SET NULL');
    await pool.query('ALTER TABLE library ADD COLUMN IF NOT EXISTS is_holiday BOOLEAN NOT NULL DEFAULT false');
    await pool.query('ALTER TABLE library ADD COLUMN IF NOT EXISTS kid_friendly_trailers_only BOOLEAN NOT NULL DEFAULT false');
    await pool.query(`CREATE TABLE IF NOT EXISTS main_features (
      date DATE PRIMARY KEY,
      library_id TEXT NOT NULL REFERENCES library(id) ON DELETE CASCADE,
      start_time TIME NOT NULL
    )`);
    await pool.query(`CREATE TABLE IF NOT EXISTS trailer_inventory (
      clip_id TEXT PRIMARY KEY,
      library_id TEXT,
      filename TEXT NOT NULL,
      duration_sec DOUBLE PRECISION,
      state TEXT NOT NULL CHECK (state IN ('available', 'unreadable', 'missing')),
      child_approved BOOLEAN NOT NULL DEFAULT false,
      disabled BOOLEAN NOT NULL DEFAULT false,
      last_seen_at TIMESTAMPTZ,
      updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
    )`);
    await pool.query(`CREATE TABLE IF NOT EXISTS trailer_inventory_sync (
      id BOOLEAN PRIMARY KEY DEFAULT true CHECK (id),
      scan_id TEXT,
      completed_at TIMESTAMPTZ,
      complete BOOLEAN NOT NULL DEFAULT false
    )`);
    await pool.query(`ALTER TABLE library
      DROP CONSTRAINT IF EXISTS library_type_check,
      ADD CONSTRAINT library_type_check CHECK (type IN ('movie', 'live_event', 'video'))`);
  } catch (error) {
    console.error('[db] Theater schema migration failed:', error);
  }
})();

module.exports = { query: (text, params) => pool.query(text, params), connect: () => pool.connect() };
