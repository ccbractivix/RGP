'use strict';
const express = require('express');
const fs      = require('fs');
const path    = require('path');
const db      = require('../db/db');
const slideSettings = require('../db/slide-settings');
const router  = express.Router();

const IMAGES_DIR = path.join(__dirname, '..', '..', 'static', 'images');

const VENUES = ['Water Slide','Main Pool Deck','Main Lobby','Caribe Room','Sports Courts','Tiki Bar','Arcade','Movie Theater','Apollo Room'];

function normalizeActivityDetails(details) {
  if (details == null) return null;
  if (typeof details !== 'object' || Array.isArray(details)) return false;

  const name = typeof details.name === 'string' ? details.name.trim() : '';
  const venue = typeof details.venue === 'string' ? details.venue.trim() : '';
  if (typeof details.duration_min !== 'number' && typeof details.duration_min !== 'string') return false;
  const duration = Number(details.duration_min);
  if (details.price != null && details.price !== '' &&
      typeof details.price !== 'number' && typeof details.price !== 'string') return false;
  const price = details.price === '' || details.price == null ? null : Number(details.price);
  if (!name || !venue || !Number.isInteger(duration) || duration <= 0 ||
      duration > 2147483647 ||
      (price !== null && (!Number.isFinite(price) || price < 0 || price > 999999.99))) return false;

  const optionalText = value => {
    if (value == null) return null;
    if (typeof value !== 'string') return false;
    return value.trim() || null;
  };
  const infoLine1 = optionalText(details.info_line1);
  const infoLine2 = optionalText(details.info_line2);
  const image = optionalText(details.image);
  if (infoLine1 === false || infoLine2 === false || image === false ||
      (details.is_featured != null && typeof details.is_featured !== 'boolean')) return false;
  return {
    name,
    venue,
    duration_min: duration,
    price,
    info_line1: infoLine1,
    info_line2: infoLine2,
    image,
    is_featured: details.is_featured === true,
  };
}

// Operator codes for the activities-web/admin.html cancel/relocate UI
function getOperatorCodes() {
  return (process.env.ACTIVITY_CODES || '').split(',').map(c => c.trim()).filter(Boolean);
}

function requireAuth(req, res, next) {
  // Accept full session auth (admin UI) OR X-Auth-Code (operator UI)
  if (req.session && req.session.authed) return next();
  const code  = (req.headers['x-auth-code'] || '').trim();
  const codes = getOperatorCodes();
  if (code && codes.length && codes.includes(code)) return next();
  return res.status(401).json({ error: 'Unauthorized' });
}

// ── POST /admin/verify — check operator code (no session required) ────────────
router.post('/verify', (req, res) => {
  const code  = (req.body.code || '').trim();
  const codes = getOperatorCodes();
  return res.json({ valid: codes.length > 0 && codes.includes(code) });
});

// ── Login ────────────────────────────────────────────────────────────────────
router.post('/login', (req, res) => {
  const passphrase = (req.body.passphrase || '').trim();
  const isJson     = (req.headers['content-type'] || '').includes('application/json');
  if (passphrase && passphrase === (process.env.ADMIN_PASSPHRASE || '').trim()) {
    req.session.authed = true;
    if (isJson) return res.json({ ok: true });
    return res.redirect('/admin-ui/dashboard.html');
  }
  if (isJson) return res.status(401).json({ error: 'Invalid passphrase' });
  return res.redirect('/admin-ui/login.html?error=1');
});

// ── Logout ───────────────────────────────────────────────────────────────────
router.post('/logout', (req, res) => {
  req.session.destroy(() => res.json({ ok: true }));
});

// All routes below require auth
router.use(requireAuth);

router.patch('/slide-settings', async (req, res) => {
  if (!req.body || typeof req.body.poolPartyVisible !== 'boolean') {
    return res.status(400).json({ error: 'poolPartyVisible must be a boolean' });
  }
  try {
    await slideSettings.setPoolPartyVisible(req.body.poolPartyVisible);
    return res.json({ poolPartyVisible: req.body.poolPartyVisible });
  } catch (e) {
    console.error('[slide-settings] Failed to save:', e);
    return res.status(500).json({ error: 'Failed to save slide settings' });
  }
});

// ── Images: list available images ───────────────────────────────────────────
// GET /admin/images
router.get('/images', (req, res) => {
  try {
    const IMAGE_EXTS = /\.(jpg|jpeg|png|gif|webp|svg)$/i;
    let files = [];
    try {
      files = fs.readdirSync(IMAGES_DIR)
        .filter(f => {
          if (!IMAGE_EXTS.test(f)) return false;
          try {
            const stat = fs.lstatSync(path.join(IMAGES_DIR, f));
            return stat.isFile();
          } catch (_) { return false; }
        })
        .sort((a, b) => a.toLowerCase().localeCompare(b.toLowerCase()));
    } catch (_) { /* directory missing – return empty list */ }
    return res.json(files);
  } catch (e) { return res.status(500).json({ error: 'Failed to list images' }); }
});

