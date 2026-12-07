# go4launch-backend

Standalone backend for the **go4launch** Space Coast launch tracker.

## Setup

1. Deploy on Render (or any Node.js host) as a Web Service
2. Set environment variables (see below)
3. Update the `api-base` meta tag in `go4launch/index.html` to the deployed URL

## Environment Variables

| Variable | Required | Description |
|---|---|---|
| `DATABASE_URL` | Yes | PostgreSQL connection string |
| `LL2_API_KEY` | Recommended | Launch Library 2 API key (The Space Devs). Sent as `Authorization: Token …`. Strongly recommended in production — unauthenticated LL2 access is rate-limited to ~25 requests/hour per IP, which can cause launches to stop appearing. |
| `GO4LAUNCH_CODES` | Yes | Comma-separated admin auth codes (e.g. `1234,5678`) |
| `GITHUB_TOKEN` | For image uploads | GitHub personal access token |
| `GITHUB_REPO` | For image uploads | GitHub repo (e.g. `ccbractivix/RGP`) |
| `GITHUB_BRANCH` | No | Branch for image commits (default: `main`) |
| `SENDGRID_API_KEY` | For emails | SendGrid API key (requires Mail Send permission) |
| `SENDGRID_FROM` | For emails | Verified sender email address in your SendGrid account (required when `SENDGRID_API_KEY` is set) |
| `GO4LAUNCH_ARCHIVE_URL` | No | Public frontend URL (default: `https://ccbractivix.github.io/RGP/go4launch`) |
| `CHANNEL_API_URL` | No | (Reserved) |
| `CHANNEL_ADMIN_CODE` | No | (Reserved) |
| `GO4LAUNCH_LOCATION_IDS` | No | Comma-separated LL2 location IDs (default: `12,27`) |
| `GO4LAUNCH_GALLERY_BASE_URL` | No | Base URL of the Google Sites gallery hall used to auto-derive per-launch gallery links (default: `https://sites.google.com/view/holidayinnclubcape/home/rocket-talk/galleries`) |
| `GO4LAUNCH_GALLERY_WINDOW_DAYS` | No | How many days back to pull completed launches when building the gallery hall (default: `120`) |
| `LL2_BASE_URL` | No | Override the LL2 base URL/version (default: `https://ll.thespacedevs.com/2.3.0`) |
| `LL2_VERSION_CHECK_CRON` | No | Cron expression for the scheduled LL2 version monitor (default: `0 7 * * *`, i.e. daily 7:00 AM Eastern) |
| `LL2_ALERT_WEBHOOK_URL` | No | Incoming webhook (Slack/Discord/Teams) to actively notify when LL2 looks deprecated or a newer version appears. If unset, alerts go to the logs only |
| `LL2_ALERT_EMAIL` | No | Email address(es) to notify of LL2 upkeep alerts (comma-separated for multiple). Reuses `SENDGRID_API_KEY` + `SENDGRID_FROM`; both must be set for email to send |
| `CORS_ORIGIN` | No | Additional allowed CORS origins (comma-separated) |
| `PORT` | No | Server port (default: `3002`) |
| `NODE_ENV` | No | Set to `production` for SSL database connections |

## API Routes

### Public (`/api`)
- `GET /api/content` — All CMS content
- `GET /api/content/:launchId` — Single launch content
- `GET /api/launches` — Launches selected for the main listing (LL2 proxy + stored snapshots)
- `GET /api/special-event` — Visible special-event card, or `null` when hidden
- `GET /api/special-event/image` — Custom image for the visible special-event card
- `GET /api/galleries` — Auto-built gallery hall (see **Gallery hall automation** below)
- `GET /api/ll2-status` — Latest result of the scheduled LL2 API version/deprecation monitor
- `POST /api/archive` — Archive a completed launch
- `GET /api/archive` — Archive index
- `GET /api/archive/:year/:month` — Launches for a month
- `GET /api/archive/launch/:id` — Single archived launch
- `POST /api/saw-it` — Submit "I saw this" email

