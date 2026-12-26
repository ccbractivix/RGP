# Theater trailer management and manager dashboard steering

## Status and scope

This is a planning document, not a description of deployed features. The
trailer plan below preserves the owner decisions and open questions from
`theater-backend/TRAILER_MANAGEMENT_STEERING.md` on
`copilot/theater-trailers`. The manager dashboard is an additional,
mobile-friendly, read-only schedule view; trailer management should not block it.
Verify branch and deployment state before implementation.

**Implementation handoff:** Dashboard and trailer changes are not deployed.
The experimental player re-enables promo playback using verified immutable
in-memory media and restores the seven previously skipped tests. Do not deploy
the player for unattended operation: the handoff and playback timing still
require a coordinated test with VLC on the theater Mac. Configure
the same private secret as backend environment variable `PLAYER_SYNC_TOKEN`
and as `player_sync_token` in the Mac player's private `config.json`; never
commit or share it. The owner is available for supervised testing at any time.

### Existing foundations

- `schedule` stores a date, local start time and library reference; `library`
  supplies the title, content type and optional runtime in minutes. A date may
  also have a record in `theater_closures`.
- `services/schedule-data.js` reads schedule and closure data. Its existing
  formatted end time wraps at midnight without an end date, so it is not
  sufficient by itself for identifying an overnight showing.
- `/api/schedule/playback` returns movies from seven days before through five
  days after today, with closure flags. It is a public playback feed, not a
  manager authentication boundary or a full +/- seven-day dashboard API.
- The backend serves an authenticated admin UI and admin API using an existing
  session and passphrase. The public schedule is intended for guests.
- `theater-player/` exists in this checkout. The trailer branch contains
  additional player code and documentation, including the VLC-based trailer
  behavior described below. `docs/HOW_IT_WORKS.md` describes an older
  Python/MPV controller; verify the active player and deployment rather than
  treating that description as the current integration contract.

## Manager dashboard

### Camera snapshot handoff (proposal; not implemented)

The owner wants the manager dashboard and local control room to show the
latest theater-camera still. The player captures only while its movie process
is running, at :05, :20, :35 and :50, and retains local images for 90 days.
The date, actual capture time and player-owned movie title are burned into
each image. Process ownership is not proof of picture or sound.

Coordinate the URL and metadata contract with the player before deployment.
The experimental player currently proposes a raw JPEG `PUT` authenticated by
the existing player bearer token, up to 2 MiB, with `X-Capture-Slot` as an
ISO 8601 timestamp including its UTC offset. This is the scheduled slot, not
the exact capture time; the actual capture time is visible in the image.
Redirects are refused. A failed upload leaves the local still in place and is
not retried; a later capture triggers a new upload. This proposal is not a
deployed endpoint.

The backend should validate auth before consuming a strictly size-bounded
body, validate JPEG content and timestamp, and atomically replace the single
latest image and metadata in durable private storage. Reject older uploads
without replacing newer images, including across restart and daylight-saving
transitions. Expose it only through the existing authenticated admin session;
never use a public static directory or public image URL. Send `no-store`
headers and do not put credentials in logs or URLs. The dashboard should show
the latest available image, its slot, and clear stale/unavailable status; do
not imply it is live. Preserve the previous image when an upload fails.
Test authorization, malformed and oversized images, ordering, replacement,
session expiration, unavailable/stale states and durable restart behavior.
No backend changes or live deployment are authorized by this handoff alone.

### Player control-room handoff (requested; not yet agreed or deployed)

The local Mac control-room window needs the entire theater day, not only
movies. Coordinate a backward-compatible feed containing each scheduled
entry's local date and start time, title, type, runtime when known, closure
status and library identity when available. Nonmovie entries must remain
separate from the playback `shows` list so they cannot trigger VLC. A
`dayEntries` array is one proposed shape, not an implemented contract.
Preserve overnight start-date identity and distinguish unavailable data from an
empty day. Agree on the transport, authentication and schema before deployment.