// ── Schedule: week view ──────────────────────────────────────────────────────
// GET /admin/schedule/:weekStart
router.get('/schedule/:weekStart', async (req, res) => {
  const { weekStart } = req.params;
  if (!/^\d{4}-\d{2}-\d{2}$/.test(weekStart)) return res.status(400).json({ error: 'Invalid weekStart' });
  try {
    const start = new Date(weekStart + 'T12:00:00Z');
    const end   = new Date(start); end.setUTCDate(end.getUTCDate() + 6);
    const endStr = end.toISOString().split('T')[0];
    const r = await db.query(
      `SELECT s.id, s.date, s.start_time, s.is_all_day, s.status, s.relocated_venue,
              s.activity_details,
              l.id AS library_id,
              CASE WHEN s.activity_details ? 'name' THEN s.activity_details->>'name' ELSE l.name END AS name,
              CASE WHEN s.activity_details ? 'duration_min' THEN (s.activity_details->>'duration_min')::int ELSE l.duration_min END AS duration_min,
              CASE WHEN s.activity_details ? 'venue' THEN s.activity_details->>'venue' ELSE l.venue END AS venue,
              CASE WHEN s.activity_details ? 'price' THEN (s.activity_details->>'price')::numeric ELSE l.price END AS price,
              CASE WHEN s.activity_details ? 'info_line1' THEN s.activity_details->>'info_line1' ELSE l.info_line1 END AS info_line1,
              CASE WHEN s.activity_details ? 'info_line2' THEN s.activity_details->>'info_line2' ELSE l.info_line2 END AS info_line2,
              CASE WHEN s.activity_details ? 'image' THEN s.activity_details->>'image' ELSE l.image END AS image,
              CASE WHEN s.activity_details ? 'is_featured' THEN (s.activity_details->>'is_featured')::boolean ELSE l.is_featured END AS is_featured
       FROM activities_schedule s
       JOIN activities_library l ON l.id = s.library_id
       WHERE s.date >= $1 AND s.date <= $2
       ORDER BY s.date, s.is_all_day DESC, s.start_time NULLS FIRST, l.name`,
      [weekStart, endStr]
    );
    const days = {};
    for (let i = 0; i < 7; i++) {
      const d   = new Date(start); d.setUTCDate(d.getUTCDate() + i);
      const key = d.toISOString().split('T')[0];
      days[key] = { date: key, activities: [] };
    }
    for (const row of r.rows) {
      const key = String(row.date).split('T')[0];
      if (days[key]) {
        days[key].activities.push({
          id:             row.id,
          library_id:     row.library_id,
          name:           row.name,
          start_time:     row.is_all_day ? null : (row.start_time ? String(row.start_time).slice(0, 5) : null),
          is_all_day:     !!row.is_all_day,
          duration_min:   row.duration_min,
          venue:          row.venue,
          price:          row.price,
          info_line1:     row.info_line1,
          info_line2:     row.info_line2,
          image:          row.image,
          is_featured:    !!row.is_featured,
          activity_details: row.activity_details,
          status:         row.status,
          relocated_venue: row.relocated_venue || null,
        });
      }
    }
    return res.json(Object.values(days));
  } catch (e) { return res.status(500).json({ error: 'Failed to load schedule' }); }
});

