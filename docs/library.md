# Library and photo formats

## Library layout

The library is plain folders. Every folder of photos is a gallery, with an optional `gallery.yaml`:

```
library/
  portfolio/
    gallery.yaml
    Scotland_0213.jpg
  clients/smith-wedding/
    gallery.yaml
    ...
  _inbox/       the admin's Inbox (never published)
  _trash/       deleted photos until the trash is emptied
```

System clutter is skipped everywhere (the library, the Inbox and the ingest folder): folders whose name
starts with `.` `@` `#` `$` or `~` (NAS thumbnail caches like Synology's `@eaDir` or QNAP's `.@__thumb`,
recycle bins, snapshots), hidden files (macOS `._` copies, `.DS_Store`) and `Thumbs.db`. Folders starting
with `_` are the admin's own (`_inbox`, `_trash`). Anything else you want ignored: Settings → Inbox and
ingest → **Also skip**. Photo titles and captions
come from the photo's own metadata (`dc:title` and `dc:description`, as written by Lightroom, Capture One
and similar apps). The admin edits `gallery.yaml` for you; by hand, every setting is optional:

```yaml
title: Smith Wedding
description: June 2026, Edinburgh
visibility: private      # public | unlisted | private (the default, so a new folder never goes public by accident)
downloads: default       # default | yes | no: whether clients may download originals
sort: name               # name | taken | manual
order: [first.jpg, second.jpg]   # with sort: manual
cover: first.jpg
theme: ''                # a theme name (default: the site's theme)
watermark: false         # burn the site's watermark into this gallery's photos
```

## Visibility

- **public**: on the site and listed on its home page.
- **unlisted**: on the site, but only people with the gallery's address find it. It is left off the home
  page and asks search engines not to index it.
- **private**: not on the site; only reachable through [client shares](shares.md).

Switching between public and unlisted only changes pages. Switching to or from private uploads or deletes
the gallery's image files, because a private gallery must not stay in the bucket.

## Photo formats

| Format | Extensions | |
|---|---|---|
| JPEG | `.jpg` `.jpeg` | The main format. HDR gain maps (Phocus, Lightroom, Ultra HDR) are kept at every size. |
| HEIC / HEIF | `.heic` `.heif` `.hif` | Published in SDR |
| AVIF | `.avif` | Published in SDR |
| PNG, WebP | `.png` `.webp` | Published in SDR. Transparency becomes white. |
| TIFF | `.tif` `.tiff` | Published in SDR (8-bit; 16-bit files are reduced) |

Every format is published as JPEGs that keep the original's colour profile and orientation. Originals stay
as they are: a share that allows downloads hands out the exact file you uploaded. A file's contents must
match its extension, so a renamed or unsupported file is refused with a message.

Raw camera files (3FR, CR3, DNG, …) are not supported; export JPEGs from your editor instead.
