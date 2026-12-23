'use strict';
(function (root, factory) {
  const getScheduledMovieStatus = factory();
  if (typeof module === 'object' && module.exports) module.exports = getScheduledMovieStatus;
  else root.getScheduledMovieStatus = getScheduledMovieStatus;
}(globalThis, function () {
  return function getScheduledMovieStatus(snapshot, nowMs, today) {
    if (snapshot.date !== today || snapshot.closure) return { label: null, entries: [] };
    const now = Number(nowMs);
    const current = [...snapshot.previousDayEntries, ...snapshot.entries]
      .filter(entry => entry.type === 'movie' && !entry.closureStatus && entry.endAt
        && new Date(entry.startAt).getTime() <= now && now < new Date(entry.endAt).getTime())
      .sort((a, b) => a.startAt.localeCompare(b.startAt));
    if (current.length) return { label: 'Scheduled now', entries: current };
    const upcoming = snapshot.entries
      .filter(entry => entry.type === 'movie' && !entry.closureStatus && new Date(entry.startAt).getTime() > now)
      .sort((a, b) => a.startAt.localeCompare(b.startAt));
    if (upcoming.length) {
      return {
        label: 'Next scheduled',
        entries: upcoming.filter(entry => entry.startAt === upcoming[0].startAt),
      };
    }
    return { label: 'No current or upcoming movie scheduled today', entries: [] };
  };
}));