// ── Schedule: save a day ─────────────────────────────────────────────────────
// POST /admin/schedule/day
router.post('/schedule/day', async (req, res) => {
  const { date, activities } = req.body;
  if (!date || !/^\d{4}-\d{2}-\d{2}$/.test(date)) return res.status(400).json({ error: 'Invalid date' });
  if (!Array.isArray(activities)) return res.status(400).json({ error: 'Activities must be an array' });
  const normalized = [];
  for (const activity of activities) {
    if (!activity.library_id) return res.status(400).json({ error: 'Activity is required' });
    const isAllDay = !!activity.is_all_day;
    if (!isAllDay && !/^([01]\d|2[0-3]):[0-5]\d$/.test(activity.start_time || '')) {
      return res.status(400).json({ error: 'A valid time (HH:MM) is required' });
    }
    const details = normalizeActivityDetails(activity.activity_details);
    if (details === false) return res.status(400).json({ error: 'Invalid activity details' });
    normalized.push({ ...activity, isAllDay, details });
  }

  const client = await db.connect();
  try {
    await client.query('BEGIN');
    const retainedIds = normalized.filter(a => a.id).map(a => a.id);
    await client.query(
      'DELETE FROM activities_schedule WHERE date = $1 AND NOT (id = ANY($2::uuid[]))',
      [date, retainedIds]
    );
    for (const a of normalized) {
      const time = a.isAllDay ? null : a.start_time;
      const details = a.details === null ? null : JSON.stringify(a.details);
      if (a.id) {
        const updated = await client.query(
          `UPDATE activities_schedule
             SET start_time = $1, is_all_day = $2, library_id = $3, activity_details = $4::jsonb,
                 status = CASE
                   WHEN status = 'relocated' AND $5::text IS NOT NULL AND relocated_venue IS DISTINCT FROM $5 THEN 'scheduled'
                   ELSE status
                 END,
                 relocated_venue = CASE
                   WHEN status = 'relocated' AND $5::text IS NOT NULL AND relocated_venue IS DISTINCT FROM $5 THEN NULL
                   ELSE relocated_venue
                 END
           WHERE id = $6 AND date = $7`,
          [time, a.isAllDay, a.library_id, details, a.details && a.details.venue, a.id, date]
        );
        if (updated.rowCount === 0) {
          await client.query('ROLLBACK');
          return res.status(404).json({ error: 'Schedule entry not found' });
        }
      } else {
        await client.query(
          `INSERT INTO activities_schedule (date, start_time, library_id, is_all_day, activity_details)
           VALUES ($1, $2, $3, $4, $5::jsonb)`,
          [date, time, a.library_id, a.isAllDay, details]
        );
      }
    }
    await client.query('COMMIT');
    return res.json({ ok: true });
  } catch (e) {
    await client.query('ROLLBACK');
    if (e && e.code === '23505') {
      return res.status(409).json({ error: 'Another activity is already scheduled at that time' });
    }
    console.error('[schedule] Failed to save day:', e);
    return res.status(500).json({ error: 'Failed to save' });
  } finally { client.release(); }
});

// ── Schedule: copy last week ─────────────────────────────────────────────────
// POST /admin/schedule/copy-week
router.post('/schedule/copy-week', async (req, res) => {
  const { fromWeekStart, toWeekStart } = req.body;
  if (!/^\d{4}-\d{2}-\d{2}$/.test(fromWeekStart) || !/^\d{4}-\d{2}-\d{2}$/.test(toWeekStart)) {
    return res.status(400).json({ error: 'Invalid week dates' });
  }
  const fromStart = new Date(fromWeekStart + 'T12:00:00Z');
  const fromEnd   = new Date(fromStart); fromEnd.setUTCDate(fromEnd.getUTCDate() + 6);
  const fromEndStr = fromEnd.toISOString().split('T')[0];
  const client = await db.connect();
  try {
    await client.query('BEGIN');
    const src = await client.query(
      `SELECT date, start_time, library_id, is_all_day, activity_details FROM activities_schedule WHERE date >= $1 AND date <= $2`,
      [fromWeekStart, fromEndStr]
    );

    // Compute destination rows first, then batch-check for existing entries
    const destRows = src.rows.map(row => {
      const srcDate   = String(row.date).split('T')[0];
      const dayOffset = Math.round((new Date(srcDate + 'T12:00:00Z') - fromStart) / 86400000);
      const destDate  = new Date(toWeekStart + 'T12:00:00Z');
      destDate.setUTCDate(destDate.getUTCDate() + dayOffset);
      return {
        date:       destDate.toISOString().split('T')[0],
        start_time: row.start_time,
        library_id: row.library_id,
        is_all_day: !!row.is_all_day,
        activity_details: row.activity_details,
      };
    });

    if (!destRows.length) {
      await client.query('COMMIT');
      return res.json({ ok: true, copied: 0 });
    }

    // Fetch all already-existing entries in the destination week in one query
    const destDates = [...new Set(destRows.map(r => r.date))];
    const existing = await client.query(
      `SELECT date::text, library_id, start_time::text, is_all_day
       FROM activities_schedule
       WHERE date = ANY($1::date[])`,
      [destDates]
    );
    const existSet = new Set(existing.rows.map(r => {
      const key = r.is_all_day
        ? `${r.date}|${r.library_id}|allday`
        : `${r.date}|${r.library_id}|${(r.start_time||'').slice(0,5)}`;
      return key;
    }));

    let copied = 0;
    for (const row of destRows) {
      const key = row.is_all_day
        ? `${row.date}|${row.library_id}|allday`
        : `${row.date}|${row.library_id}|${(row.start_time||'').slice(0,5)}`;
      if (existSet.has(key)) continue;
      try {
        await client.query(
          `INSERT INTO activities_schedule (date, start_time, library_id, is_all_day, activity_details)
           VALUES ($1, $2, $3, $4, $5)`,
          [row.date, row.is_all_day ? null : row.start_time, row.library_id, row.is_all_day, row.activity_details]
        );
        copied++;
        existSet.add(key); // prevent re-insert if same row appears twice in source
      } catch (_) { /* skip on unexpected error */ }
    }
    await client.query('COMMIT');
    return res.json({ ok: true, copied });
  } catch (e) {
    await client.query('ROLLBACK');
    return res.status(500).json({ error: 'Failed to copy week' });
  } finally { client.release(); }
});

