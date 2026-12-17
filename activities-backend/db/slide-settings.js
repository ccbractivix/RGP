'use strict';
const db = require('./db');

async function getPoolPartyVisible() {
  const result = await db.query(
    `SELECT COALESCE((SELECT pool_party_visible FROM activities_slide_settings WHERE id = true), true) AS visible`
  );
  return result.rows[0].visible;
}

async function setPoolPartyVisible(visible) {
  await db.query(
    `INSERT INTO activities_slide_settings (id, pool_party_visible) VALUES (true, $1)
     ON CONFLICT (id) DO UPDATE SET pool_party_visible = EXCLUDED.pool_party_visible`,
    [visible]
  );
}

module.exports = { getPoolPartyVisible, setPoolPartyVisible };