The existing manager dashboard is schedule-based; it does not report actual
player activity. The local window's playback state remains player-owned, and
neither a remote live-status endpoint nor a Daily Activity Report is currently
specified or implemented by this handoff. The playback settings and inventory
endpoints have been reached successfully in prior testing; verify the live
deployment and integration before relying on them.

Backend action list:

1. Agree with the player agent on the feed's schema, transport, authentication
   and freshness/error semantics.
2. Provide the full-day entries and closure information, including stable
   movie identities, without changing the existing movie playback list.
3. Cover nonmovies, missing runtime, closures, overnight showings and empty or
   unavailable days in tests; preserve existing playback API behavior.
4. Coordinate deployment and integration testing with the player agent. Live
   playback status and a Daily Activity Report are separate future decisions,
   not prerequisites for this feed.

### Purpose and access

Provide a phone-friendly page showing the currently scheduled movie, or the
next scheduled movie if none is currently in progress, and the rest of the
selected day's schedule. This is a schedule-based estimate, **not** a live
playback monitor: it cannot confirm that a movie started, stopped, or is
actually playing.

Serve the page from the theater backend under the existing authenticated
`/admin-ui` area, with a clearly labeled link from the existing dashboard.
Reuse the existing login, session and HTTPS deployment; do not expose a new
public manager feed, embed credentials, or add write controls. Follow the
existing session-expiry flow and give a clear prompt to sign in again.
Existing shared admin credentials grant editing privileges elsewhere; a
separate read-only manager role would require an explicit future access-control
design, not merely hiding links on this page.

### Date navigation and presentation

- Open on today's date in `America/New_York`, regardless of the phone's time
  zone. Show the selected date and theater time zone.
- Show one calendar day at a time, with accessible Previous day, Next day and
  Today controls. As a working interpretation, allow dates from seven calendar
  days before today through seven calendar days after today, inclusive; disable
  navigation beyond those bounds. Recompute the bounds when theater-local
  midnight passes, and clamp the selected date if it is then outside them.
- List the day's scheduled entries chronologically, including movies, live
  events and videos so staff can see the complete theater day; identify
  non-movie types. Each entry shows title, scheduled start, runtime and
  **estimated** end, including an end-date/next-day indicator when appropriate.
  Retain long titles without clipping important information.
- On today, highlight the scheduled movie whose interval contains the current
  instant; otherwise highlight the next movie starting today. Display
  “Scheduled now” or “Next scheduled,” not an assertion of actual playback.
  If there are overlapping movie intervals, show all qualifying current
  movies rather than arbitrarily claiming only one is playing. If there is no
  current or upcoming movie today, say so; do not silently select tomorrow.
  Other dates show the day's schedule without a “now” or “next” claim.
- Include a movie started on the previous calendar date when its known interval
  is still in progress today, marked as having started yesterday. It should
  appear once in the current-status area, not be misrepresented as a showing
  starting today. Remaining entries are grouped by their scheduled start date.
- Show a closure prominently, including its type and available reopening
  information. Do not label entries on a closed day as playing or next;
  optionally list them as blocked by the closure, not as active showings.
  Apply closure status to the show's scheduled start date, including an
  overnight carryover. Distinguish a closed day, an empty day, a load failure,
  and an expired session.
- A missing, zero, negative or otherwise invalid runtime means runtime and end
  are unknown. Do not invent an end or infer that the movie is currently
  playing; a future entry with unknown runtime can still be the next scheduled
  movie. A known interval is current at its start and stops being current at
  its estimated end.
- Use a responsive single-column layout, readable text, adequate touch
  targets, semantic controls, keyboard/screen-reader labels and visible focus.
  Avoid horizontal scrolling on typical phone widths. Loading, error and
  retry states must be usable on mobile.

### Data and time contract

