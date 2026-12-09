# I-Mage

Self-hosted photo hosting that keeps HDR. You get a public gallery site, encrypted client shares and a web
admin. The site is plain static files in an S3 bucket, so no app server faces the internet.

**HDR at every size.** Most hosting tools resize the SDR part of an HDR JPEG and throw away its **gain
map** (the hidden second image that tells HDR screens how much brighter each area should be), so their
thumbnails come out flat. I-Mage resizes the photo and its gain map together, so every size keeps HDR.

**Big photos are rendered in blocks.** Besides a few whole-photo sizes for the grid and the viewer, every
photo is cut into 512-pixel tiles at several zoom levels (a deep-zoom pyramid, like map apps use). The
viewer fetches only the tiles that are on screen at the current zoom. Why:

- A 100 MP photo is tens of megabytes as a file and hundreds of megabytes once a browser decodes it. Phones
  limit how large an image they will decode, and quietly show a blurry, downscaled copy instead. A screen
  full of tiles is only a few megapixels at any zoom, so a phone shows full detail without running out of
  memory.
- Zooming to 100% downloads just the part you are looking at, not the whole file, so it starts fast on any
  connection.
- Every tile is its own gain-map JPEG, so HDR holds at every zoom level.
- Tiles never change once written, so browsers and caches keep them forever. Republishing uploads only
  what changed.

## Install with Docker

The image is published for amd64 and arm64 as **`ghcr.io/jermanoid/i-mage`**: tags `latest`, each
version (e.g. `0.2.1`) and each git commit. You don't need to build anything.

```sh
docker pull ghcr.io/jermanoid/i-mage:latest
```

You also need an S3 bucket for the public site: RustFS, MinIO, AWS S3 or similar, with an access key that
can write to it.

**Everything in one stack (quickest start):** [`deploy/docker-compose-stack.yml`](deploy/docker-compose-stack.yml)
runs I-Mage together with RustFS (the bucket) and Traefik (serving the public site on port 80), so there's
nothing else to set up. Point a host name such as `photos.example.com` at the server first.

```sh
mkdir i-mage && cd i-mage
curl -fsSLo docker-compose.yml https://raw.githubusercontent.com/JermaNoiD/i-mage/main/deploy/docker-compose-stack.yml
curl -fsSLo .env https://raw.githubusercontent.com/JermaNoiD/i-mage/main/deploy/.env.sample
# edit .env: S3_KEY, S3_SECRET (they also become RustFS's admin login) and PHOTOS_HOST
mkdir -p library ingest archive config
docker compose up -d
docker compose run --rm i-mage setup-bucket       # once
docker compose logs i-mage-admin                  # the first-time setup code; the admin is on port 8090
```