### Admin (`/admin`) — requires `X-Auth-Code` header
- `POST /admin/verify` — Verify an auth code (no auth required)
- `GET /admin/launches` — All managed launches, including hidden ones
- `GET /admin/special-event` / `PUT /admin/special-event` — Load or save the reusable special-event card
- `GET /admin/content/:launchId` — Load content for editing
- `POST /admin/content` — Save/update launch content
- `POST /admin/upload-image` — Upload launch card image
- `GET /admin/saw-it` — List email submissions
- `POST /admin/send-gallery-emails` — Send gallery emails

### Admin UI
- `/admin-ui/` — Self-contained admin dashboard (served same-origin)

Newly discovered launches are displayed automatically and retained until hidden.
Select a launch in the editor, change **Display this launch**, and save to show
or hide it. Hidden launches remain in the editor. To add an older or more distant
launch, enter its LL2 UUID manually and save it with the box checked. LL2
discovery still covers the next 14 days and recent launches; the archive and
gallery pages are independent of this main-listing setting.

Use **Special Event Card** to edit the single reusable card shown above the
launches. Add a title and an Eastern date and time to display it. Subtitle,
location, a plain-text description with paragraph breaks, and a JPG, PNG, or
WebP image up to 8 MB are optional. Check **Display this special event** and
select **Save Special Event** to publish it. Uncheck and save to hide it without
losing the saved content or image. It stays on the homepage until hidden and
has no detail or archive page. While published, it also appears automatically
as a 12-second slide on the building-1, building-2, and building-3 TV channels;
players refresh their lineups every five minutes.

## Gallery hall automation

The public **Galleries** page is built automatically — operators no longer
hand-edit `go4launch/data/galleries.json`. `GET /api/galleries`
(`services/galleryHall.js`) assumes a photo gallery exists for **every
completed Florida launch** and returns the hall by combining three sources:

1. **LL2 previous launches** (Florida only, last `GO4LAUNCH_GALLERY_WINDOW_DAYS`
   days) — each completed launch is mapped to a Google Sites gallery page.
2. **CMS overrides** — a launch's `gallery_url` in `go4launch_content` always
   wins, for pages that don't follow the naming convention.
3. **Curated static seed** (`go4launch/data/galleries.json`) — supplies
   historical entries and curated metadata (cover image, `featured` flag,
   description). A curated entry overrides the derived one for the same day.

Results are cached for 10 minutes. The frontend loads this endpoint and falls
back to the static seed when the backend is unavailable.

### Gallery page naming convention

Derived links follow:

```
{GO4LAUNCH_GALLERY_BASE_URL}/{YYYY}/{YYYYMMDD}_{mission-slug}
```

where the date is the **US Eastern** launch day and `mission-slug` is the
lowercased, dash-separated mission name (the part after `|` in the LL2 launch
name). Name new Google Sites gallery pages to match, or set the per-launch
`gallery_url` override in the admin CMS for exceptions.

## Auth

Uses simple auth codes (like amenities-backend) via `X-Auth-Code` header.
No sessions, no CSRF tokens, no cross-origin cookie issues.

## LL2 API version monitor

The backend talks to a **pinned** Launch Library 2 (TheSpaceDevs) API version
(`https://ll.thespacedevs.com/2.3.0` by default). A scheduled monitor runs
automatically — **no interaction required** — to catch the case where that
version is deprecated/removed or a newer version is published.

- **Schedule:** daily at 7:00 AM Eastern (`LL2_VERSION_CHECK_CRON` to override),
  plus once at startup.
- **What it checks:** that the pinned version's `/launches/upcoming/` endpoint
  still returns `2xx`, any `Sunset`/`Deprecation`/`Warning` headers, and whether
  the API host advertises a newer version than the one we're pinned to.
- **How you find out:** results are written to the server logs. If
  `LL2_ALERT_WEBHOOK_URL` is set (Slack/Discord/Teams incoming webhook) and/or
  `LL2_ALERT_EMAIL` is set, problems are also pushed there so you get an active
  notification. Email reuses the existing `SENDGRID_API_KEY` + `SENDGRID_FROM`.
  You can also check the latest result on demand at any time via
  `GET /api/ll2-status`.

When the monitor flags a newer version or a deprecation, the fix is a code
change: bump the version in `routes/api.js` (`LL2_BASE`) and the frontend
fallbacks, then redeploy.