Add a small authenticated, read-only manager endpoint under `/admin`, returning
the requested date's entries, closure and enough previous-day data to detect
an overnight current movie. Validate real `YYYY-MM-DD` dates and enforce the
same inclusive +/- seven-day bounds on the server, using theater-local today.
Return a structured empty day rather than dropping it. Responses should include
the selected date, `America/New_York`, generation time, and each entry's stable
schedule ID, start date/time, title, type, runtime, closure status and an
unambiguous estimated end date/time or explicit unknown value. Keep raw,
machine-readable dates and times separate from display labels. Use
`Cache-Control: no-store`; return explicit 400/401/500 responses as applicable.
Do not invoke unrelated poster/year backfills merely to view this dashboard.

Compute time comparisons and end instants consistently in the theater's IANA
time zone, using elapsed runtime minutes and calendar-day arithmetic rather
than assuming every day is 24 hours. Handle nonexistent and repeated local
times at daylight-saving transitions explicitly: use one documented,
consistent conversion policy or return an unambiguous validation/error state
instead of silently guessing. Preserve the existing public schedule and
playback API contracts. Centralize reusable interval logic where practical;
do not derive current status by parsing formatted 12-hour strings or by
comparing only times of day.

Fetch fresh data on opening, date changes, manual refresh and returning to the
foreground; refresh periodically while visible and recompute the current
highlight as time advances. Show a last-successful-update time. If a refresh
fails, clearly mark any retained data as stale and offer retry; never present
cached data as confirmed live status. Avoid excessive polling and discard
out-of-order responses when the selected date changes quickly.

### Verification and rollout

- Cover date bounds and invalid dates, auth/session expiry, empty days,
  closures and reopening text, and all content types.
- Cover before/start/end/after boundaries, overlapping entries, unknown
  runtime, overnight carryover and end-date display, plus daylight-saving
  transitions and a phone in a different time zone.
- Cover edits appearing after refresh, stale/error/retry behavior, rapid date
  navigation, local midnight and accessible mobile navigation.
- Confirm existing public schedule, playback and admin editing behavior remain
  unchanged. Document the manager URL, login, timezone, estimated-status
  limitation and refresh behavior in the theater README and staff manual when
  the feature is implemented.

## Theater trailer management: steering document

### Purpose and status

Plan trailer management in theater-backend and coordinate playback with
theater-player. This document records the owner's decisions and identifies
questions still needing a decision; it is not a description of completed
functionality. Do not deploy or restart the theater Mac's player during a
showing without coordinating with the owner.

The goal is to put trailers between all shows when time and suitable clips
allow, while making the daily main feature prominent and protecting the
morning children's audience. The theater schedule in theater-backend remains
the single source for showtimes.

### Agreed operator workflow

- Staff copy trailer files into the Mac's existing `Trailers` folder, not
  through a browser upload. Use the existing IMDb-ID filename convention,
  for example `[tt0087538] The Karate Kid Trailer.mp4`. Multiple trailers
  can exist for the same movie.
- The player discovers local trailer files, reads their durations, and
  reports an inventory to theater-backend. The backend cannot directly
  access the Mac's drive.
- Theater-backend is the management interface. Staff can see each trailer
  and its associated movie, duration, and availability; approve individual
  trailers for restricted showings; and disable individual trailers.
  Surface missing and unreadable files and stale/offline inventory.
- Approval is **per trailer**, not inferred from the movie's rating. A new
  or unknown trailer is **not approved for children** until staff explicitly
  approves it. Disabled or missing trailers are not eligible.
- In the backend schedule, staff mark one showing per day as that day's
  **main feature**. Do not add a separate late-show flag. If that showing is
  removed or moved, clear the designation for staff to select again. When
  none is marked, use other eligible trailers without main-feature priority.
