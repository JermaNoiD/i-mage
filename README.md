# I-Mage

Self-hosted photo gallery that keeps HDR. You manage your photos in a private web admin on your own
network, and I-Mage publishes a fast public gallery site, plus end-to-end encrypted client shares, to an
S3 bucket.

- **HDR at every size.** HDR JPEGs carry a hidden **gain map** that tells HDR screens how bright each area
  should be. Most gallery tools throw it away when they resize, so their thumbnails come out flat. I-Mage
  resizes the photo and its gain map together.
- **Big photos stay sharp.** Each photo is also cut into zoom tiles, so even a 100 MP photo opens quickly
  and zooms to 100% on a phone.
- **No server on the internet.** The public site is plain static files in your bucket.
- **Private client galleries.** Shares are encrypted in your browser before they're uploaded. The key is
  in the link itself and never reaches the bucket.

JPEG is the main format; HEIC, AVIF, PNG, WebP and TIFF are accepted and published in SDR. Raw files are
not supported.

![A gallery on the public site](docs/images/site-gallery.jpg)

![The photo viewer with camera details](docs/images/site-viewer.jpg)

## How it works

```mermaid
flowchart LR
  subgraph lan [Your network: private]
    you([You]) --> admin[I-Mage admin :8090]
    admin --- lib[(Photo library<br>folders on disk)]
  end
  admin -- Publish --> bucket[(S3 bucket<br>static site + encrypted shares)]
  subgraph net [The internet: public]
    proxy[Web server or reverse proxy] --> bucket
    visitors([Visitors and clients]) --> proxy
  end
```

1. **The admin is private.** It runs on your network and is never port-forwarded. Photos come in by
   upload or through a watched folder, land in the **Inbox**, and you sort them into galleries, which are
   just folders in your library.
2. **Nothing goes public until you Publish.** Edits, new galleries and site settings stay local. A dot on
   **Publish** means there are changes that aren't live yet. Settings → Site has a **Preview** of the real
   site before you publish.
3. **Publish updates the bucket.** It renders the image sizes and zoom tiles that are missing, uploads
   only what changed, and deletes what is no longer on the site: a gallery made private disappears from
   the bucket.
4. **Visitors only ever reach the bucket**, through a web server or reverse proxy in front of it. Public
   and unlisted galleries are pages there; private galleries are only reachable through their encrypted
   share links.

![The admin's Inbox: a folder from the ingest folder offered as a gallery, and two photos selected](docs/images/admin-inbox.jpg)

## Get started

You need Docker and an S3 bucket (RustFS, MinIO, AWS S3 or similar) with an access key for I-Mage. The
image is **`ghcr.io/jermanoid/i-mage`**, for amd64 and arm64.

### Docker Compose

```sh
mkdir i-mage && cd i-mage
curl -fsSLo docker-compose.yml https://raw.githubusercontent.com/JermaNoiD/i-mage/main/deploy/docker-compose-sample.yml
curl -fsSLo .env https://raw.githubusercontent.com/JermaNoiD/i-mage/main/deploy/.env.sample
# .env: S3_KEY and S3_SECRET
# docker-compose.yml: S3_ENDPOINT, S3_BUCKET, S3_PUBLIC_URL and the /path/to/... folders
docker compose up -d
docker compose run --rm i-mage setup-bucket       # once: allows anonymous reads of the bucket (never listing)
docker compose logs i-mage-admin                  # the first-time setup code
```

### Docker run

```sh
docker run -d --name i-mage-admin --restart unless-stopped -p 8090:8090 \
  -v /photos/library:/library -v /photos/ingest:/ingest -v /photos/i-mage-config:/config -v i-mage-data:/data \
  -e INGEST_DIR=/ingest -e S3_ENDPOINT=http://192.168.1.10:9000 -e S3_BUCKET=photos \
  -e S3_PUBLIC_URL=https://photos.example.com --env-file .env \
  ghcr.io/jermanoid/i-mage:latest admin
docker exec i-mage-admin python -m i_mage setup-bucket   # once
docker logs i-mage-admin                                  # the first-time setup code
```

`.env` holds `S3_KEY` and `S3_SECRET` (see [`deploy/.env.sample`](deploy/.env.sample)). The container runs
as uid 1000 unless you set another user; it must be able to write to the library, config and data folders.

### Then

1. Open `http://<server>:8090`, enter the setup code from the log and create your account.
2. Put a web server or reverse proxy in front of the bucket at `S3_PUBLIC_URL`. It has to answer folder
   addresses with their `index.html`; see [Serving the public site](docs/hosting.md).
3. Upload photos, make a gallery public and press **Publish**.

No S3 server yet? [`deploy/docker-compose-stack.yml`](docs/install.md#all-in-one-stack) runs I-Mage with
RustFS and Traefik, with HTTPS from Let's Encrypt, in one file.

## Documentation

- [Installation](docs/install.md): every install option, the all-in-one stack, upgrading
- [Serving the public site](docs/hosting.md): the proxy in front of the bucket, bucket permissions
- [Web admin](docs/admin.md): Inbox, ingest folder, galleries, tags, publishing, Outbox and archive
- [Client shares](docs/shares.md): encryption, passwords, expiry, downloads, email
- [The public site](docs/site.md): themes, loading screen, watermark, link previews, the viewer
- [Library and photo formats](docs/library.md): folders, `gallery.yaml`, visibility, formats
- [Command line](docs/cli.md): everything the admin does, for scripts and cron
- [Configuration](docs/configuration.md): environment variables
- [Development](docs/development.md): building and testing

<sub>Photos in the screenshots are from [Unsplash](https://unsplash.com/license).</sub>