The site is at `http://<PHOTOS_HOST>`; the RustFS console is at `http://<server>:9001/rustfs/console/`.
It is plain HTTP: add HTTPS in Traefik (for example a Let's Encrypt resolver) when the site goes on the
internet.

**With your own S3 server (Docker Compose):**

```sh
mkdir i-mage && cd i-mage
curl -fsSLo docker-compose.yml https://raw.githubusercontent.com/JermaNoiD/i-mage/main/deploy/docker-compose-sample.yml
curl -fsSLo .env https://raw.githubusercontent.com/JermaNoiD/i-mage/main/deploy/.env.sample
# edit .env: S3_KEY and S3_SECRET
# edit docker-compose.yml: S3_ENDPOINT, S3_BUCKET, S3_PUBLIC_URL, the user, the /path/to/... folders
docker compose up -d                              # starts the web admin on port 8090
docker compose logs i-mage-admin                  # the first-time setup code
docker compose run --rm i-mage setup-bucket       # once: create the bucket, allow public reads (never listing)
```

Open `http://<server>:8090`, enter the setup code and create your account. Then add photos, make a
gallery public and press **Publish**.

**With `docker run`:**

```sh
docker run -d --name i-mage-admin --restart unless-stopped -p 8090:8090 \
  -v /photos/library:/library -v /photos/ingest:/ingest -v /photos/archive:/archive -v /photos/i-mage-config:/config \
  -v i-mage-data:/data -e INGEST_DIR=/ingest -e ARCHIVE_DIR=/archive -e S3_ENDPOINT=http://192.168.1.10:9000 -e S3_BUCKET=photos \
  -e S3_PUBLIC_URL=http://192.168.1.10:8080 --env-file .env \
  ghcr.io/jermanoid/i-mage:latest admin
docker logs i-mage-admin                          # the first-time setup code
```

`.env` holds `S3_KEY` and `S3_SECRET` (see [`deploy/.env.sample`](deploy/.env.sample)).

The container runs as an unprivileged user (uid 1000 unless you set `user:`). That user must be able to
write to the library, config and data folders.

## Serving the public site

`publish` uploads the site to the bucket. Visitors then open it at `S3_PUBLIC_URL`, or `base_url` in
`site.yaml`. Whatever answers at that address must do two things:

1. Serve the bucket's files with anonymous GET (`setup-bucket` sets that policy; listing stays off).
2. Answer a folder address with its `index.html`: `/portfolio/` → `/portfolio/index.html`. S3 servers don't
   do this by themselves (RustFS and MinIO don't serve S3 "website" settings), so the home page would load
   but gallery links would fail.

Any reverse proxy can do both. If you use Traefik,
[`deploy/traefik-photos-file.yml`](deploy/traefik-photos-file.yml) is a ready-made route for its file
provider. It also allows only GET and HEAD, shows the site's own 404 page, adds a strict Content Security
Policy and strips the S3 headers. Point it at the S3 server directly (for example `http://rustfs:9000`),
never at the public S3 hostname. Traefik would otherwise send the request back to itself as the photos
address and loop until the proxy falls over.

## Photo formats

| Format | Extensions | |
|---|---|---|
| JPEG | `.jpg` `.jpeg` | The main format. HDR gain maps (Phocus, Lightroom, Ultra HDR) are kept at every size. |
| HEIC / HEIF | `.heic` `.heif` `.hif` | Published in SDR |
| AVIF | `.avif` | Published in SDR |
| PNG, WebP | `.png` `.webp` | Published in SDR. Transparency becomes white. |
| TIFF | `.tif` `.tiff` | Published in SDR (8-bit; 16-bit files are reduced) |

Every format is published as JPEG renditions that keep the original's colour profile and orientation.
Camera details show in the viewer, just as for JPEGs. The originals stay as they are: a client share that
allows downloads hands out the exact file you uploaded, in its own format. Raw camera files (3FR, CR3,
DNG, …) are not supported. Export JPEGs from your editor instead.

A file's contents must match its extension, so a renamed or unsupported file is refused with a clear
message.

## What's included

- **Library**: plain folders. Every folder of photos is a gallery, set up with an optional `gallery.yaml`.
- **Renditions**: each photo at several widths, so the browser picks a sharp size for the screen, plus the
  deep-zoom tiles. Every file keeps the original's gain map, colour profile and HDR settings.
- **Public site**: a static site built from the public and unlisted galleries only. It has a justified photo grid, a
  full-screen viewer with deep zoom down to 100%, CSS themes, a fade-in loading screen and optional
  watermarks.
- **Encrypted client shares**: a private link per client gallery. It is end-to-end encrypted, with an
  optional password, expiry and original downloads. See [Client shares](#client-shares).
- **Web admin**: sign-in, browser upload and a watched ingest folder, an Inbox, galleries, shares, site
  settings and publishing. See [Web admin](#web-admin).
- **Command line** for scripting and cron.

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
visibility: private      # public | unlisted | private (default: private, so new folders never go public by accident)
downloads: default       # default | yes | no: whether clients may download originals
sort: name               # name | taken | manual
order: [first.jpg, second.jpg]   # used with sort: manual
cover: first.jpg
theme: ''                # theme name (default: the site theme)
watermark: false         # burn the site's watermark into this gallery's photos
```

**Visibility:** `public` galleries are on the site and listed on its home page. `unlisted` galleries are on the
site too, but only people with the gallery's address find them: they're left off the home page and ask
search engines not to index them. `private` galleries are only reachable through client shares. Switching
between public and unlisted is instant (only pages change). Switching to or from private deletes or
uploads the gallery's image files, because a private gallery must not stay in the bucket.

Folders named `@eaDir`, `#recycle`, or starting with `.` or `_` are skipped. Photo titles and captions
come from the photo's own metadata (`dc:title` and `dc:description`, as written by Lightroom, Capture One
and similar apps).

## Web admin

Keep the admin on your own network. Don't port-forward it; the public site is the bucket. The library
mount must be **read-write**, because the admin moves photos and writes `gallery.yaml`. Mount `/config`
read-write too to edit the site from the admin. Read-only works, but the Site tab then only shows the
settings.

**First run:** the admin prints a one-time setup code in its log (it is also in
`/data/admin/setup-code`). Open `http://<server>:8090`, enter the code, and create your account. The code
means a stranger on your network can't claim the admin before you do. Forgot your password?
`docker exec -it i-mage-admin python -m i_mage user reset-password <name>`.

- **Inbox**: new photos land here first, in `_inbox/` inside the library. The gallery scan skips that
  folder, so nothing in the Inbox is ever published. Upload by dragging photos onto the page, or drop
  them in the ingest folder. Photos already in the library are recognised by content and skipped. Select
  photos (click the circle, shift-click for a range, ⌘/Ctrl-A or **Select all** for everything shown; on a
  phone, press and hold) to move them into a gallery or delete them.
- **Quick share** (Inbox): select photos, then **Share…**. They go into a new private gallery (by default
  `shared/<name>`) and you get its share link straight away, with the usual share options. Once the share
  ends, the gallery expires like any other (see Outbox and archive).
- **Copy links** (gallery page): for a public or unlisted gallery, copies the selected photos' own
  addresses on the site (`/<gallery>/#<photo>`, which opens the viewer on that photo), one per line.
- **Your own tags**: select photos and press **Tags…**, or open one photo and press **Add tags**. Type a tag
  and press Enter: tags you've used before are suggested first. With several photos selected, a tag only
  some of them have shows how many ("2/3"); click it to add it to all. They're kept in
  `/data/admin/tags.json` by photo content, so they follow a photo through moves and renames. Like the
  automatic tags, they are never written into your files or shown on the site.
- **Tags, filters and sorting** (Inbox and gallery pages): every photo is tagged automatically from what's
  already in it: camera, lens, year, month, shape (landscape, portrait, square, panorama), HDR or SDR, and
  file format. Tags are only used in the admin; they're never written into your files or shown on the
  site. Type in the filter box to find a tag (fuzzy: "x2d" finds "Hasselblad X2D II 100C"), then Enter or
  click to apply it; applied tags line up as highlighted chips (× or Backspace removes one). Tags of the
  same kind add to the filter ("Camera A or Camera B"), different kinds narrow it ("and taken in 2026"). Select all and the selection actions only touch the photos the
  filter shows, so "filter by camera, Select all, Move" files exactly those. Sort by date, name, camera,
  lens, focal length or file size. A gallery can only be reordered by dragging in its own order.
- **Ingest folder** (`INGEST_DIR`): checked every 30 seconds. A file is only taken once it has stopped
  changing, so a copy in progress is never picked up half-written. It is moved into the Inbox by default;
  Settings can switch that to copy instead. Anything that isn't a supported photo (raws included) is left
  where it is.
- **Galleries**: create, rename (shares follow), set title, description, visibility (public, unlisted or
  private), order, the original-download default and the watermark, drag to reorder, pick a cover. Each
  gallery shows its photo count and the size of its originals. Removing a gallery sends its
  photos back to the Inbox. Nothing is deleted.
- **Trash**: deleted photos go to `_trash/` in the library until you empty it from the Inbox page.
- **Shares**: create, copy the link, edit (title, expiry, downloads, password) and revoke. Changes are
  uploaded right away.
- **Publish**: one button renders new photos and uploads the site and the shares, with progress and a
  log. A dot on *Publish* means there are changes that aren't live yet.
- **Settings → Site**: title, address, footer, theme, custom CSS, fonts, logo, the loading screen, the share
  defaults and the watermark, with live samples of the loading screen and the watermark. **Preview** builds the
  real site with the saved settings and opens it inside the admin, before anything is published; saving
  rebuilds it, so it always matches what's saved. Saving writes
  `site.yaml` (the previous version is kept as `site.yaml.bak`) and is checked exactly like a build, so a
  bad colour or a missing file is refused with a message. If `site.yaml` was edited by hand after the page
  loaded, the save stops instead of overwriting it. Comments in a hand-written `site.yaml` are not kept.
- **Settings → General → Branding**: the admin's own name (instead of I-Mage) and logo (any image uploaded
  under Site; otherwise the wizard hat), in the top bar, on the sign-in page and in browser tabs.
- **Outbox and archive**: galleries that have run their course. A private gallery expires when its last
  share ends (expired or revoked); any gallery, public ones too, can also be given an **archive date**. After a
  **grace period** (7 days by default) it is due, and then, as set in Settings → Expired galleries and
  overridable per gallery, it either waits in the **Outbox** for you or is **archived automatically**. In the
  Outbox you can archive it (as a folder, a .zip or a .tar), download it as a zip, send its photos back
  to the Inbox, keep it for another grace period, or delete it for good (you type its name to confirm).
  Archiving ends its shares, moves its files to `ARCHIVE_DIR/<year>/<gallery>` with an `archive.json`
  describing it, and publishes so it leaves the bucket. The files only leave the library after the
  archive has been checked. **Restore** puts it back (under a new name if the old one is taken) with its
  settings; its old shares stay ended and its clock starts over. Every gallery page also has a **Download
  zip** of its originals. On the command line: `archive <gallery> [--format zip]`, `archives`,
  `restore <id>`.
- **Settings**: Inbox and ingest options, S3 publishing (the bucket and the number of parallel uploads),
  expired galleries and accounts.

The admin's own pages show small HDR previews (stored in `/data/previews/`). Sign-in uses a hashed
password (scrypt), a signed HttpOnly cookie, CSRF protection on every change and throttling of failed
sign-ins. If you put the admin behind an HTTPS reverse proxy (still LAN-only), set
`ADMIN_COOKIE_SECURE=true`, plus `ADMIN_TRUST_PROXY=true` so it sees the real client address.

## Command line

Everything the admin does is also a command. With Compose, use `docker compose run --rm i-mage <command>`;
with plain Docker:

```sh
I="docker run --rm -v /photos/library:/library:ro -v /photos/i-mage-config:/config:ro -v i-mage-data:/data \
   -e S3_ENDPOINT=… -e S3_BUCKET=… --env-file .env ghcr.io/jermanoid/i-mage:latest"
$I scan                  # galleries, visibility, photo counts
$I inspect /library/portfolio/Scotland_0213.jpg
$I render                # renditions for every photo (only new or changed ones)
$I build                 # the public site into /data/site
docker run --rm -p 127.0.0.1:8080:8080 -v i-mage-data:/data ghcr.io/jermanoid/i-mage:latest serve   # preview it locally
$I setup-bucket          # once: create the bucket, allow anonymous reads (never listing)
$I publish --dry-run     # what would change in the bucket
$I publish
```

`build` and `publish` render whatever is missing first. They upload only what changed, and delete what the
site no longer holds: a gallery switched to private disappears on the next publish. They refuse to prune
a folder or bucket prefix that doesn't carry I-Mage's `.i-mage-site` marker, so a wrong `S3_BUCKET`
can't wipe another bucket. The site never touches `shares/`; that folder belongs to the client shares.

Run `publish` on a schedule (for example daily from cron) so expired shares are removed on time.

## Client shares

```sh
$I share create clients/smith-wedding                     # prints the link
docker run --rm -it … ghcr.io/jermanoid/i-mage:latest share create clients/smith-wedding --password --expires 2027-01-31 --downloads no
$I share list                                             # --all includes expired and revoked
$I share link <id>                                        # the link again
$I share update <id> --expires 14d                        # also --downloads, --password, --no-password, --title, --gallery, --[no-]preview
$I share revoke <id>                                      # deleted from the bucket right away
```

A share link looks like `https://photos.example.com/shares/<id>/#k=<key>`. Everything is encrypted
before upload (AES-256-GCM): the photos, the zoom tiles, the originals, and even the title, captions,
EXIF and file names. The key is the part after `#`. Browsers never send that part to a server, so the
bucket, any proxy and their logs never see it. The browser decrypts everything locally, and the photos
still show in HDR.

- **Password** (optional, prompted or `SHARE_PASSWORD`): the link alone no longer opens the gallery.
  The link and the password are both needed, so a leaked link can't be brute-forced on its own.
- **Expiry** (`30d`, `6w`, `2027-01-31`, `never`; default from `site.yaml`): when a share expires or is
  revoked, its files are deleted from the bucket. Only a small generic page stays, telling the client the
  gallery has ended.
- **Link previews**: by default a share link shows a "Private gallery" card with your site name and logo,
  and nothing about the gallery. Preview apps never receive the key, so they can't read the encrypted
  title or photos. Turn on **Show the title and cover in link previews** on a share (`--preview` on the
  command line) to show its title and cover photo instead. Those two are then published unencrypted, so
  anyone with the link, even without the key, can see them. They're removed when the share ends.
- **Downloads**: whether clients may download originals. The share's setting wins, then the gallery's
  `downloads:`, then `site.yaml`. When downloads are off, the originals are not uploaded at all.
  Public galleries never include originals. With downloads on, the client can download one photo from
  the viewer, **Download all**, or **Select photos** and download those. Several photos always come as one
  zip, decrypted in the client's browser. Chrome and Edge write it straight to a file the client picks;
  other desktop browsers (Brave, Safari, Firefox) build it first, then save it as one download. On phones
  the photos go to the share sheet instead (Save Image to Photos, Save to Files, AirDrop…), up to 20 photos
  or 300 MB at a time.
- **Email**: with Settings → Email filled in (your SMTP server; a local relay needs only the server and a
  From address), every share has an **Email** button, and so does the link shown after making one. Each
  recipient gets their own email with the full link and an optional note. A share's password is never
  emailed: send it another way. If the server needs a login, put the password in `.env` as
  `SMTP_PASSWORD`; the admin never stores it.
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
watermark:                             # how it looks; each gallery turns it on
  image: logo.png                      # PNG/WebP (default: the loading-screen logo)
  color: auto                          # auto | white | black
  opacity: 15                          # percent
  size: 20                             # logo width, % of the photo's shorter side
  spacing: 1                           # gap between logos, in logo widths
  angle: -30
```

A theme is a set of CSS variables: colours, fonts, page margin, photo gap and row height. Copy
`app/i_mage/site/themes/dark.css` to start your own. Every setting is validated, so a typo or an unsafe
value stops the build with a message instead of shipping a broken site.

**Watermark:** turn it on per gallery (the gallery's settings in the admin, or `watermark: true` in its
`gallery.yaml`). Your logo is repeated in a faint, angled pattern across the whole photo. Each logo is
white or black: fixed, or `auto`, which picks whichever stands out against the photo under it. The mark is
burned into the image files, at full resolution, before the thumbnails, display sizes and zoom tiles are
made from it. Opening an image URL directly does not get around it. HDR is kept. Shares of a watermarked
gallery are watermarked too; downloaded originals are not. The Site tab shows a sample on one of your
photos. The logo must be a PNG or WebP (a transparent background works best); SVG logos only work on the
loading screen. Changing the logo or any setting makes new image files on the next publish, and the old
ones are removed from the bucket.

**Link previews:** pasted links show a card in Messages, Discord, Slack, X and the like. A gallery link
shows its cover photo, title and description; the home page and other pages without a cover show your
loading-screen logo (PNG, WebP or JPEG; preview apps don't show SVG). Every page also gets your logo as the
browser-tab icon and your theme's `--accent` colour, which Discord uses for the embed's stripe. Pictures
need `base_url` (or `S3_PUBLIC_URL`), because preview apps only follow full addresses.

**Viewer:** use arrow keys, swipe or the side buttons to move between photos. Double-click or
double-tap, scroll, pinch, or press `1` to zoom to 100%; `0` fits the photo again. Press `i` for details
and `Esc` to close. Each photo has its own link (`/portfolio/#scotland-0213`). Every pixel is drawn by
an `<img>` (never a canvas), because browsers only render HDR in images.

## Settings

| Variable | Default | |
|---|---|---|
| `LIBRARY_DIR` | `/library` | Galleries. Read-only is fine for the command line; the admin needs read-write. |
| `CONFIG_DIR` | `/config` | `site.yaml`, themes and assets. Read-only is fine for the command line; the admin's Site tab needs read-write. |
| `DATA_DIR` | `/data` | Renditions, the built site and app state. Use a local disk. |
| `RENDITION_WIDTHS` | `400,800,1200,1600,2400,3200` | Width ladder |
| `TILE_SIZE` | `512` | Zoom tile size |
| `JPEG_QUALITY` / `TILE_QUALITY` | `90` / `85` | |
| `RENDER_WORKERS` | `2` | Each 100 MP photo needs about 2 GB of RAM while rendering. |
| `S3_ENDPOINT` | | Where the admin uploads, e.g. `http://192.168.1.10:9000` |
| `S3_BUCKET` / `S3_PREFIX` | / empty | Where the site goes. Give it its own bucket or prefix. |
| `S3_KEY` / `S3_SECRET` | | Credentials with write access to that bucket |
| `S3_REGION` | `us-east-1` | |
| `S3_PUBLIC_URL` | | Where visitors reach the site, when it isn't the S3 address. Example: upload to `http://s3.lan:9000`, publish as `https://photos.example.com`. Used for share links and link previews. `base_url` in `site.yaml` (Site → Address) overrides it. |
| `PUBLISH_WORKERS` | `16` | Parallel uploads (1-64). The admin's Settings → S3 publishing overrides it for jobs it starts. |
| `INBOX_DIR` / `TRASH_DIR` | `<library>/_inbox` / `<library>/_trash` | Admin: new and deleted photos. Same disk as the library, so moves are instant. |
| `INGEST_DIR` | (off) | Admin: a drop folder to watch |
| `ARCHIVE_DIR` | (off) | Where expired galleries are archived. Without it they wait in the Outbox. |
| `SMTP_PASSWORD` | (none) | Password for Settings → Email, if your mail server needs a login (keep it in `.env`) |
| `ADMIN_PORT` / `ADMIN_BIND` | `8090` / `0.0.0.0` | |
| `ADMIN_COOKIE_SECURE` | `false` | `true` when the admin is only reached over HTTPS |
| `ADMIN_TRUST_PROXY` | `false` | `true` behind one reverse proxy (uses its X-Forwarded-For/-Proto) |
| `MAX_UPLOAD_MB` | `2048` | Largest single upload |

Renditions are written to `/data/renditions/<content hash>/` and published under
`r/<content hash>-<settings hash>/`. Published files carry no EXIF, so GPS and serial numbers never leave
the library. File names and folder paths of the originals aren't published either.

## Development

Build the image from a checkout instead of pulling it:

```sh
docker build -f dockerfile -t i-mage:dev .
```

Run the tests:

```sh
python3 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m pytest tests
```

HEIC support comes from `pillow-heif` (in `requirements.txt`). Put a real gain-map JPEG at
`./Scotland_0213.jpg` to run the real-file test. Sample photos are git-ignored.

`scripts/hdrcheck.swift` measures HDR headroom with Core Image (macOS):
`swiftc -O scripts/hdrcheck.swift -o hdrcheck && ./hdrcheck file.jpg`
