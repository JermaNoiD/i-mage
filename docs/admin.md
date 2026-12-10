# Web admin

The admin is where you bring photos in, sort them into galleries, share them and publish. It runs on port
8090 on your own network. **Don't port-forward it**: the public site is the bucket, and the admin never
needs to be reachable from outside.

Nothing you do here is public until you press **Publish** (see [How it works](../README.md#how-it-works)).

## Inbox

New photos land in the **Inbox** first (`_inbox/` inside the library; the gallery scan skips it, so the
Inbox is never published). Photos already in the library are recognised by their content and skipped.

- **Upload**: drag photos onto the page, or use **Upload photos**.
- **Select**: click a photo's circle, shift-click for a range, ⌘/Ctrl-A or **Select all** for everything
  shown, or press and hold on a phone. Then move the selection into a gallery, share it, tag it or delete
  it.
- **Quick share**: select photos and press **Share…**. They go into a new private gallery (by default
  `shared/<name>`) and you get its share link straight away.
- **Trash**: deleted photos go to `_trash/` in the library until you empty it from the Inbox page.

## Ingest folder

Set `INGEST_DIR` and the admin checks that folder every 30 seconds (Settings → Inbox and ingest). A file
is only taken once it has stopped changing, so a copy in progress is never picked up half-written. Photos
are moved into the Inbox, or copied if you prefer. Anything that isn't a supported photo is left where it
is, and so is system clutter (NAS thumbnail caches, `._` files, recycle bins; see
[Library](library.md#library-layout)).

**A folder of photos** (`ingest/Smith Wedding/…`) comes in as one Inbox group named after it, with its
subfolders kept. **Open folder** shows its photos grouped by the folder they're in.

**Make galleries…** (on the folder, on any subfolder, or on any other Inbox group) opens a dialog that
says which photos it will use: the ones you've selected, or else all of them. When those come from more
than one folder, choose:

- **One gallery per folder**: one row per folder, named after it. Edit the names, or untick a folder to
  leave it in the Inbox.
- **All in one gallery**, under one name.

Each gallery made is a gallery of its own (a name that's taken gets `-2`). When several folders are
waiting, a bar above them opens the same dialog for all of them at once.

## Tags, filters and sorting

On the Inbox and gallery pages, every photo is tagged automatically from what's already in it: camera,
lens, year, month, shape (landscape, portrait, square, panorama), HDR or SDR, and file format. You can add
**your own tags** too: select photos and press **Tags…**, or open a photo and press **Add tags**.

Type in the filter box to find a tag (fuzzy: "x2d" finds "Hasselblad X2D II 100C") and press Enter to
apply it. Tags of the same kind widen the filter (camera A or camera B); different kinds narrow it (and
taken in 2026). **Select all** and the selection actions only touch the photos the filter shows, so
"filter by camera, Select all, Move" files exactly those. Sort by date, name, camera, lens, focal length or
size.

Tags only exist in the admin (your own are kept in `/data/admin/tags.json`, by photo content, so they
follow a photo through moves and renames). They are never written into your files or shown on the site.

## Galleries

A gallery is a folder in the library. Create one, then set its title, description, visibility (public,
unlisted or private, see [Library](library.md#visibility)), sort order, cover, original downloads and
watermark. Drag photos to reorder them. **Copy links** copies the selected photos' own addresses on the
site, for public and unlisted galleries. **Download zip** downloads the originals. Removing a gallery
sends its photos back to the Inbox; nothing is deleted.

## Shares

Create a share from a gallery, copy or email its link, change its expiry, downloads or password, and
revoke it. Changes are uploaded right away. See [Client shares](shares.md).

## Publish

One button renders new photos and uploads the site and the shares. It uploads only what changed and
deletes what is no longer on the site. A dot on **Publish** means there are changes that aren't live yet.

While it runs, a map shows one block per photo or page, grouped by gallery and share: blue for new,
amber for updated, red for removed. Blocks fill in as they are uploaded, and removed ones shrink away once
deleted; hover a block for the photo's name. **Check changes** draws the same map without changing
anything. **History** lists earlier jobs with what each one changed. The full log is under **Log**.

Run `publish` on a schedule as well (for example daily from cron, see [Command line](cli.md)), so expired
shares are removed from the bucket on time.

## Outbox and archive

A private gallery **expires** when its last share ends; any gallery can also be given an **archive
date**. After a **grace period** (7 days by default) it is due. Then, as set in Settings → Expired
galleries (each gallery can override it), it either waits in the **Outbox** or is **archived
automatically** into `ARCHIVE_DIR`.

In the Outbox you can archive it (as a folder, a .zip or a .tar), download it as a zip, send its photos
back to the Inbox, keep it for another grace period, or delete it for good (type its name to confirm).
Archiving ends its shares, moves its files to `ARCHIVE_DIR/<year>/<gallery>` and removes it from the
bucket on the next publish. The files only leave the library after the archive has been checked.
**Restore** puts a gallery back with its settings; its old shares stay ended.

## Settings

- **General**: branding (the admin's own name and logo; the logo is also the browser-tab icon), Inbox and
  ingest, S3 publishing (parallel uploads), expired galleries, email, and accounts.
- **Site**: everything about the public site, with a **Preview** of the real site; see
  [The public site](site.md).

## Security

Passwords are hashed (scrypt). Sessions are a signed HttpOnly cookie, every change needs a CSRF token, and
failed sign-ins are throttled. The admin's own pages show small HDR previews, stored in `/data/previews/`.
`/data/admin` and `/data/shares` hold the accounts and share keys: keep `/data` private and backed up.
