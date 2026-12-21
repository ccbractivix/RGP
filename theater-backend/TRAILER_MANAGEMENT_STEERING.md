# Theater trailer management: steering document

## Purpose and status

Plan trailer management in theater-backend and coordinate playback with
theater-player. This document records the owner's decisions and identifies
questions still needing a decision; it is not a description of completed
functionality. Do not deploy or restart the theater Mac's player during a
showing without coordinating with the owner.

The goal is to put trailers between all shows when time and suitable clips
allow, while making the daily main feature prominent and protecting the
morning children's audience. The theater schedule in theater-backend remains
the single source for showtimes.

## Agreed operator workflow

- Staff copy trailer files into the Mac's existing `Trailers` folder, not
  through a browser upload. Use the existing IMDb-ID filename convention,
  for example `[tt0087538] The Karate Kid Trailer.mp4`. Multiple trailers
  can exist for the same movie.
- The player discovers local trailer files, reads their durations, and
  reports an inventory to theater-backend. The backend cannot directly
  access the Mac's drive.
- Theater-backend is the management interface. Staff can see each trailer
  and its associated movie, duration, and availability; approve individual
  trailers for the children's showing; and disable individual trailers.
  Surface missing and unreadable files and stale/offline inventory.
- Approval is **per trailer**, not inferred from the movie's rating. A new
  or unknown trailer is **not approved for children** until staff explicitly
  approves it. Disabled or missing trailers are not eligible.
- In the backend schedule, staff mark one showing per day as that day's
  **main feature**. Do not add a separate late-show flag.
- Staff continue placing filler videos in the player's `Welcome Clips`
  folder. These help fill gaps when eligible trailers do not. This document
  does not specify a new upload or management interface for welcome clips.

## Lineup intent

- Plan a lineup between shows and before the first show when there is time.
  Reserve the daily main-feature trailer as the **last trailer before each
  other movie**, when an eligible, available trailer fits. Do not promote a
  movie immediately before its own showing. If the main-feature trailer
  cannot be used, play other eligible clips when possible.
- The 9 a.m. children's movie may use only explicitly child-approved
  trailers. This rule takes precedence over main-feature priority.
- Relax the current first-showing-only and 90-minute time-of-day matching
  restrictions. The agreed direction is to promote movies throughout the
  coming week, including repeat showings, rather than only new runs.
  Exact horizon boundaries still need a decision below.
- Do not repeat the same clip within one gap, including after a player
  restart. It may be used again in a later gap so the main feature can be
  promoted repeatedly throughout the day.
- Use known clip durations to choose a lineup that makes effective use of
  the available time; use welcome clips as filler. Main-feature priority
  must not be lost merely because other clips fill the available time first.
  The owner wants movies on time; a missing, disabled, unreadable, or
  child-ineligible trailer must never delay or prevent a movie.
- Schedule edits and closures should be reflected in future lineup decisions
  without staff separately programming the player. Preserve existing
  countdown, trailer-label, lightning-alert, M3U, and movie-recovery
  behavior unless the owner explicitly approves a change.

## Backend and player boundary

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

## Existing implementation and deployment context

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
two-minute over-duration stall limit. A late M3U feature can require operator
review instead of starting automatically. Do not silently change either
behavior: the exact tradeoff between finishing a trailer and starting a movie
on time remains open.

The theater Mac's tested LaunchAgent uses `ProcessType: Interactive` to avoid
observed frame loss. Preserve this setting when updating or reinstalling the
player. Backend changes and the player branch have had separate deployment
paths; verify the branch and deployment state rather than assuming all
player changes are already on `main`.

## Decisions to resolve with the owner

1. Define the precise coming-week window, whether it includes today, and
   whether holiday titles retain any special treatment.
2. Decide whether the children's restriction is tied strictly to 9 a.m. or
   should be an explicit per-show audience setting, including schedule
   changes and special screenings.
3. Decide what to do if the day's main feature has already shown and has no
   later showing: whether to keep promoting it, and what the trailer overlay
   should say without advertising a past time. Also define behavior for
   multiple main-feature trailers, no marked feature, and a feature that is
   removed or moved.
4. Decide how tightly a lineup must fit and whether a running trailer may
   delay a feature. Account for VLC startup, polling, clip duration error,
   the countdown's **Starting soon** state, and late M3U review.
5. Decide how welcome clips relate to the main-feature trailer's desired
   last position, whether welcome clips need child-suitability controls, and
   the behavior after the final showing or across midnight.

## Acceptance scenarios

- Staff drop in two trailers for the same movie, see them independently,
  approve only one for children, and can disable either one.
- A marked main feature's suitable trailer is reserved as the last trailer
  before another showing if it fits. The same trailer can appear before
  another movie later that day, but not twice in one gap.
- An unapproved main-feature trailer never plays before the children's
  movie; an approved alternative or welcome clip can play instead.
- An unavailable trailer, failed inventory scan, restart, renamed/replaced
  file, offline backend, and schedule save do not silently erase settings or
  bypass children's approval.
- Movie priority, countdown and trailer overlays, lightning alert, and M3U
  recovery continue to work. A coordinated Mac/VLC test verifies real clip
  transitions, audio, display, and timing before unattended use.