- Staff can mark any title **kid-friendly trailers only**; its showings
  must use only individually child-approved trailers, regardless of showtime.
  The setting applies to every edition/version of the same movie and must not
  be silently weakened by edits or schedule changes.
- Staff continue placing filler videos in the player's `Welcome Clips`
  folder. Welcome clips have not yet been added to the library and will have
  various durations. All welcome clips may play before restricted titles;
  they do not require individual child-suitability approval. This document
  does not specify a new upload or management interface for welcome clips.

### Lineup intent

- Plan a lineup between shows and before the first show when there is time.
  Reserve the daily main-feature trailer as the **last trailer before each
  other movie**, when an eligible, available trailer fits. Do not promote a
  movie immediately before its own showing. If the main-feature trailer
  cannot be used, play other eligible clips when possible.
- Any title marked **kid-friendly trailers only** may use only explicitly
  child-approved trailers. This rule takes precedence over main-feature
  priority and is not tied to 9 a.m.
- Relax the current first-showing-only and 90-minute time-of-day matching
  restrictions. The agreed direction is to promote movies throughout the
  next seven calendar days (today and the following six), including repeat
  showings, rather than only new runs. Holiday titles use the same rules.
- Suppress promotion of any title for 24 hours after its last showing ends
  in a Monday-Sunday week, but cancel that cooling-off period at the start
  of the next week. If neither actual end nor runtime is available, suppress
  promotion until an end can be determined or the week ends. Recompute the
  weekly last showing when the schedule changes.
- Promote only titles with a future scheduled showing; do not promote a
  main-feature title without one. When multiple main-feature trailers are
  eligible, shuffle the choice.
- Do not repeat the same clip within one gap, including after a player
  restart. It may be used again in a later gap so the main feature can be
  promoted repeatedly throughout the day.
- Use known clip durations to choose a lineup that makes effective use of
  the available time. Main-feature priority must not be lost merely because
  other clips fill the available time first. A trailer may start only more
  than 61 seconds before the next movie. If a trailer cannot start within
  that rule, play welcome clips in shuffled order without repeating a clip
  before that particular movie, until the movie starts. Once every available
  welcome clip has played, repeat the shuffled pool. Preserve per-movie
  progress across restarts. If welcome clips are unavailable and no trailer
  can start, use the existing idle screen and countdown until the movie.
- After the final movie of the day ends, stop trailers and welcome clips and
  show the existing idle screen until 15 minutes before the next day's first
  movie, when the pre-show period starts.
- A running trailer may delay a movie, but the movie must play immediately
  after that trailer ends: do not start another trailer or welcome clip first.
  A missing, disabled, unreadable, or child-ineligible trailer must never
  delay or prevent a movie. A welcome clip already playing at showtime may
  also finish; start the movie immediately afterward, without another clip.
- Schedule edits and closures should be reflected in future lineup decisions
  without staff separately programming the player. Preserve existing
  countdown, trailer-label, lightning-alert, M3U, and movie-recovery
  behavior unless the owner explicitly approves a change.

### Backend and player boundary

The backend owns staff-entered metadata and the schedule; the Mac owns the
actual media files, duration inspection, and VLC playback. Design a reliable
inventory and settings exchange that:

- Preserves staff approvals and disabled status across rescans, player
  restarts, temporary missing drives, and backend outages. An incomplete or
  failed scan must not be treated as an authoritative empty inventory.
- Distinguishes unknown, missing, unreadable, and last-seen/offline states;
  shows when the inventory was last refreshed; and reports errors rather
  than silently treating a failed sync as success.
- Uses a stable identity for each clip, including multiple trailers for one
  IMDb ID. Do not accidentally transfer child approval to a different file.
  Decide and document how renames, replacements, duplicates, and restoration
  after a missing drive are handled.
- Authenticates player inventory writes and protects staff management
  endpoints using the repository's existing security patterns. Avoid exposing
  local filesystem paths or administrative details through public endpoints.
