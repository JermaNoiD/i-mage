# Configuration

Most settings are in the admin (**Settings**). These are environment variables on the container; keep
secrets (`S3_KEY`, `S3_SECRET`, `SMTP_PASSWORD`) in `.env`.

| Variable | Default | |
|---|---|---|
| `S3_ENDPOINT` | | Where I-Mage uploads, e.g. `http://192.168.1.10:9000` |
| `S3_BUCKET` / `S3_PREFIX` | / empty | Where the site goes. Give it its own bucket or prefix. |
| `S3_KEY` / `S3_SECRET` | | The access key ([permissions](hosting.md#bucket-permissions)) |
| `S3_REGION` | `us-east-1` | |
| `S3_PUBLIC_URL` | | Where visitors open the site, e.g. `https://photos.example.com`. Used for share links and link previews. Settings → Site → Address overrides it. |
| `PUBLISH_WORKERS` | `16` | Parallel uploads (1-64). Settings → S3 publishing overrides it. |
| `LIBRARY_DIR` | `/library` | The galleries. The admin needs it read-write. |
| `CONFIG_DIR` | `/config` | `site.yaml`, themes and assets. Settings → Site needs it read-write. |
| `DATA_DIR` | `/data` | Image sizes, the built site, accounts and share keys. Use a local disk. |
| `INBOX_DIR` / `TRASH_DIR` | `<library>/_inbox` / `<library>/_trash` | New and deleted photos. Keep them on the library's disk, so moves are instant. |
| `INGEST_DIR` | (off) | A folder to watch for new photos |
| `SKIP_NAMES` | | Extra folder and file names to ignore, comma-separated (`Previews, *.tmp`). The admin's Settings → Also skip sets it for the jobs it runs. |
| `ARCHIVE_DIR` | (off) | Where expired galleries are archived. Without it they wait in the Outbox. |
| `SMTP_PASSWORD` | | For Settings → Email, if the mail server needs a login |
| `RENDER_WORKERS` | `2` | Photos rendered at once. Each 100 MP photo needs about 2 GB of RAM. |
| `RENDITION_WIDTHS` | `400,800,1200,1600,2400,3200` | Image widths for the grid and viewer |
| `TILE_SIZE` | `512` | Zoom tile size |
| `JPEG_QUALITY` / `TILE_QUALITY` | `90` / `85` | |
| `ADMIN_PORT` / `ADMIN_BIND` | `8090` / `0.0.0.0` | |
| `ADMIN_COOKIE_SECURE` | `false` | `true` when the admin is only reached over HTTPS |
| `ADMIN_TRUST_PROXY` | `false` | `true` behind one reverse proxy (uses its X-Forwarded-For/-Proto) |
| `MAX_UPLOAD_MB` | `2048` | Largest single upload |

Image sizes are kept in `/data/renditions/<content hash>/` and published under
`r/<content hash>-<settings hash>/`, so changing a setting (a watermark, say) publishes new files and
removes the old ones.
