# Theater Player: Operations Manual

> **Do not deploy this version for unattended playback yet.** The new promo
> playback handoff requires a coordinated test with VLC on the theater Mac.
> Keep the currently installed player running until the test is arranged.

This is the standalone stage-one operations manual. See `INSTALL_GUIDE.md` in
this folder for installation.

## Before a show

1. Confirm the Mac is logged in, the movie drive is mounted, the projector and
   sound system are ready, and no unrelated VLC playback is running.
2. In Terminal, `cd ~/TheaterPlayer` (or your installation folder), then run:

   ```sh
   ./status.sh
   python3 theater_player.py --config config.json --check
   ```

3. Resolve missing, unreadable, empty, or duplicate file errors. Each scheduled
   IMDb ID must match exactly one playlist or, if there is no playlist, exactly
   one movie file in the library. The check covers the
   current and upcoming movies in the playback endpoint's limited window, not
   the whole library. It is not a full file-integrity or codec test.
4. Verify picture and sound using VLC and a representative test clip. Audio
   format, English track, subtitles, surround output, and full-screen display
   must be verified on the actual equipment. A successful check alone does not
   prove that a show will play correctly.

## Normal operation

The backend is the source of the movie schedule. The player polls it every
10 seconds with the example configuration. Network delay, VLC startup, and
the projector can add time; a start within 30 seconds is a target, not a
guarantee. It ignores live events and shows blocked by a theater closure.

When a show starts, VLC is asked to prefer English audio. VLC may still select
an unexpected or mislabeled track; verify it manually. The player does not
configure subtitles or select a specific screen or sound device. Depending on
the schedule and available clips, trailers or welcome clips may play between
movies; otherwise the Mac desktop is visible.

## Experimental camera snapshots

When explicitly enabled, a separate worker attempts snapshots at :05, :20,
:35 and :50 only while the player owns a running movie VLC process. The
image is stamped with the actual local date and time and the movie title;
running VLC alone does not confirm visible or audible playback. A movie
changing or ending during capture causes the image to be discarded. Missed
slots are not backfilled. The control-room window displays the latest local
image with its scheduled capture slot and warns when it is old; it is not a
live camera feed.

Files in `~/Documents/TheaterPlayer/Snapshots` are retained for 90 days and
then removed by the worker while the player is running. It only removes its
own recognized snapshot files; unrelated files are not retained or deleted
by this feature. Snapshots can contain identifiable people. Restrict access to
the Mac and its backups, and follow applicable privacy notices and policies.
Camera failures are logged and do not stop playback. Upload failures leave the
local snapshot in place; only a newly captured snapshot triggers another upload.

The helper, macOS permission flow and camera hardware remain unverified; do
not enable this on the live player before supervised testing. The remote
dashboard and authenticated backend upload are not yet implemented.

## Trailers, welcome clips, and countdowns

The clip folders default to `Trailers` and `Welcome Clips` inside
`movie_folder`; configure `trailers_folder` or `welcome_clips_folder` to use
different locations. Add sibling folders such as `Trailers Christmas` to
`additional_trailers_folders` in `config.json` to include them in inventory
and lineups and exclude them from movie-file searches. An inaccessible or
empty configured trailer folder makes the combined inventory scan incomplete;
it will not mark unseen files missing and trailers are held until a complete
scan succeeds. Supported clip formats default to MP4, M4V, and MOV.
Trailer filenames must contain the movie's IMDb ID, for example
`[tt1234567] Example Trailer 1.mp4`. Multiple clips can be stored for a title.
Welcome clip filenames do not need an IMDb ID.

The player considers every eligible movie showing from today through the next
six calendar days; repeat and holiday showings use the same rules. A title is
not promoted before its own showing. The title marked as that date's main
feature is reserved as the last trailer before other movies when its clip is
eligible and fits; eligible main-feature trailers are shuffled. A
“Kid-friendly trailers only” restriction applies to every edition of that
movie, and only explicitly approved trailers can play before its showing.
Trailer approval is per file and defaults to off.

