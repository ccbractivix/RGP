# Theater Player: Operations Manual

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

## Trailers, welcome clips, and countdowns

The clip folders default to `Trailers` and `Welcome Clips` inside
`movie_folder`; configure `trailers_folder` or `welcome_clips_folder` to use
different locations. Add extra folders to `additional_trailers_folders`.
Supported clip formats default to MP4, M4V, and MOV.
Trailer filenames must contain the movie's IMDb ID, for example
`[tt1234567] Example Trailer 1.mp4`. Multiple clips can be stored for a title.
Welcome clip filenames do not need an IMDb ID.

The player promotes future showings today and the next six calendar days,
including repeat and holiday showings. The daily main feature's eligible
trailer is reserved as the last trailer before other movies when it fits.
Titles are not promoted before their own showing. After a title's last
showing of the Monday-Sunday week, promotion pauses for 24 hours or until
Monday, whichever is earlier. An unknown end remains blocked until determined
or the week ends.

The backend's Trailer management page receives local inventory and controls
per-clip approval, disabled status, kid-friendly title restrictions and daily
main-feature selection. Configure `trailer_settings_url`,
`trailer_inventory_url`, and the matching `player_sync_token` in the Mac's
private `config.json`; configure `PLAYER_SYNC_TOKEN` in the backend. Never
commit or share the token. If settings are missing or stale, trailers are
withheld; unknown clips are never approved for children. An incomplete or
empty scan does not mark unreported files missing. An intentionally empty
folder therefore requires operator reconciliation.

The player reads clip durations with the native `media-duration` helper and
caches them by file path and modification metadata. The readiness check
inspects the clips and reports unreadable durations. Trailers start only when
more than 61 seconds remain. Welcome clips are shuffled and do not repeat
before a movie until the pool is exhausted. A clip may finish after showtime;
it is stopped only if it exceeds its measured duration by two minutes. The
feature, including a late M3U, then starts immediately. After the final movie,
clips stop until 15 minutes before the next day's first movie.

Before playback, clips are verified against their content identity and served
to VLC from immutable bytes. Clips must be nonempty and at most 1 GiB.

The native playback overlay shows an **Up Next** panel in the bottom-left between
movies, over the desktop and clips, with the next movie's title, poster,
showtime, and countdown. It is hidden overnight after the final movie, and
appears 15 minutes before the first showing. The countdown updates every second
without additional schedule requests; if a clip is still playing at showtime,
it changes to **Starts next!** When runtime is known, it also shows an estimated
end, accounting for an expected clip overrun; actual playback may differ.
The panel hides when the movie starts. During
a movie trailer, a matching bottom-right card shows the promoted movie's
poster, title and next showing. It may obscure subtitles.

The updated lightning overlay takes priority and hides the trailer card while
an alert is active, moving Up Next above the banner. Both native overlays must be updated for this coordination;
the lightning service remains independent. They exchange the display name and
alert expiry through `~/Library/Caches/RGP/TheaterPlayer/Lightning`. A stale
state expires automatically, including after a crash. Errors are logged in
the respective overlay logs. Lightning alerts are supplementary and do not
replace pool-closure procedures.

The matching backend must provide poster URLs in its playback schedule.
Posters are downloaded asynchronously and cached in
`~/Library/Caches/RGP/TheaterPlayer/Posters`; an unavailable poster leaves a
text-only panel and never blocks movie playback. The overlay must be built and
configured for the exact projector display name; it does not control where
VLC places its video. Schedule polling remains unchanged.

Build and test the overlay and duration helper on the theater Mac:

```sh
cd ~/TheaterPlayer
sh install-trailers.sh
./playback-overlay --list-displays
./playback-overlay --check-countdown
./playback-overlay --test 'EXACT PROJECTOR DISPLAY NAME'
```

For a preview with posters in both cards, append a local image path:
`./playback-overlay --test 'EXACT PROJECTOR DISPLAY NAME' '/path/to/poster.jpg'`.

Set `overlay_display_name` in `config.json` to the exact unique name reported
for the projector, then run `python3 theater_player.py --config config.json
--check`. In a supervised test, verify a real poster, the one-second countdown,
the trailer card and the lightning banner together over fullscreen VLC and
the desktop, including the transition to **Starts next!** and the feature.
Confirm the trailer card disappears during the alert and returns afterward.
The local overlay test uses a fictional show and does not check the backend or
poster. Install updates only during a coordinated maintenance window. Do not
restart or update the player during a showing. The playback overlay runs as a
child of the player; the lightning banner remains a separate service.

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

For an M3U show starting more than 30 seconds late, or recovering with a saved
nonzero playback offset, the player does not start VLC. It logs the issue and
marks the show `needs_review` rather than risking playback from the wrong
position. Stop the service and handle the show manually; the player has no
automatic alert or control-panel approval yet.

Before using a playlist for a real show, test it with the player and actual
VLC on the theater Mac, especially the end point and subsequent showtime.
The readiness check cannot confirm VLC honors the stop time.

If playback starts more than 30 seconds after the scheduled start, the player
seeks approximately to the schedule position. After a player restart or a
VLC error, it attempts to resume near its last saved position; it estimates
position from elapsed time, not VLC's actual playhead. It can replay or skip a
few seconds, and it cannot reliably account for buffering or manual pauses.
Automatic resume is attempted only until two hours after the scheduled end.
VLC failures are retried twice per showing, then logged as failed. A normal
VLC exit is treated as completed, even if a damaged file ended prematurely.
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
The player does not shut down the Mac after the last show; configure Mac power
on/off separately.

## Start, stop, and diagnose

### Independent activity log

`activity_log.py` can run as a separate user LaunchAgent without restarting the
player. It reads `~/TheaterPlayer/logs/launchd.out.log` and the Mac's boot and
`last` records. Daily text reports are in `~/Documents/TheaterActivity/`.
On first start it includes earlier events from that calendar day, then follows
new events and checks for Mac boot/shutdown records. The SQLite database in
that folder preserves progress across restarts.

Movie, trailer and welcome entries record **launch requests**, not confirmed
picture or sound. Player stops are recorded when the player logs a shutdown
request, which does not establish why it stopped. Mac shutdowns come from
system history and may not appear until the next startup; crashes or power
loss may not have a shutdown record. Log rotation, missing logs, or limited
system history can leave gaps. Times are the Mac's local time; system history
shutdown times have minute precision. The logger is local only and sends no
alerts. Protect its folder and backups because filenames can identify content.
Check `logger.err.log` in the same folder for read or reporting failures.

To install from a separate logger directory, put `activity_log.py` and
`install-activity-log.sh` there and run `sh install-activity-log.sh`. This
installs only `com.rgp.theater-activity-log`, not the player LaunchAgent.
The Mac must be logged in for the user LaunchAgent to run.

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
VLC, without interrupting playback. When testing with the playback overlay,
confirm the trailer band hides for the 20-second test and reappears afterward.
The test shares alert state with the playback overlay and does not clear a real
alert. Then install the independent LaunchAgent:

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
