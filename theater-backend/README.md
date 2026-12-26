# Theater backend

## Print schedule

In the schedule dashboard, **Update Print Schedule** publishes a black-and-white,
US Letter (8.5 x 11 inch, portrait) staff reference PDF. Choose an inclusive date
range using the print schedule fields; they default to today and the next six days
in `America/New_York`, independently of the week selected in the editor. Save any
schedule edits before updating the PDF.

**View Current Print Schedule** opens the last published PDF at
`/api/schedule/print`. Print at actual size (100%) on letter paper. The PDF includes
every day in the selected range, closures and reopening information, start and estimated end times,
titles, age ratings, and an updated timestamp. Live events are marked `LIVE`.
Notes, extra title/tagline lines, edition labels, genres, release years, IMDb
scores/links, ticket links, posters, QR codes, and promotional content are omitted
from print only; the online schedule is unchanged.

Publishing requires the existing admin login and CSRF token
(`POST /admin/print-schedule` with JSON `startDate` and `endDate` in `YYYY-MM-DD`
format); a request without dates uses the default seven-day range. Viewing the PDF is public. The PDF is stored in the
existing PostgreSQL `settings` table under `print_schedule_pdf`, so it survives
backend restarts. It changes only when the update button is pressed; updating the
website or nightly jobs does not replace it. Before first publication, the view
link explains that a schedule must be generated.

The compact chronological table uses readable 10-point title text and targets one
page for ordinary weeks. Busy schedules and long titles continue onto additional
pages with repeated column headings and day labels; no showing or title is dropped
to force a single page. Each page includes the selected dates and updated timestamp.
If publication fails, the previous PDF is preserved.

## Manager dashboard

After signing in at `/admin-ui/login.html`, open **Manager dashboard** (direct URL:
`/admin-ui/manager.html`) for the phone-friendly, read-only day view. It uses the
same admin login and session. The schedule and day boundaries use
`America/New_York`, regardless of the phone's timezone; the date picker allows
today and the seven calendar days on either side.
The page itself has no editing controls, but the shared admin session still
grants the existing editing privileges on the other admin screens.

“Scheduled now” and “Next scheduled” are estimates from schedule times and
known runtimes, not confirmation of actual playback. Entries with unknown
runtimes have no estimated end and are never labeled current. The page shows
closures, includes an overnight movie from the preceding date when its known
interval is still active, and refreshes on opening, date changes, manual
refresh, return to the foreground, and once per minute while visible. A failed
refresh marks retained information as stale. Local times in the repeated
fall-back hour resolve to the earlier occurrence; nonexistent daylight-saving
local times produce a clear schedule-load error and need correction in the
schedule.

## Trailer management

After signing in, use **Trailer management** at `/admin-ui/trailers.html`.
Copy clips into the theater Mac's `Trailers` folder; there is no browser
upload. The page shows reported title, filename, duration and availability;
staff can disable a clip or individually approve it for children, set
title-level kid-friendly-only restrictions, and mark the day's main feature.
Main-feature markers use the scheduled date, title and start time rather than
the replaceable schedule row UUID. A marker is cleared if its showing is
removed or moved; copied/inherited schedules do not inherit that daily marker.
The kid-friendly restriction is shared by all editions of the same movie.

The player identifies clips by SHA-256 content. A rename of identical contents
retains its decision; replacement content is a new, unapproved clip. Identical
duplicate files share one inventory identity and are treated as one clip per
gap. Restoring the same content after an authoritative missing scan restores
its prior approval and disabled state. Complete scans mark unseen clips
missing; incomplete scans do not. Inventory older than ten minutes is marked
offline/stale. Player writes and settings
reads use `PLAYER_SYNC_TOKEN` with a Bearer authorization header:
`POST /api/player/trailer-inventory` and `GET /api/player/trailer-settings`.
Configure the same token only in the player's private `config.json`; the
settings endpoint is not public. Do not commit the token. Local metadata is
retained for up to the player's schedule freshness limit, and unknown clips
remain ineligible when no known settings are available.

The authenticated `GET /api/player/control-room?date=YYYY-MM-DD` feed returns
all scheduled entries and closure information for the requested theater-local
date and the preceding date. Omitting `date` selects today in
`America/New_York`. Each entry includes its original local start date/time,
title, type, nullable runtime, schedule ID and library ID; use date, local start
time and library ID together as the durable showing identity. Successful empty
days return `entries: []` and `closure: null`; database errors remain errors,
not empty schedules. Responses include a UTC `generatedAt` and use
`Cache-Control: no-store`. This endpoint does not alter the movie-only
`/api/schedule/playback` contract. On poll failures, the player should retain
its last good response but clearly mark it stale or unavailable.

Run the focused backend tests with `npm test`.
