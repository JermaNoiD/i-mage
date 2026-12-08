# I-Mage

Self-hosted photo hosting that keeps HDR. Galleries, thumbnails and zoom tiles stay HDR. The full
plan also covers encrypted client shares and raw culling.

Most hosting tools resize the SDR part of an HDR JPEG and throw away its **gain map** (the hidden second
image that tells HDR screens how much brighter each area should be). Their thumbnails come out flat.
I-Mage resizes the photo and its gain map together, so every size keeps HDR.

## Photo formats

| Format | Extensions | |
|---|---|---|
| JPEG | `.jpg` `.jpeg` | The main format. HDR gain maps (Phocus, Lightroom, Ultra HDR) are kept at every size. |
| HEIC / HEIF | `.heic` `.heif` `.hif` | Published in SDR |
| AVIF | `.avif` | Published in SDR |
| PNG, WebP | `.png` `.webp` | Published in SDR. Transparency becomes white. |
| TIFF | `.tif` `.tiff` | Published in SDR (8-bit; 16-bit files are reduced) |

Every format is published as JPEG renditions that keep the original's colour profile and orientation.
Camera details show in the viewer, just as for JPEGs. The originals stay as they are: a client share that allows downloads hands out the exact file you
uploaded, in its own format. Raw camera files (3FR, CR3, DNG, …) are not supported. Export JPEGs from your
editor instead.

A file's contents must match its extension, so a renamed or unsupported file is refused with a clear
message.

## Status

Built so far:

- **Library**: plain folders. Every folder of photos is a gallery, set up with an optional `gallery.yaml`.
- **Renditions**: each photo at several widths, so the browser can pick a sharp size for the screen. Also
  a deep-zoom tile pyramid. Every file keeps the original's gain map, colour profile and HDR settings.
- **Public site**: a static site built from the public galleries only. It has a justified photo grid, a
  full-screen viewer with deep zoom down to 100%, CSS themes and a fade-in loading screen. It is published
  to a RustFS/S3 bucket and served by Traefik, so no app server is exposed.
