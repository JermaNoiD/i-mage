# Client shares

A share is a private link to one gallery, for a client. Create it from the gallery's **Share** button in
the admin, or with `share create` on the [command line](cli.md). The link looks like
`https://photos.example.com/shares/<id>/#k=<key>`.

## Encryption

Everything is encrypted (AES-256-GCM) before it is uploaded: the photos, the zoom tiles, the originals,
and even the title, captions, camera details and file names. The key is the part after `#`. Browsers never
send that part to a server, so the bucket, any proxy and their logs never see it. The client's browser
decrypts everything locally, and the photos still show in HDR.

Share keys live in `/data/shares/` (mode 600). Back that folder up and keep it private.

## Options

- **Password** (optional): the link alone no longer opens the gallery. The link and the password are
  both needed, so a leaked link can't be brute-forced on its own.
- **Expiry** (`30d`, `6w`, `2027-01-31` or never; the default is in Settings → Site): when a share expires
  or is revoked, its files are deleted from the bucket. Only a small generic page stays, telling the
  client the gallery has ended.
- **Downloads**: whether the client may download originals. The share's setting wins, then the
  gallery's, then the site default. When downloads are off, the originals aren't uploaded at all.
- **Link preview**: by default a share link shows a "Private gallery" card with your site name and logo,
  and nothing about the gallery: preview apps never get the key. Turn on **Show the title and cover in
  link previews** to show those instead. They are then published unencrypted, so anyone with the link,
  even without the key, can see them. They're removed when the share ends.

Shares are live: add photos to the gallery and publish, and the share shows them. The link stays the
same.

## Downloads for the client

With downloads on, the client can download one photo from the viewer, **Download all**, or **Select**
photos and download those.

- **Several photos come as one zip**, decrypted in the client's browser. Chrome and Edge write it straight
  to a file the client picks; Brave, Safari and Firefox build it first and then save it as one download.
- **On phones** the photos go to the share sheet instead (Save to Photos, Save to Files, AirDrop…), up to
  20 photos or 300 MB at a time.

## Email

Fill in Settings → Email (your SMTP server; a local relay needs only the server and a From address), and
every share gets an **Email** button. Each recipient gets their own email with the link and an optional
note. **A share's password is never emailed**: send it another way. If the mail server needs a login, put
its password in `.env` as `SMTP_PASSWORD`; the admin never stores it.

## Limits

Anyone who has the link can pass it on, like any delivery link. Use a password or a short expiry for
sensitive work. Anything a client has already downloaded stays with them.
