'use strict';
const crypto = require('crypto');
const express = require('express');
const db = require('../db/db');
const { getRange, getClosures } = require('../services/schedule-data');
const { TIMEZONE, addCalendarDays, isValidDate, localDate } = require('../services/manager-dashboard');
const router = express.Router();

function authenticate(req, res, next) {
  const expected = process.env.PLAYER_SYNC_TOKEN;
  const supplied = (req.headers.authorization || '').replace(/^Bearer\s+/i, '');
  if (!expected) return res.status(503).json({ error: 'Player sync is not configured' });
  const a = Buffer.from(supplied);
  const b = Buffer.from(expected);
  if (a.length !== b.length || !crypto.timingSafeEqual(a, b)) {
    return res.status(401).json({ error: 'Unauthorized' });
  }
  next();
}

router.use(authenticate);
router.use((_req, res, next) => { res.set('Cache-Control', 'no-store'); next(); });

router.get('/trailer-settings', async (_req, res) => {
  try {
    const result = await db.query(
      `SELECT clip_id AS "clipId", library_id AS "libraryId",
              child_approved AS "childApproved", disabled,
              state, duration_sec AS "durationSec"
       FROM trailer_inventory`
    );
    const flags = await db.query(
      `SELECT item.id, EXISTS (
                SELECT 1 FROM library family
                WHERE (family.id=COALESCE(item.parent_id,item.id)
                       OR family.parent_id=COALESCE(item.parent_id,item.id))
                  AND family.kid_friendly_trailers_only
              ) AS "kidFriendlyTrailersOnly"
       FROM library item
       WHERE item.type = 'movie'`
    );
    const mainFeatures = await db.query(
      `SELECT date::text AS date, library_id AS "libraryId", start_time AS "startTime"
       FROM main_features`
    );
    return res.json({
      generatedAt: new Date().toISOString(),
      clips: result.rows,
      titles: flags.rows,
      mainFeatures: mainFeatures.rows,
    });
  } catch (error) {
    console.error('[player-sync] Settings read failed:', error);
    return res.status(500).json({ error: 'Failed to load trailer settings' });
  }
});

router.get('/control-room', async (req, res) => {
  const now = new Date();
  const date = req.query.date === undefined ? localDate(now) : req.query.date;
  if (!isValidDate(date)) {
    return res.status(400).json({ error: 'Date must be a real YYYY-MM-DD calendar date.' });
  }

  const previousDate = addCalendarDays(date, -1);
  try {
    const [rows, closures] = await Promise.all([
      getRange(previousDate, date),
      getClosures(previousDate, date),
    ]);
    const entriesFor = (entryDate) => rows
      .filter(row => String(row.date).slice(0, 10) === entryDate)
      .map(row => ({
        scheduleId: String(row.id),
        libraryId: row.library_id,
        startDate: entryDate,
        startTime: String(row.start_time).slice(0, 8),
        title: row.title,
        type: row.type,
        runtimeMin: Number.isFinite(Number(row.runtime_min)) && Number(row.runtime_min) > 0
          ? Number(row.runtime_min)
          : null,
      }));
    const closureFor = (entryDate) => closures[entryDate] || null;

    return res.json({
      generatedAt: new Date().toISOString(),
      timezone: TIMEZONE,
      date,
      closure: closureFor(date),
      entries: entriesFor(date),
      previousDay: {
        date: previousDate,
        closure: closureFor(previousDate),
        entries: entriesFor(previousDate),
      },
    });
  } catch (error) {
    console.error('[player-sync] Control room read failed:', error);
    return res.status(500).json({ error: 'Failed to load control room schedule' });
  }
});

router.post('/trailer-inventory', async (req, res) => {
  const { scanId, complete, clips } = req.body || {};
  if (typeof scanId !== 'string' || !scanId || scanId.length > 128 || typeof complete !== 'boolean'
      || !Array.isArray(clips) || clips.length > 2000) {
    return res.status(400).json({ error: 'Expected scanId, complete flag, and clips array' });
  }
  const seen = new Set();
  for (const clip of clips) {
    if (!clip || typeof clip.clipId !== 'string' || !/^[a-f0-9]{64}$/.test(clip.clipId)
        || typeof clip.filename !== 'string' || !clip.filename || clip.filename.length > 255
        || /[\\/\u0000-\u001f]/.test(clip.filename)
        || (clip.libraryId !== null && clip.libraryId !== undefined
          && !/^tt\d{7,8}$/i.test(clip.libraryId))
        || (clip.durationSec !== null && clip.durationSec !== undefined
          && (!Number.isFinite(clip.durationSec) || clip.durationSec <= 0))
        || !['available', 'unreadable'].includes(clip.state)
        || seen.has(clip.clipId)) {
      return res.status(400).json({ error: 'Invalid or duplicate inventory item' });
    }
    seen.add(clip.clipId);
  }
  let client;
  try {
    client = await db.connect();
    await client.query('BEGIN');
    for (const clip of clips) {
      await client.query(
        `INSERT INTO trailer_inventory
           (clip_id, library_id, filename, duration_sec, state, last_seen_at, updated_at)
         VALUES ($1,$2,$3,$4,$5,NOW(),NOW())
         ON CONFLICT (clip_id) DO UPDATE SET
           library_id=EXCLUDED.library_id, filename=EXCLUDED.filename,
           duration_sec=EXCLUDED.duration_sec, state=EXCLUDED.state,
           last_seen_at=NOW(), updated_at=NOW()`,
        [clip.clipId, clip.libraryId || null, clip.filename, clip.durationSec || null, clip.state]
      );
    }
    if (complete) {
      await client.query(
        `UPDATE trailer_inventory SET state='missing', updated_at=NOW()
         WHERE clip_id <> ALL($1::text[]) AND state <> 'missing'`,
        [clips.map(clip => clip.clipId)]
      );
    }
    await client.query(
      `INSERT INTO trailer_inventory_sync(id, scan_id, completed_at, complete)
       VALUES (true,$1,NOW(),$2)
       ON CONFLICT(id) DO UPDATE SET scan_id=EXCLUDED.scan_id,
         completed_at=NOW(), complete=EXCLUDED.complete`,
      [scanId, complete]
    );
    await client.query('COMMIT');
    return res.json({ ok: true, scanId, accepted: clips.length, authoritative: complete });
  } catch (error) {
    if (client) {
      try { await client.query('ROLLBACK'); } catch (rollbackError) {
        console.error('[player-sync] Inventory rollback failed:', rollbackError);
      }
    }
    console.error('[player-sync] Inventory write failed:', error);
    return res.status(500).json({ error: 'Inventory sync failed' });
  } finally {
    if (client) client.release();
  }
});

module.exports = router;
