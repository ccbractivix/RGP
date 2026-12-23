'use strict';

const db = require('../db/db');

const TIMEZONE = 'America/New_York';
const dateFormatter = new Intl.DateTimeFormat('en-US', {
  timeZone: TIMEZONE,
  year: 'numeric',
  month: '2-digit',
  day: '2-digit',
});

function dateParts(date) {
  return Object.fromEntries(dateFormatter.formatToParts(date)
    .filter(part => part.type !== 'literal')
    .map(part => [part.type, part.value]));
}

function localDate(date) {
  const parts = dateParts(date);
  return `${parts.year}-${parts.month}-${parts.day}`;
}

function addCalendarDays(date, amount) {
  const value = new Date(`${date}T12:00:00Z`);
  value.setUTCDate(value.getUTCDate() + amount);
  return value.toISOString().slice(0, 10);
}

function isValidDate(value) {
  if (typeof value !== 'string' || !/^\d{4}-\d{2}-\d{2}$/.test(value)) return false;
  if (value.startsWith('0000-')) return false;
  const date = new Date(`${value}T00:00:00Z`);
  return Number.isFinite(date.getTime()) && date.toISOString().slice(0, 10) === value;
}

function zonedParts(epochMs) {
  const parts = new Intl.DateTimeFormat('en-CA', {
    timeZone: TIMEZONE,
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
    hourCycle: 'h23',
  }).formatToParts(new Date(epochMs));
  return Object.fromEntries(parts.filter(part => part.type !== 'literal')
    .map(part => [part.type, part.value]));
}

function dateTimeString(parts) {
  return {
    date: `${parts.year}-${parts.month}-${parts.day}`,
    time: `${parts.hour}:${parts.minute}:${parts.second}`,
  };
}

function localTimeToInstant(date, time) {
  const match = /^([01]\d|2[0-3]):([0-5]\d)(?::([0-5]\d))?$/.exec(time);
  if (!match || !isValidDate(date)) throw new RangeError('Invalid scheduled local date or time.');
  const [, hour, minute, seconds = '00'] = match;
  const target = {
    year: date.slice(0, 4), month: date.slice(5, 7), day: date.slice(8, 10),
    hour, minute, second: seconds,
  };
  const wallClockMs = Date.UTC(
    Number(target.year), Number(target.month) - 1, Number(target.day),
    Number(hour), Number(minute), Number(seconds),
  );
  const offsets = new Set();
  for (let hours = -36; hours <= 36; hours += 6) {
    const sample = wallClockMs + hours * 60 * 60 * 1000;
    const local = zonedParts(sample);
    const representedAsUtc = Date.UTC(
      Number(local.year), Number(local.month) - 1, Number(local.day),
      Number(local.hour), Number(local.minute), Number(local.second),
    );
    offsets.add(representedAsUtc - sample);
  }
  const candidates = [...offsets]
    .map(offset => wallClockMs - offset)
    .filter(epoch => {
      const local = zonedParts(epoch);
      return Object.keys(target).every(key => local[key] === target[key]);
    })
    .sort((a, b) => a - b);
  if (!candidates.length) {
    throw new RangeError(`Scheduled local time ${date} ${time} does not exist in ${TIMEZONE}.`);
  }
  // During a repeated fall-back hour, choose the earlier of the two instants.
  return new Date(candidates[0]).toISOString();
}

function normalizeRuntime(value) {
  const runtime = Number(value);
  return Number.isFinite(runtime) && runtime > 0 ? runtime : null;
}

function shapeEntry(row, closures) {
  const startDate = String(row.date).slice(0, 10);
  const startTime = String(row.start_time).slice(0, 8);
  const startAt = localTimeToInstant(startDate, startTime);
  const runtimeMin = normalizeRuntime(row.runtime_min);
  const endAt = runtimeMin === null
    ? null
    : new Date(new Date(startAt).getTime() + runtimeMin * 60_000).toISOString();
  const end = endAt ? dateTimeString(zonedParts(new Date(endAt).getTime())) : null;
  const closure = closures[startDate] || null;
  return {
    id: row.id,
    startDate,
    startTime,
    startAt,
    title: row.title,
    type: row.type,
    runtimeMin,
    estimatedEndDate: end ? end.date : null,
    estimatedEndTime: end ? end.time : null,
    endAt,
    closureStatus: Boolean(closure),
    closure,
  };
}

function validateDateRange(date, now = new Date()) {
  if (!isValidDate(date)) return { error: 'Date must be a real YYYY-MM-DD calendar date.' };
  const today = localDate(now);
  const minDate = addCalendarDays(today, -7);
  const maxDate = addCalendarDays(today, 7);
  if (date < minDate || date > maxDate) {
    return { error: 'Date is outside the allowed seven-day window.', today, minDate, maxDate };
  }
  return { today, minDate, maxDate };
}

async function getDashboardDay(date, now = new Date()) {
  const range = validateDateRange(date, now);
  if (range.error) {
    const error = new RangeError(range.error);
    error.range = range;
    throw error;
  }
  const previousDate = addCalendarDays(date, -1);
  const [schedule, closureResult] = await Promise.all([
    db.query(
      `SELECT s.id, s.date, s.start_time, l.title, l.type, l.runtime_min
       FROM schedule s JOIN library l ON l.id = s.library_id
       WHERE s.date >= $1 AND s.date <= $2
       ORDER BY s.date, s.start_time, s.id`,
      [previousDate, date]
    ),
    db.query(
      `SELECT date, type, expected_reopen
       FROM theater_closures
       WHERE date >= $1 AND date <= $2
       ORDER BY date`,
      [previousDate, date]
    ),
  ]);
  const closures = {};
  for (const row of closureResult.rows) {
    closures[String(row.date).slice(0, 10)] = {
      type: row.type,
      expectedReopen: row.expected_reopen || null,
    };
  }
  const allEntries = schedule.rows.map(row => shapeEntry(row, closures));
  return {
    date,
    timezone: TIMEZONE,
    generatedAt: new Date().toISOString(),
    today: range.today,
    minDate: range.minDate,
    maxDate: range.maxDate,
    closure: closures[date] || null,
    closures,
    entries: allEntries.filter(entry => entry.startDate === date),
    previousDayEntries: allEntries.filter(entry => entry.startDate === previousDate),
  };
}

module.exports = {
  TIMEZONE,
  addCalendarDays,
  isValidDate,
  localDate,
  localTimeToInstant,
  validateDateRange,
  getDashboardDay,
};