- **Encrypted client shares**: a private link per client gallery. It is end-to-end encrypted, with
  optional password, expiry and original downloads. See [Client shares](#client-shares).
- **Web admin**: sign-in, browser upload and a watched ingest folder, an Inbox, galleries, shares and
  publishing, all from the browser. See [Web admin](#web-admin).
- **Command line** and **Docker image**.

Still to come: raw culling, and the round trip with your editing apps.

## Library layout

```
library/
  portfolio/
    gallery.yaml
    Scotland_0213.jpg
  clients/smith-wedding/
    gallery.yaml
    ...
```

`gallery.yaml`: every setting is optional.

```yaml
title: Smith Wedding
description: June 2026, Edinburgh
visibility: private      # public | private (default: private, so new folders never go public by accident)
downloads: default       # default | yes | no: whether clients may download originals
sort: name               # name | taken | manual
order: [first.jpg, second.jpg]   # used with sort: manual
cover: first.jpg
theme: ''                # theme name (default: the site theme)
```

Folders named `@eaDir`, `#recycle`, or starting with `.` or `_` are skipped. Photo titles and captions
come from the photo's own metadata (`dc:title` and `dc:description`, as written by Lightroom, Capture One
and similar apps).

## Commands

The image is published for amd64 and arm64 as `git.jermanoid.com/jermanoid/i-mage` (tags `latest`, the
version, e.g. `0.2.0`, and the git commit). The examples below use a local build (`i-mage:dev`); either works.

```sh
docker build -f dockerfile -t i-mage:dev .
I="docker run --rm -v /photos/library:/library:ro -v /photos/i-mage-config:/config:ro -v i-mage-data:/data i-mage:dev"
$I scan                  # galleries, visibility, photo counts
$I inspect /library/portfolio/Scotland_0213.jpg
$I render                # renditions for every photo (only new or changed ones)
$I build                 # the public site into /data/site
docker run --rm -p 127.0.0.1:8080:8080 -v i-mage-data:/data i-mage:dev serve   # preview it
$I setup-bucket          # once: create the bucket, allow anonymous reads (never listing)
$I publish --dry-run     # what would change in the bucket
$I publish
```

`build` and `publish` render whatever is missing first. They upload only what changed, and delete what the
site no longer holds: a gallery switched to private disappears on the next publish. They refuse to prune
a folder or bucket prefix that doesn't carry I-Mage's `.i-mage-site` marker, so a wrong `S3_BUCKET`
can't wipe another bucket. The site never touches `shares/`; that folder belongs to the client shares.

Run `publish` on a schedule (for example daily from cron) so expired shares are removed on time.

A full sample setup is in [`deploy/`](deploy/):

- `docker-compose-sample.yml`: the web admin and the publisher job.
- `traefik-photos-labels.yml`: the `photos.<domain>` route, as labels for the existing `rustfs` container.
- `traefik-photos-file.yml`: the same route for Traefik's file provider. Point it at the RustFS container
  (`http://rustfs:9000`), never at the public S3 hostname: Traefik would send the request back to itself
  as `photos.<domain>` and loop until the proxy falls over.

The route only passes GET and HEAD. It maps `/gallery/` to `index.html` and shows the site's 404 page for
missing files. It also adds a strict Content Security Policy and strips the S3 headers.

## Web admin

```sh
docker run -d --name i-mage-admin -p 8090:8090 \
  -v /photos/library:/library -v /photos/ingest:/ingest -v /photos/i-mage-config:/config -v i-mage-data:/data \
  -e INGEST_DIR=/ingest -e S3_ENDPOINT=… -e S3_BUCKET=… -e S3_KEY=… -e S3_SECRET=… \
  i-mage:dev admin
docker logs i-mage-admin          # the first-time setup code
```

Keep the admin on your own network. Don't port-forward it; the public site is the bucket. The library
mount must be **read-write**, because the admin moves photos and writes `gallery.yaml`. Mount `/config`
read-write too to edit the site from the admin. Read-only works, but the Site page then only shows the
settings.

**First run:** the admin prints a one-time setup code in its log (it is also in
`/data/admin/setup-code`). Open `http://<server>:8090`, enter the code, and create your account. The code
means a stranger on your network can't claim the admin before you do. Forgot your password?
`docker exec -it i-mage-admin python -m i_mage user reset-password <name>`.

- **Inbox**: new photos land here first, in `_inbox/` inside the library. The gallery scan skips that
  folder, so nothing in the Inbox is ever published. Upload by dragging photos onto the page, or drop
  them in the ingest folder. Photos already in the library are recognised by content and skipped. Select
  photos (click the circle, shift-click for a range, ⌘/Ctrl-A for all) to move them into a gallery or
  delete them.
- **Ingest folder** (`INGEST_DIR`): checked every 30 seconds. A file is only taken once it has stopped
  changing, so a copy in progress is never picked up half-written. It is moved into the Inbox by default;
  Settings can switch that to copy instead. Anything that isn't a supported photo (raws included) is left
  where it is.
- **Galleries**: create, rename (shares follow), set title, description, public/private, order and the
  original-download default, drag to reorder, pick a cover. Removing a gallery sends its photos back to
  the Inbox. Nothing is deleted.
- **Trash**: deleted photos go to `_trash/` in the library until you empty it from the Inbox page.
- **Shares**: create, copy the link, edit (title, expiry, downloads, password) and revoke. Changes are
  uploaded right away.
- **Publish**: one button renders new photos and uploads the site and the shares, with progress and a
  log. A dot on *Publish* means there are changes that aren't live yet.
- **Site**: title, address, footer, theme, custom CSS, fonts, logo, the loading screen and the share
  defaults. A live sample shows the loading screen as you edit. **Preview** builds the real site with the
  saved settings and opens it inside the admin, before anything is published. Saving writes `site.yaml`
  (the previous version is kept as `site.yaml.bak`) and is checked exactly like a build, so a bad colour
  or a missing file is refused with a message. If `site.yaml` was edited by hand after the page loaded, the
  save stops instead of overwriting it. Comments in a hand-written `site.yaml` are not kept.
- **Settings**: Inbox and ingest options and accounts.

The admin's own pages show small HDR previews (stored in `/data/previews/`). Sign-in uses a hashed
password (scrypt), a signed HttpOnly cookie, CSRF protection on every change and throttling of failed
sign-ins. If you reach the admin over HTTPS (for example through Traefik, LAN-only), set
`ADMIN_COOKIE_SECURE=true`, plus `ADMIN_TRUST_PROXY=true` so it sees the real client address.

## Client shares

```sh
$I share create clients/smith-wedding                     # prints the link
docker run --rm -it … i-mage:dev share create clients/smith-wedding --password --expires 2027-01-31 --downloads no
$I share list                                             # --all includes expired and revoked
$I share link <id>                                        # the link again
$I share update <id> --expires 14d                        # also --downloads, --password, --no-password, --title, --gallery
$I share revoke <id>                                      # deleted from the bucket right away
```

A share link looks like `https://photos.example.com/shares/<id>/#k=<key>`. Everything is encrypted
before upload (AES-256-GCM): the photos, the zoom tiles, the originals, and even the title, captions,
EXIF and file names. The key is the part after `#`. Browsers never send that part to a server, so the
bucket, Traefik and their logs never see it. The browser decrypts everything locally, and the photos still
show in HDR.

- **Password** (optional, prompted or `SHARE_PASSWORD`): the link alone no longer opens the gallery.
  The link and the password are both needed, so a leaked link can't be brute-forced on its own.
- **Expiry** (`30d`, `6w`, `2027-01-31`, `never`; default from `site.yaml`): when a share expires or is
  revoked, its files are deleted from the bucket. Only a small generic page stays, telling the client the
  gallery has ended.
- **Downloads**: whether clients may download originals. The share's setting wins, then the gallery's
  `downloads:`, then `site.yaml`. When downloads are off, the originals are not uploaded at all.
  Public galleries never include originals.
- Share changes are published straight away when S3 is configured. Share keys live in
  `/data/shares/` (mode 600): back that folder up and keep it private.
- Shares are live. Adding photos to the folder and running `publish` updates the share; the link stays
  the same.

Anyone who has the link can pass it on, just like any delivery link. Use a password or a short expiry
for sensitive work. Anything a client has already downloaded stays with them.

## The site

Site files and settings live in `/config`:

```
config/
  site.yaml
  custom.css            # optional, loaded after the theme
  themes/<name>/theme.css
  assets/               # logo, font files
```

```yaml
title: Jermanoid Photography
description: Landscapes and travel
base_url: https://photos.example.com   # for link previews (og:image)
theme: dark                            # dark | light | a folder in themes/
custom_css: custom.css
footer: © 2026 Jermanoid
show_exif: true                        # camera, lens and exposure in the viewer
fonts:
  - {family: Cormorant, file: fonts/Cormorant.woff2, weight: 400}
loading:                               # the fade-in screen; false turns it off
  text: JERMANOID
  subtext: photography
  logo: logo.svg
  font: Cormorant
  background: '#000'
  color: '#fff'
  hold: 1.2                            # seconds before it fades to the gallery
  once: session                        # session (once per visit) | always
shares:
  downloads: true                      # default: clients may download originals
  expires_days: 30                     # default share lifetime (0 = never)
```

A theme is a set of CSS variables: colours, fonts, page margin, photo gap and row height. Copy
`app/i_mage/site/themes/dark.css` to start your own. Every setting is validated, so a typo or an unsafe
value stops the build with a message instead of shipping a broken site.

**Viewer:** use arrow keys, swipe or the side buttons to move between photos. Double-click or
double-tap, scroll, pinch, or press `1` to zoom to 100%; `0` fits the photo again. Press `i` for details
and `Esc` to close. Each photo has its own link (`/portfolio/#scotland-0213`). Every pixel is drawn by
an `<img>` (never a canvas), because browsers only render HDR in images.

## Settings

| Variable | Default | |
|---|---|---|
| `LIBRARY_DIR` | `/library` | Galleries. Read-only is fine for the command line; the admin needs read-write. |
| `CONFIG_DIR` | `/config` | `site.yaml`, themes and assets. Read-only is fine for the command line; the admin's Site page needs read-write. |
| `DATA_DIR` | `/data` | Renditions, the built site and app state. Use a local disk. |
| `RENDITION_WIDTHS` | `400,800,1200,1600,2400,3200` | Width ladder |
| `TILE_SIZE` | `512` | Zoom tile size |
| `JPEG_QUALITY` / `TILE_QUALITY` | `90` / `85` | |
| `RENDER_WORKERS` | `2` | Each 100 MP photo needs about 2 GB of RAM while rendering. |
| `S3_ENDPOINT` | | For example `http://rustfs:9000` |
| `S3_BUCKET` / `S3_PREFIX` | / empty | Where the site goes. Give it its own bucket or prefix. |
| `S3_KEY` / `S3_SECRET` | | Credentials with write access to that bucket |
| `S3_REGION` | `us-east-1` | |
| `S3_PUBLIC_URL` | | Where visitors reach the site, when it isn't the S3 address. Example: upload to `https://s3.test.com`, publish as `https://phototest.test.com`. Used for share links and link previews. `base_url` in `site.yaml` (Site → Address) overrides it. |
| `PUBLISH_WORKERS` | `16` | Parallel uploads |
| `INBOX_DIR` / `TRASH_DIR` | `<library>/_inbox` / `<library>/_trash` | Admin: new and deleted photos. Same disk as the library, so moves are instant. |
| `INGEST_DIR` | (off) | Admin: a drop folder to watch |
| `ADMIN_PORT` / `ADMIN_BIND` | `8090` / `0.0.0.0` | |
| `ADMIN_COOKIE_SECURE` | `false` | `true` when the admin is only reached over HTTPS |
| `ADMIN_TRUST_PROXY` | `false` | `true` behind one reverse proxy (uses its X-Forwarded-For/-Proto) |
| `MAX_UPLOAD_MB` | `2048` | Largest single upload |

Renditions are written to `/data/renditions/<content hash>/` and published under
`r/<content hash>-<settings hash>/`. Published files carry no EXIF, so GPS and serial numbers never leave
the library. File names and folder paths of the originals aren't published either.

## Development

```sh
python3 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m pytest tests
```

HEIC support comes from `pillow-heif` (in `requirements.txt`). Put a real gain-map JPEG at
`./Scotland_0213.jpg` to run the real-file test. Sample photos are git-ignored.

`scripts/hdrcheck.swift` measures HDR headroom with Core Image (macOS):
`swiftc -O scripts/hdrcheck.swift -o hdrcheck && ./hdrcheck file.jpg`
