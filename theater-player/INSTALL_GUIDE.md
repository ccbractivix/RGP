# Theater Player: Installation Guide

This guide is for the stage-one test installation on the theater Mac. It is
independent of the other RGP manuals. Do not rely on unattended operation
until the equipment has passed the tests below and the operations guide's
three-day trial.

## What this stage does

The player reads the theater-backend playback schedule and launches local
movie files in VLC. It checks for missing, empty, unreadable, or duplicate
matching files on request, and supports a single-movie M3U with optional
start/stop times as described in the operations manual. A separate, optional
lightning overlay is described in the operations manual and requires the
updated amenities backend and supervised Mac testing. The movie player does
**not** yet manage projector selection, trailers, remote controls,
backups, downloads, camera images, email, iMessage, power-on, or shutdown. The
check does not inspect codecs or verify that sound and picture reach the
audience.

The theater-backend change included with this version must be deployed before
testing after-midnight playback: its playback endpoint needs to include the
previous day. Stage one does not change the public schedule.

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
   `vlc_executable` points to VLC. JSON paths must be quoted.
4. With the drive mounted and the backend reachable, check upcoming files:

   ```sh
   python3 theater_player.py --config config.json --check
   ```

   Resolve errors before a show. The endpoint covers yesterday, today, and
   tomorrow; the command checks current and upcoming movies in that window.
5. In macOS, arrange the projector as an extended display and configure the
   desired audio output. This stage does **not** select a particular display or
   audio device for VLC. Manually test VLC full-screen on the projector and
   verify it stays there after a restart. Confirm English audio, subtitles, and
   speaker channels with representative files.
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
   separately; this version does not power the Mac on or off.

`install.sh` creates `~/Library/LaunchAgents/com.rgp.theater-player.plist`
and creates `config.json` only if it does not already exist. Re-run it after
moving the player directory or changing the Python installation, then restart
the service. It does not deploy theater-backend.

See `OPERATIONS_MANUAL.md` in this folder for daily use, recovery, and test
procedures.