- Handles stale or unavailable backend metadata safely: never assume an
  unknown trailer is child-approved. Define how the player uses previously
  saved settings and its existing schedule freshness limit.
- Preserves main-feature marking when a schedule is saved unchanged. Current
  schedule saves delete and recreate rows, so a raw schedule row UUID alone
  is not a durable identity. Handle edits, deletions, copying/inheritance,
  and one-main-feature-per-day validation deliberately.
- Carries the title's kid-friendly restriction to the player reliably, with
  safe handling of stale or missing settings, and preserves it when title
  metadata is edited.

### Existing implementation and deployment context

Inspect the current repository and live deployment before implementation;
branch contents may differ. Relevant starting points include:

- `theater-player/theater_player.py`: discovery, duration cache,
  `promotion_targets`, lineup packing, per-gap progress, playback, and
  overlays.
- `theater-player/OPERATIONS_MANUAL.md` and `INSTALL_GUIDE.md`: current
  behavior, setup, and supervised testing.
- `theater-backend/routes/api.js`: playback schedule endpoint.
- `theater-backend/routes/admin.js`, `admin-ui/dashboard.html`, and
  `services/scheduler.js`: schedule editing and copying.
- `theater-backend/routes/library.js` and `admin-ui/library.html`: movie
  library editing, including the existing holiday flag.

As of this handoff, the player runs on the theater Mac and trailer playback
has been observed. The existing rules limit promotions to future first
showings within three calendar days (five for holiday titles), within 90
minutes of the target show's time of day. The current backend playback
endpoint provides seven prior and five future calendar days; a wider
promotion horizon may require extending it. The player already reads trailer
durations locally and tracks clips started per gap.

The player currently allows a clip that runs past showtime to finish, with a
two-minute over-duration stall limit. The owner specified that a running
trailer or welcome clip may delay the movie, which must play after the clip
ends; a late M3U must start automatically rather than await operator review.
Reconcile that requirement with stall recovery explicitly.

The theater Mac's tested LaunchAgent uses `ProcessType: Interactive` to avoid
observed frame loss. Preserve this setting when updating or reinstalling the
player. Backend changes and the player branch have had separate deployment
paths; verify the branch and deployment state rather than assuming all
player changes are already on `main`.

### Decisions to resolve with the owner

1. Define how actual end time is obtained when available.
2. Reconcile immediate movie playback after a trailer with VLC startup,
   polling, duration error, the countdown's **Starting soon** state, stalled
   clips and automatic late M3U playback.

### Acceptance scenarios

- Staff drop in two trailers for the same movie, see them independently,
  approve only one for children, and can disable either one.
- A marked main feature's suitable trailer is reserved as the last trailer
  before another showing if it fits. The same trailer can appear before
  another movie later that day, but not twice in one gap.
- An unapproved main-feature trailer never plays before the children's
  movie; an approved alternative or any welcome clip can play instead.
- A marked title uses only approved trailers at any showtime. Test the
  strictly-greater-than-61-second threshold, shuffled welcome clips without
  per-movie repeats until the pool is exhausted, and trailer and welcome-clip
  overruns followed immediately by the movie, including a late M3U.
- Suppress a title's promotion for 24 hours after its weekly last showing ends
  or until the next week begins, whichever comes first; cover both boundaries.
- An unavailable trailer, failed inventory scan, restart, renamed/replaced
  file, offline backend, and schedule save do not silently erase settings or
  bypass children's approval.
- Movie priority, countdown and trailer overlays, lightning alert, and M3U
  recovery continue to work. A coordinated Mac/VLC test verifies real clip
  transitions, audio, display, and timing before unattended use.

### Additional considerations

The owner states that the theater has rights to play the material. Confirm
storage capacity and ownership, and the management and deployment rollback
process. Do not assume
that scheduled movie runtime includes trailers or that the manager dashboard's
estimated end reflects trailers, delays, or manual playback changes.