At the end of a Monday-Sunday week, promotion of that week's last-shown title
is suppressed after its showing ends until 24 hours have elapsed or Monday
arrives, whichever comes first. If an ended showing has neither a known
runtime nor a determined actual end, that title remains suppressed until the
end can be determined or the next week begins. Successful VLC movie
completions are recorded locally so their observed end takes precedence over
the scheduled runtime. Unknown or unapproved inventory is never treated as
child-approved.

The player reads clip durations with the native `media-duration` helper and
caches them by file path and modification metadata. The readiness check
inspects the clips and reports unreadable durations. A trailer starts only
when more than 61 seconds remain before the next movie. The next day's
pre-show starts 15 minutes before its first movie, including when that time is
before midnight. Welcome clips are
shuffled and played without repeats for that showing; after the full pool has
played, it is reshuffled and may repeat. A clip already running at showtime
may finish, then the movie starts immediately without another clip. This also
applies if the clip overruns the scheduled start; a clip stopped for the
existing two-minute duration-stall limit is followed immediately by the movie.
After the final movie ends, promos stop and the existing idle screen remains
until the next pre-show window.

### Backend trailer management and inventory

The backend dashboard's **Trailer management** page shows files reported from
the theater Mac, their title, duration, availability, and last inventory time.
Files are never uploaded: copy them to the configured `Trailers` folder using
the IMDb filename convention. New files are unapproved for children by
default. Staff may approve each file, disable it, set a title's kid-friendly
restriction, and mark the daily main feature. Renames retain approval only
when file contents are unchanged; replacing a file creates a new content
identity and therefore needs a new approval. Incomplete scans, including an
empty or inaccessible trailer folder, never mark unreported files missing.
An intentionally emptied folder therefore requires operator reconciliation;
an empty scan is not authoritative. A missing drive or stale inventory should be
investigated before relying on trailer playback.

Configure `PLAYER_SYNC_TOKEN` in the backend environment, and set the matching
`player_sync_token` only in the local player's private `config.json` (never
commit or share it). The player sends a complete inventory after startup and
periodically; its trailer settings refresh every minute and are cached locally
for at most the configured schedule freshness period. If the backend is
unavailable, only unexpired settings are used. If settings or the target
title's restriction are missing or expired, no trailers are selected; welcome
clips and movies can still play. No credentials are needed in the
public schedule URL.

Clip hashing and inventory scans run outside the playback loop. Before a promo
starts, the player verifies its content identity and serves the verified,
immutable bytes to VLC over a private loopback URL. Clips must be nonempty and
no larger than 1 GiB; larger or invalid clips are skipped and logged. A stalled
filesystem operation can still block its worker. Real VLC playback and seeking
must be verified on the theater Mac before relying on this handoff.

The native playback overlay shows the Up Next card over the desktop and clips
between movies, or beginning 15 minutes before the first movie of the day. If
a clip is still playing at showtime, the countdown changes to **Starts next!**.
When the movie runtime is known, the card also shows an estimated end based on
the showtime and runtime. It adjusts if the current clip is expected to delay
the start; an end after midnight is marked with the number of days later.
The actual end may differ, especially when using an M3U.
The Up Next card sits in the lower-left corner. During a movie trailer, a
matching card in the lower-right corner shows the promoted title's poster
when available and its next showing; the lightning alert takes priority over
that card and moves Up Next above the banner. If a poster is unavailable, the
card displays its text without it.
The overlay must be built and configured for the exact projector display name;
it does not control where VLC places its video.

Build and test the overlay and duration helper on the theater Mac:

```sh
cd ~/TheaterPlayer
sh install-trailers.sh
./playback-overlay --list-displays
./playback-overlay --test 'EXACT PROJECTOR DISPLAY NAME'
```

