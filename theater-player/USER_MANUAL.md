# Theater Player Guides

Use `INSTALL_GUIDE.md` for setup and `OPERATIONS_MANUAL.md` for trailer
management, daily operation, and recovery. The player runs locally on the
theater Mac and reads schedule data from theater-backend; it does not deploy
or manage the backend.

## Movie files

Name files with their IMDb ID, for example `[tt0114709] Toy.Story-[1995].mp4`.
The ID is used to match the schedule; the rest of the filename is for staff.
For older Macs, 1080p H.264 MP4 with AAC audio is recommended over 4K, HDR,
and HEVC/H.265.

## File renamer

Run `python3 movie_renamer.py`, choose a movie file, enter its IMDb ID, and
select **Look Up**. Confirm or edit the title and year before selecting
**Rename File**. If the title is not in the theater library, enter its
details manually.
