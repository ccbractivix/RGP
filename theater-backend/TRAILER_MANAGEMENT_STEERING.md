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
- The day's **main feature** is determined from schedule time, not a staff
  toggle: among movies scheduled to start from 6:59 p.m. through 8:32 p.m.
  inclusive in resort local time, the latest scheduled start is the main
  feature. If no movie falls in that window, there is no main-feature
  priority that day. If it has already played, promote it only when it has a
  later same-day showing; otherwise stop promoting it for that day.
- Staff continue placing filler videos in the player's `Welcome Clips`
  folder. These help fill gaps when eligible trailers do not. This document
  does not specify a new upload or management interface for welcome clips.

## Lineup intent

- Plan a lineup between shows and before the first show when there is time.
  Reserve one eligible main-feature trailer as the **last trailer before each
  other movie**, when an eligible, available trailer fits. Put welcome clips
  before it. Rotate fairly among multiple eligible trailers across gaps. Do
  not promote a movie immediately before its own showing. If the main-feature
  trailer cannot be used, play other eligible clips when possible.
- Audience suitability is set per showing; the 9 a.m. children's showing is
  marked as children's by default, with staff able to change it for special
  screenings or schedule changes. Children's showings may use only explicitly
  child-approved trailers. This rule takes precedence over main-feature
  priority. Welcome clips are considered child-appropriate because staff
  curate that folder.
- Relax the current first-showing-only and 90-minute time-of-day matching
  restrictions. Promote movies throughout today and the next six calendar
  days, including repeat showings. Holiday titles use the same horizon.
- Do not repeat the same clip within one gap, including after a player
  restart. It may be used again in a later gap so the main feature can be
  promoted repeatedly throughout the day.
- Use known clip durations to choose a lineup that makes effective use of
  the available time; use welcome clips as filler before the reserved
  main-feature trailer. Main-feature priority must not be lost merely because
  other clips fill the available time first. A clip already playing at
  showtime may finish, but must be stopped no later than two minutes after
  showtime so the feature can start. Do not start a new clip after showtime.
  A missing, disabled, unreadable, or child-ineligible trailer must never
  delay or prevent a movie.
- After the final movie of the day, show only the desktop; do not play
  post-show trailers or welcome clips.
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
  IMDb ID. Tie approval to exact file content: a rename retains approval,
  while replacing the media resets approval. Represent duplicate files
  separately for staff approval; if a rename cannot be matched to one prior
  file unambiguously, treat it as a new, unapproved trailer.
- Authenticates player inventory writes and protects staff management
  endpoints using the repository's existing security patterns. Avoid exposing
  local filesystem paths or administrative details through public endpoints.
- Handles stale or unavailable backend metadata safely: never assume an
  unknown trailer is child-approved. Use the last successfully synced
  settings while they are no older than the existing six-hour schedule
  freshness limit; after that, fail closed on trailers. Staff-curated welcome
  clips may still play.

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

As of this handoff, the theater Mac is running the supervised Up Next build;
trailer playback, poster display, and lightning-priority hiding have been
tested. The playback schedule now provides poster URLs. The existing trailer
selection rules still limit promotions to future first showings within three
calendar days (five for holiday titles), within 90 minutes of the target
show's time of day. The backend playback endpoint provides seven prior and
five future calendar days; implementing the agreed window of today plus the
next six days requires extending its future range by one day. The player
already reads trailer durations locally and tracks clips started per gap.

The current player lets a clip finish after showtime, with a two-minute
over-duration stall limit. The agreed new rule is to allow a clip already in
progress at showtime to finish, but stop it no later than two minutes after
showtime; do not start a new clip after showtime. A late M3U feature can
require operator review instead of starting automatically; preserve this
behavior.

The theater Mac's tested LaunchAgent uses `ProcessType: Interactive` to avoid
observed frame loss. Preserve this setting when updating or reinstalling the
player. Backend changes and the player branch have had separate deployment
paths; verify the branch and deployment state rather than assuming all
player changes are already on `main`.

## Implementation and verification

1. Implement safe file identity/reconciliation for duplicate trailers across
   renames and incomplete scans. When an exact future showing exists, the
   trailer band must name that next showing; never display a past time.
2. Verify the 9 a.m. children's audience default, staff override, and special
   screening behavior in schedule editing and copying.
3. Validate lineup packing, the two-minute showtime cutoff, VLC startup and
   polling delays, the countdown's **Starts next!** state, and late M3U review
   on the theater Mac.

## Acceptance scenarios

- Staff drop in two trailers for the same movie, see them independently,
  approve only one for children, and can disable either one.
- The latest scheduled movie in the inclusive 6:59 p.m.–8:32 p.m. window has
  its suitable trailer reserved last before another showing if it fits. The
  same trailer can appear before another movie later that day, but not twice
  in one gap.
- An unapproved main-feature trailer never plays before a children's
  showing; an approved alternative or welcome clip can play instead.
- An unavailable trailer, failed inventory scan, restart, renamed/replaced
  file, offline backend, and schedule save do not silently erase settings or
  bypass children's approval.
- Movie priority, countdown and trailer overlays, lightning alert, and M3U
  recovery continue to work. A coordinated Mac/VLC test verifies real clip
  transitions, audio, display, and timing before unattended use.