For a preview with posters in both cards, append the path to a local image:
`./playback-overlay --test 'EXACT PROJECTOR DISPLAY NAME' '/path/to/poster.jpg'`.

Set `overlay_display_name` in `config.json` to the exact unique name reported
for the projector, then run `python3 theater_player.py --config config.json
--check`. Install clips only during a coordinated maintenance window. Do not
restart or update the player during a showing. The playback overlay runs as a
child of the player; the lightning banner remains a separate service.

### Control-room window (experimental)

The optional local window uses the authenticated control-room feed for the
full daily schedule and local player observations for playback status. Set
`control_room_enabled`, `control_room_display_name`, and `control_room_url` in
the private configuration, and use the existing `player_sync_token`. The
display name must uniquely identify the control screen, not the projector.
Build and preview it separately on the Mac before enabling it:

```sh
sh install-control-room.sh
./control-room --list-displays
./control-room --test 'EXACT CONTROL DISPLAY NAME'
```

The dashboard is independent of playback and labels stale schedules. Start
times mean VLC launch, not confirmation of picture or sound. A VLC exit cannot
yet establish a normal ending, so completed movies remain unchecked and
require review. The local history is not a Daily Activity Report. This
experimental feature needs supervised Mac validation before deployment.

## Cutting credits short with an M3U

For a movie with an existing library file, create a UTF-8 text file in the
library with `.m3u` or `.m3u8` as its extension and the same IMDb ID in its
name, for example `[tt1234567] Example.m3u`. A matching M3U takes precedence
over direct movie files with that ID. Use exactly one playlist per ID.

Example:

```text
#EXTM3U
#EXTVLCOPT:start-time=0
#EXTVLCOPT:stop-time=2918.5
[tt1234567] Example.mkv
```

Times are **seconds from the beginning of the movie**, not its remaining time.
Here, VLC should stop 48 minutes and 38.5 seconds into the movie. The movie
path can be absolute, relative to the playlist file, or a local `file://` URL;
update an old absolute
path when moving the playlist to a different Mac. The actual movie file must
exist and be readable. Do not include quotes around its path.

This version supports one local movie and optional `start-time` and `stop-time`
options before the movie path. It accepts `#EXTM3U` and `#EXTINF` metadata,
but rejects other instructions, duplicate time options, multiple media entries,
remote URLs, and a stop time at or before the start time. It does not silently fall
back to the full movie if the playlist is invalid. The player validates the
playlist and opens the playlist itself in VLC. `--check` shows the selected
playlist, movie, and times. The schedule and its published runtime are not
automatically changed.

For an M3U show starting late or recovering with a saved nonzero playback
offset, the player starts the playlist automatically from its configured
playlist position. It does not seek a playlist by the scheduled elapsed time;
verify its `start-time` and `stop-time` settings before using it.

Before using a playlist for a real show, test it with the player and actual
VLC on the theater Mac, especially the end point and subsequent showtime.
The readiness check cannot confirm VLC honors the stop time.

If playback starts more than 30 seconds after the scheduled start, the player
seeks approximately to the schedule position. After a player restart or a
VLC error, it attempts to resume near its last saved position; it estimates
position from elapsed time, not VLC's actual playhead. It can replay or skip a
few seconds, and it cannot reliably account for buffering or manual pauses.
Automatic resume is attempted only until two hours after the scheduled end.
VLC failures are retried twice per showing, then logged as failed. In the
default playback mode, a normal VLC exit is treated as completed, even if a
damaged file ended prematurely.
If the player itself was killed and its previous VLC process still exists,
the player waits rather than starting a second movie. It logs the process ID;
when that process exits, the showing is marked for manual review instead of
automatically replaying it. Rarely, a reused process ID can cause a false
alarm; investigate rather than terminating an unknown process.

