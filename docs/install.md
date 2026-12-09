# Installation

The image is **`ghcr.io/jermanoid/i-mage`**, for amd64 and arm64. Tags: `latest`, each version (e.g.
`0.6.2`) and each git commit. One image does everything: `admin` runs the web admin, and any other command
(`publish`, `share`, `setup-bucket` …) runs once and exits.

What every install needs:

- **An S3 bucket** and an access key for it. See [bucket permissions](hosting.md#bucket-permissions) for
  exactly what the key needs.
- **Folders**: the photo library (read-write: the admin moves photos and writes `gallery.yaml`), a config
  folder (read-write: Settings → Site writes `site.yaml`, logos and fonts) and a data folder on a local
  disk (renditions, the built site, accounts and share keys). Optional: an ingest folder to watch and an
  archive folder for expired galleries.
- **A user that can write to them.** The container runs as uid 1000 unless you set another `user:`.
- **Something serving the bucket to visitors**: see [Serving the public site](hosting.md).

## With your own S3 server

### Docker Compose

```sh
mkdir i-mage && cd i-mage
curl -fsSLo docker-compose.yml https://raw.githubusercontent.com/JermaNoiD/i-mage/main/deploy/docker-compose-sample.yml
curl -fsSLo .env https://raw.githubusercontent.com/JermaNoiD/i-mage/main/deploy/.env.sample
```

1. In `.env`, fill in `S3_KEY` and `S3_SECRET`. Never commit `.env`.
2. In `docker-compose.yml`, set `S3_ENDPOINT` (where I-Mage uploads), `S3_BUCKET`, `S3_PUBLIC_URL` (where
   visitors open the site), the `user:` and the `/path/to/...` folders.
3. Start it and set up the bucket once:

```sh
docker compose up -d
docker compose run --rm i-mage setup-bucket
docker compose logs i-mage-admin        # the first-time setup code
```

The file has two services: `i-mage-admin` (the web admin, port 8090) and `i-mage`, the same image for
one-off commands: `docker compose run --rm i-mage <command>` (see [Command line](cli.md)).

### Docker run

```sh
docker run -d --name i-mage-admin --restart unless-stopped -p 8090:8090 \
  -v /photos/library:/library -v /photos/ingest:/ingest -v /photos/archive:/archive \
  -v /photos/i-mage-config:/config -v i-mage-data:/data \
  -e INGEST_DIR=/ingest -e ARCHIVE_DIR=/archive \
  -e S3_ENDPOINT=http://192.168.1.10:9000 -e S3_BUCKET=photos -e S3_PUBLIC_URL=https://photos.example.com \
  --env-file .env \
  ghcr.io/jermanoid/i-mage:latest admin
docker exec i-mage-admin python -m i_mage setup-bucket   # once
docker logs i-mage-admin                                  # the first-time setup code
```

`.env` holds `S3_KEY` and `S3_SECRET` (see [`deploy/.env.sample`](../deploy/.env.sample)). Other
commands run in the same container (`docker exec i-mage-admin python -m i_mage publish`) or in a
throwaway one with the same volumes and settings.

## All-in-one stack

No S3 server yet? [`deploy/docker-compose-stack.yml`](../deploy/docker-compose-stack.yml) runs I-Mage
together with **RustFS** (the bucket) and **Traefik** (serving the public site), already wired together.
Traefik gets a certificate from Let's Encrypt, so the site is on HTTPS from the start; plain HTTP only
redirects to it.

Before you start, point a host name such as `photos.example.com` at the server, and make ports **80 and
443** reachable from the internet (forward them on your router). Let's Encrypt checks the name over port
80 before it issues the certificate.

```sh
mkdir i-mage && cd i-mage
curl -fsSLo docker-compose.yml https://raw.githubusercontent.com/JermaNoiD/i-mage/main/deploy/docker-compose-stack.yml
curl -fsSLo .env https://raw.githubusercontent.com/JermaNoiD/i-mage/main/deploy/.env.sample
# .env: S3_KEY and S3_SECRET (they also become RustFS's admin login), PHOTOS_HOST, optionally ACME_EMAIL
mkdir -p library ingest archive config
docker compose up -d
docker compose run --rm i-mage setup-bucket       # once
docker compose logs i-mage-admin                  # the first-time setup code
```

- The site is at `https://<PHOTOS_HOST>`. The admin is at `http://<server>:8090` and the RustFS console at
  `http://<server>:9001/rustfs/console/`. Keep both of those on your network: forward only 80 and 443.
- Until the certificate is issued (usually under a minute), browsers see Traefik's own certificate and
  warn. If it never arrives, `docker compose logs traefik` says why: most often the name doesn't point at
  the server yet, or port 80 isn't reachable from outside.
- RustFS's S3 API is only reachable inside the stack.

## First run

The admin prints a one-time **setup code** in its log (also in `/data/admin/setup-code`). Open
`http://<server>:8090`, enter the code and create your account. The code means nobody else on your network
can claim the admin before you do.

Forgot your password? `docker exec -it i-mage-admin python -m i_mage user reset-password <name>`.

## Upgrading

Pull the new image, then recreate the container. Recreating alone reuses the image already on the server.

```sh
docker compose pull && docker compose up -d
```

Then press **Publish** once, so the public site and the share pages get the new version's pages and
scripts.

## The admin behind HTTPS

The admin is meant for your own network, over plain HTTP on port 8090. If you put it behind a reverse
proxy with HTTPS (still not reachable from the internet), set `ADMIN_COOKIE_SECURE=true`, and
`ADMIN_TRUST_PROXY=true` so it sees the real client address. See [Configuration](configuration.md).