// ── Schedule: delete entry ───────────────────────────────────────────────────
// DELETE /admin/schedule/entry/:id
router.delete('/schedule/entry/:id', async (req, res) => {
  try {
    await db.query('DELETE FROM activities_schedule WHERE id = $1', [req.params.id]);
    return res.json({ ok: true });
  } catch (e) { return res.status(500).json({ error: 'Failed to delete' }); }
});

// ── Schedule: cancel entry ───────────────────────────────────────────────────
// PATCH /admin/schedule/entry/:id/cancel
router.patch('/schedule/entry/:id/cancel', async (req, res) => {
  try {
    const r = await db.query(
      `UPDATE activities_schedule SET status = 'canceled', relocated_venue = NULL
       WHERE id = $1 RETURNING id`,
      [req.params.id]
    );
    if (r.rowCount === 0) return res.status(404).json({ error: 'Entry not found' });
    return res.json({ ok: true });
  } catch (e) { return res.status(500).json({ error: 'Failed to cancel' }); }
});

// ── Schedule: relocate entry ─────────────────────────────────────────────────
// PATCH /admin/schedule/entry/:id/relocate
router.patch('/schedule/entry/:id/relocate', async (req, res) => {
  const { venue } = req.body;
  if (!venue || !venue.trim()) return res.status(400).json({ error: 'Venue is required' });
  try {
    const r = await db.query(
      `UPDATE activities_schedule SET status = 'relocated', relocated_venue = $1
       WHERE id = $2 RETURNING id`,
      [venue.trim(), req.params.id]
    );
    if (r.rowCount === 0) return res.status(404).json({ error: 'Entry not found' });
    return res.json({ ok: true });
  } catch (e) { return res.status(500).json({ error: 'Failed to relocate' }); }
});

// ── Schedule: reschedule entry (change start time) ───────────────────────────
// PATCH /admin/schedule/entry/:id/reschedule  { time: "HH:MM" }
router.patch('/schedule/entry/:id/reschedule', async (req, res) => {
  const time = (req.body.time || '').trim();
  if (!/^([01]\d|2[0-3]):[0-5]\d$/.test(time)) {
    return res.status(400).json({ error: 'A valid time (HH:MM) is required' });
  }
  try {
    // Look up the entry first so we can preserve the true original start time
    const cur = await db.query(
      `SELECT start_time, original_start_time, is_all_day FROM activities_schedule WHERE id = $1`,
      [req.params.id]
    );
    if (cur.rowCount === 0) return res.status(404).json({ error: 'Entry not found' });
    if (cur.rows[0].is_all_day) return res.status(400).json({ error: 'Cannot reschedule an all-day activity' });

    // Keep the earliest known start time as the original (don't overwrite on repeat reschedules)
    const original = cur.rows[0].original_start_time || cur.rows[0].start_time;

    const r = await db.query(
      `UPDATE activities_schedule
         SET status = 'rescheduled', original_start_time = $1, start_time = $2, relocated_venue = NULL
       WHERE id = $3 RETURNING id`,
      [original, time, req.params.id]
    );
    if (r.rowCount === 0) return res.status(404).json({ error: 'Entry not found' });
    return res.json({ ok: true });
  } catch (e) {
    if (e && e.code === '23505') {
      return res.status(409).json({ error: 'Another activity is already scheduled at that time' });
    }
    return res.status(500).json({ error: 'Failed to reschedule' });
  }
});

// ── Schedule: restore entry ──────────────────────────────────────────────────
// PATCH /admin/schedule/entry/:id/restore
router.patch('/schedule/entry/:id/restore', async (req, res) => {
  try {
    const r = await db.query(
      `UPDATE activities_schedule
         SET status = 'scheduled',
             relocated_venue = NULL,
             start_time = COALESCE(original_start_time, start_time),
             original_start_time = NULL
       WHERE id = $1 RETURNING id`,
      [req.params.id]
    );
    if (r.rowCount === 0) return res.status(404).json({ error: 'Entry not found' });
    return res.json({ ok: true });
  } catch (e) { return res.status(500).json({ error: 'Failed to restore' }); }
});

module.exports = router;