The player lets a running movie finish even if the published runtime is short.
If it overlaps the next showing, the next movie waits; if its scheduled window
has already ended, it is missed. Removing the active show from the backend or
marking its date closed stops playback on the next successful schedule check.
Published times are not shifted automatically.

If the backend becomes unavailable, the player keeps the last schedule in
memory for up to six hours (configurable). A running movie can finish even
after that limit, but no new movie starts without a fresh enough schedule.
The cache does not survive a player restart. Check the logs and backend if the
network is unavailable; stale schedules may not reflect last-minute changes.
By default the player does not shut down the Mac. Configure automatic power-on
separately.

The standalone `libvlc-playback-preview.py` is an experimental, supervised
video/audio and event-observation tool. It is not integrated into scheduled
playback, does not verify media integrity or completion, and never invokes
shutdown. Its video placement, audio, interruptions, and M3U behavior have not
been validated as a replacement for the existing VLC application. The separate
shutdown path below is experimental. Continue using the current player until a
coordinated rollout.

### Experimental automatic shutdown

**Disabled:** A supervised Mac test showed the experimental LibVLC helper
reporting a verified end while video output failed. The player rejects
`experimental_observed_movies` and `experimental_shutdown_enabled` when
either is true. Do not use the helper for scheduled movies or shutdown;
its completion result cannot establish that the audience saw the film.
Both settings must remain false until a corrected implementation is tested.

The disabled prototype required a played/end event sequence. A stop,
error, pause, detected seek, missing duration or unexpectedly short playback
prevents verified completion; this is conservative telemetry, not proof of
file integrity or audible and visible playback. A manual stop was not retried.
An uncertain end is recorded for review and cannot trigger shutdown. After an
observed end, the player waits at least five minutes, then checks a newly
fetched schedule against the current player feed and a recognized daily
power-on from `pmset -g sched`. It requires the movie to be the last showing
on its start date, no showing affected before 30 minutes after power-on, and
no other recognized VLC or observed-movie process. If anything is uncertain,
the Mac remains on. Restarting the player loses the candidate and does not
reconstruct it from an old completion.

For a **read-only** check while the intended showing is in the state file:

```sh
python3 shutdown_preflight.py --config /path/to/test/config.json
```

This only checks the schedule and power-on interpretation. It does not enable
shutdown or test
completion, detect every other application, grant Automation permission, or
turn the Mac off. The actual request uses macOS System Events; the logged-in
account may need an Automation permission grant, and macOS may deny, delay, or
ask to confirm shutdown. A failed or unconfirmed request is not retried.
Never run two players against the same show or state. Do not use the test
folder's `install.sh`, `start.sh`, or `stop.sh` while the live player is
running: they target the live LaunchAgent and the stop script asks VLC to quit.
Verify the next automatic power-on separately before any supervised power-off.

## Start, stop, and diagnose

### Lightning banner (supervised trial)

The separate lightning overlay watches the amenities backend's main
**Lightning Close** button. It shows a red projector banner for six minutes
from activation, even if the closure is cleared earlier. A new activation
starts a new six-minute interval. Individual amenity closures and extensions
do not trigger it. A delayed or failed network connection can delay or miss an
alert. This is supplementary information, not a substitute for established
pool-closure or emergency procedures.

The amenities backend must have the lightning-activation endpoint deployed.
With the projector and splitter connected, compile and list displays:

```sh
cd ~/TheaterPlayer
swiftc lightning-overlay.swift -o lightning-overlay
./lightning-overlay --list-displays
```

Choose the exact projector display name. Names must be unique; a missing or
duplicate name is logged and no banner is shown. With staff notified and no
guests likely to mistake it for a real warning, test it for 20 seconds:

```sh
./lightning-overlay --test 'EXACT DISPLAY NAME'
```

Verify the banner is on the projector both over the desktop and over fullscreen
VLC, without interrupting playback. Then install the independent LaunchAgent:

