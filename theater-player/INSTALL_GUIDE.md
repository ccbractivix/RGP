# Theater Player: Installation Guide

This guide covers the schedule-driven movie player, promotional clips, and
playback overlays. Do not rely on unattended operation until the equipment has
passed the tests below and the operations guide's three-day trial.

## What this stage does

The player reads the theater-backend playback schedule and launches local
movie files, trailers, and welcome clips in VLC. It checks scheduled files and
clip durations on request, and supports a single-movie M3U with optional
start/stop times as described in the operations manual. Playback countdown and
trailer labels use a native macOS overlay on the configured projector display.
A separate lightning overlay requires the updated amenities backend and
supervised Mac testing. The player does **not** manage projector selection for
VLC, remote controls, backups, downloads, email, iMessage, or power-on.
Experimental shutdown is disabled by default and requires supervised Mac
testing; it is not ready for unattended use. The readiness check does not inspect codecs or verify
that sound and picture reach the audience.

The optional camera snapshot feature is experimental and disabled by default.
Its native helper and camera permission flow have not yet been verified on the
theater Mac. The remote manager dashboard requires separate backend work; no
camera upload endpoint is deployed or assumed here.

Deploy the matching theater-backend changes and configure the private player
sync token before relying on trailer approvals or inventory. The playback
endpoint includes the previous seven days and today plus the next six calendar
days. Holiday titles follow the same promotion rules as other movies.

## Requirements

- A Mac with macOS, a logged-in theater account, network access to the backend,
  and a mounted movie drive.
- Python 3.9 or later (`python3 --version` in Terminal). Install Python if it is
  missing; macOS may prompt for developer tools the first time.
- VLC installed at `/Applications/VLC.app`; open it once manually and complete
  any security prompts.
- A movie file named with its IMDb ID, for example
  `[tt0114709] Toy.Story-[1995].mkv`. The player accepts MKV, MP4, M4V and MOV
  by default.

## Install

1. Copy the `theater-player` folder to a permanent location on the Mac, for
   example `~/TheaterPlayer`. Do not run it directly from a temporary download.
2. In Terminal, run:

   ```sh
   cd ~/TheaterPlayer
   ./install.sh
   ```

3. Edit `config.json` in that folder. Set `movie_folder` to the actual mounted
   library path, for example `/Volumes/Theater Library/Movies`. Verify
   `schedule_url` points to your deployed `/api/schedule/playback` endpoint and
   `vlc_executable` points to VLC. The trailer and welcome clip folders default
   to `Trailers` and `Welcome Clips` inside `movie_folder`; set
   `additional_trailers_folders` to a list of any additional trailer folders,
   such as the sibling `Trailers Christmas` folder. Leave it empty if there are
   no additional folders. Set
   `overlay_display_name` to the exact projector display name. Set
   `trailer_settings_url` and `trailer_inventory_url` to the backend's player
   endpoints and add the matching `PLAYER_SYNC_TOKEN` value to local
   `player_sync_token`. Never commit the token. JSON paths must be quoted.
4. With the drive mounted and the backend reachable, check upcoming files:

   ```sh
   python3 theater_player.py --config config.json --check
   ```

   Resolve errors before a show. The command checks current and upcoming movies
   in the endpoint's extended date window, plus promotional clip durations and
   the overlay executable when configured.
5. In macOS, arrange the projector as an extended display and configure the
   desired audio output. This stage does **not** select a particular display or
   audio device for VLC. Manually test VLC full-screen on the projector and
   verify it stays there after a restart. Confirm English audio, subtitles, and
   speaker channels with representative files. Build the native trailer tools
   and confirm the projector's display name:

   ```sh
   sh install-trailers.sh
   ./playback-overlay --list-displays
   ```

   Verify `overlay_display_name` matches exactly. Follow the operations manual
   to test the overlay and install trailer assets.
6. During an agreed test period, run `./start.sh`, then `./status.sh`. Inspect
   `logs/launchd.out.log` and `logs/launchd.err.log`. Use `./stop.sh` to stop.
   The service controls its own VLC process; close any unrelated VLC playback
   before testing.
7. Configure automatic login and prevent system sleep as planned. Automatic
   login with FileVault disabled is a security tradeoff; secure the room and
   account. A LaunchAgent starts only after the user logs in.
8. Reboot with the drives and projector connected. Verify login, drive mount,
   player status, video placement, audio, and playback. Repeat after a projector
   and decoder power cycle. Scheduled Mac startup must be configured and tested
   separately; automatic shutdown is experimental and disabled by default.

`install.sh` creates `~/Library/LaunchAgents/com.rgp.theater-player.plist`
and creates `config.json` only if it does not already exist. Re-run it after
moving the player directory or changing the Python installation, then restart
the service. The LaunchAgent uses the interactive process type for video
playback. It does not deploy theater-backend.

## Experimental camera setup

Only in a separate supervised test installation, run `sh install-camera.sh`
to build `Theater Camera.app`. Set `camera_enabled` to `true`, and ensure
`camera_timezone` names the theater's IANA time zone. The default local folder
is `~/Documents/TheaterPlayer/Snapshots`; `camera_snapshot_folder` can change
it. The Mac must grant camera access, and exactly one video camera must be
available. Permission persistence, the helper's app identity, image orientation
and camera behavior still need a real Mac test. Do not disturb live playback
to perform that test.

Leave `camera_upload_url` empty until the backend contract and deployment are
agreed and tested. An optional upload requires a plain HTTPS URL and the
private `player_sync_token`; redirects are refused. See the operations manual
for retention and privacy details.

See `OPERATIONS_MANUAL.md` in this folder for daily use, recovery, and test
procedures.
