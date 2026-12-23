'use strict';
const express = require('express');
const db = require('../db/db');
const router = express.Router();

function validDate(value) {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(value || '')) return false;
  const [year, month, day] = value.split('-').map(Number);
  const parsed = new Date(Date.UTC(year, month - 1, day));
  return parsed.getUTCFullYear() === year && parsed.getUTCMonth() === month - 1
    && parsed.getUTCDate() === day;
}

router.get('/titles', async (_req, res) => {
  try {
    const result = await db.query(
      `SELECT item.id, item.title, EXISTS (
                SELECT 1 FROM library family
                WHERE (family.id=COALESCE(item.parent_id,item.id)
                       OR family.parent_id=COALESCE(item.parent_id,item.id))
                  AND family.kid_friendly_trailers_only
              ) AS "kidFriendlyTrailersOnly"
       FROM library item
       WHERE item.type='movie' ORDER BY item.title`
    );
    return res.set('Cache-Control', 'no-store').json(result.rows);
  } catch (error) {
    console.error('[trailer-admin] Title list failed:', error);
    return res.status(500).json({ error: 'Failed to load movie settings' });
  }
});

router.get('/', async (_req, res) => {
  try {
    const result = await db.query(
      `SELECT t.clip_id AS "clipId", t.library_id AS "libraryId",
              l.title, t.filename, t.duration_sec AS "durationSec", t.state,
              t.child_approved AS "childApproved", t.disabled,
              t.last_seen_at AS "lastSeenAt", t.updated_at AS "updatedAt"
       FROM trailer_inventory t LEFT JOIN library l ON l.id=t.library_id
       ORDER BY l.title, t.filename`
    );
    const last = await db.query(
      'SELECT completed_at AS "lastInventoryAt", complete FROM trailer_inventory_sync WHERE id=true'
    );
    const lastInventoryAt = last.rows[0]?.lastInventoryAt || null;
    return res.set('Cache-Control', 'no-store').json({
      clips: result.rows, lastInventoryAt,
      scanComplete: last.rows[0]?.complete || false,
      offline: !lastInventoryAt || Date.now() - new Date(lastInventoryAt).getTime() > 10 * 60 * 1000,
    });
  } catch (error) {
    console.error('[trailer-admin] Inventory read failed:', error);
    return res.status(500).json({ error: 'Failed to load trailer inventory' });
  }
});

router.put('/:clipId', async (req, res) => {
  const { childApproved, disabled } = req.body || {};
  if (typeof childApproved !== 'boolean' || typeof disabled !== 'boolean'
      || !/^[a-f0-9]{64}$/.test(req.params.clipId)) {
    return res.status(400).json({ error: 'childApproved and disabled must be booleans' });
  }
  try {
    const result = await db.query(
      `UPDATE trailer_inventory SET child_approved=$2, disabled=$3, updated_at=NOW()
       WHERE clip_id=$1 RETURNING clip_id AS "clipId",
         child_approved AS "childApproved", disabled, state`,
      [req.params.clipId, childApproved, disabled]
    );
    if (!result.rows.length) return res.status(404).json({ error: 'Trailer not found' });
    return res.json(result.rows[0]);
  } catch (error) {
    console.error('[trailer-admin] Trailer update failed:', error);
    return res.status(500).json({ error: 'Failed to update trailer' });
  }
});

router.put('/title/:libraryId', async (req, res) => {
  const { kidFriendlyTrailersOnly } = req.body || {};
  if (typeof kidFriendlyTrailersOnly !== 'boolean' || !/^tt\d{7,8}(?::v\d+)?$/i.test(req.params.libraryId)) {
    return res.status(400).json({ error: 'Invalid title or kidFriendlyTrailersOnly flag' });
  }
  try {
    const root = await db.query(
      `SELECT COALESCE(parent_id,id) AS root_id FROM library
       WHERE id=$1 AND type='movie'`,
      [req.params.libraryId]
    );
    if (!root.rows.length) return res.status(404).json({ error: 'Movie not found' });
    const result = await db.query(
      `UPDATE library SET kid_friendly_trailers_only=$2, last_updated=NOW()
       WHERE id=$1 OR parent_id=$1 RETURNING id,
         kid_friendly_trailers_only AS "kidFriendlyTrailersOnly"`,
      [root.rows[0].root_id, kidFriendlyTrailersOnly]
    );
    const updated = result.rows.find(row => row.id === req.params.libraryId) || result.rows[0];
    return res.json(updated);
  } catch (error) {
    console.error('[trailer-admin] Title update failed:', error);
    return res.status(500).json({ error: 'Failed to update title settings' });
  }
});

router.get('/main-feature/:date', async (req, res) => {
  if (!validDate(req.params.date)) return res.status(400).json({ error: 'Invalid date' });
  try {
    const result = await db.query(
      `SELECT date::text AS date, library_id AS "libraryId", start_time AS "startTime"
       FROM main_features WHERE date=$1`,
      [req.params.date]
    );
    return res.set('Cache-Control', 'no-store').json(result.rows[0] || null);
  } catch (error) {
    console.error('[trailer-admin] Main feature read failed:', error);
    return res.status(500).json({ error: 'Failed to load main feature' });
  }
});

router.put('/main-feature/:date', async (req, res) => {
  const { libraryId, startTime } = req.body || {};
  const date = req.params.date;
  if (!validDate(date)) return res.status(400).json({ error: 'Invalid date' });
  try {
    if (libraryId === null && startTime === null) {
      await db.query('DELETE FROM main_features WHERE date=$1', [date]);
      return res.json({ ok: true, mainFeature: null });
    }
    if (typeof libraryId !== 'string' || typeof startTime !== 'string'
        || !/^(?:[01]\d|2[0-3]):[0-5]\d(?::[0-5]\d(?:\.\d+)?)?$/.test(startTime)) {
      return res.status(400).json({ error: 'libraryId and startTime are required' });
    }
    const show = await db.query(
      `SELECT s.library_id FROM schedule s JOIN library l ON l.id=s.library_id
       WHERE s.date=$1 AND s.start_time=$2 AND s.library_id=$3 AND l.type='movie'`,
      [date, startTime, libraryId]
    );
    if (!show.rows.length) return res.status(400).json({ error: 'Main feature must be a scheduled movie' });
    await db.query(
      `INSERT INTO main_features(date, library_id, start_time) VALUES ($1,$2,$3)
       ON CONFLICT(date) DO UPDATE SET library_id=EXCLUDED.library_id, start_time=EXCLUDED.start_time`,
      [date, libraryId, startTime]
    );
    return res.json({ ok: true, mainFeature: { date, libraryId, startTime } });
  } catch (error) {
    console.error('[trailer-admin] Main feature update failed:', error);
    return res.status(500).json({ error: 'Failed to update main feature' });
  }
});

module.exports = router;