```sh
sh install-lightning.sh 'EXACT DISPLAY NAME'
launchctl bootstrap "gui/$(id -u)" "$HOME/Library/LaunchAgents/com.rgp.theater-lightning.plist"
launchctl print "gui/$(id -u)/com.rgp.theater-lightning"
```

The agent starts at login. To stop it without stopping the movie player:

```sh
launchctl bootout "gui/$(id -u)" "$HOME/Library/LaunchAgents/com.rgp.theater-lightning.plist"
```

Check `logs/lightning.err.log` for connection or display errors. Confirm that
the system clock is correct, the Mac is awake and logged in, and the backend is
reachable. A real, coordinated Lightning Close test is required to verify
end-to-end activation and timing; the local display test does not contact the
backend or close amenities. Test again after display or HDMI equipment changes.

From the installation directory:

```sh
./start.sh
./status.sh
./stop.sh
```

Stopping the service stops the VLC process it owns. The scripts do not control
unrelated VLC windows. Logs are in `logs/launchd.out.log` and
`logs/launchd.err.log`. If configured, `log_file` is an additional log.

For a missing or duplicate file, fix the library or mount the drive and check
again. For an inaccessible backend, restore the network or service. For a VLC
error, verify the file manually and examine the logs. If a showing is marked
completed, failed, or needs review, the player does not automatically retry it. To replay a
show manually, stop the service and use VLC; coordinate with staff and restart
the service only when appropriate. Do not edit the player state while it is
running. The state file `player-state.json` holds the most recent showing's
recovery state; keep it when updating the player.

If picture or sound is wrong, use the Mac's display and sound settings and VLC
to diagnose it. Stage one has no remote control panel or automatic alerts.
If necessary, stop the service and play the movie manually. Tell staff the
public schedule will not automatically change for a manual delay or restart.

## Hardware trial

During a coordinated test window, `supervised-transition-test.py` can play one
trailer and the beginning of a movie using a temporary local schedule and
settings. It copies the trailer to a temporary directory, references the movie
without copying it, and stops its test player after the movie starts. It does
not modify the live schedule, configuration, or player state. The live player
may still start VLC at any time, so arrange a window with no scheduled playback.
Build the helpers first, then run:

```sh
python3 supervised-transition-test.py --trailer '/path/to/trailer.mp4' \
  --movie '/path/to/movie.mp4' --display 'EXACT PROJECTOR DISPLAY NAME'
```

The test uses the VLC executable configured in `~/TheaterPlayer/config.json`.
It does not verify the real backend's inventory or approvals, welcome clips,
fullscreen placement, or lightning alerts. Add `--simulate-overrun` to test a
trailer running beyond showtime: the temporary test helper intentionally
reports an underestimated duration, without modifying the clip or live cache.
The trailer must be at least 110 seconds long.
Add `--welcome` to use the supplied video as a stand-in welcome clip; it may be
combined with `--simulate-overrun`. This does not populate the real welcome folder.
Alternatively, `--live-snapshot` reads the real schedule and trailer settings
once, verifies the chosen trailer is eligible, and creates a simulated showtime
for the next scheduled title. The supplied movie is only a stand-in. The
isolated test player uses a local copy of that snapshot and sends its inventory
only to the local test server, not the real backend. Later backend changes are
not reflected during the test.

Before unattended use, run at least three days of scheduled tests and keep a
record of scheduled versus actual start, full-screen placement, audio and
subtitle selection, finish time, and any intervention. Include:

- Startup after login and reboot; mounted drives and projector/decoder power
  cycles.
- A movie crossing midnight, using the updated backend.
- A missing file, duplicate ID, backend outage, and restoration.
- VLC failure and player restart during a test showing; verify the resumed
  position and that the movie is not cut off at its scheduled end.
- A movie with known forced subtitles and a six-channel audio test.

Theater hardware and macOS behavior cannot be validated by the Linux
development environment. Do not treat this trial as complete until results
are reviewed on site.
