# Serving the public site

**Publish** uploads the site to the bucket. Visitors open it at `S3_PUBLIC_URL`, or at Settings → Site →
Address (`base_url` in `site.yaml`), which wins. Whatever answers at that address must do two things:

1. **Serve the bucket's files with anonymous GET.** `setup-bucket` sets that bucket policy; listing stays
   off.
2. **Answer a folder address with its `index.html`**: `/portfolio/` → `/portfolio/index.html`. S3 servers
   don't do this themselves (RustFS and MinIO don't serve S3 "website" settings), so without it the home
   page loads but gallery links fail.

Any reverse proxy can do both. For Traefik, [`deploy/traefik-photos-file.yml`](../deploy/traefik-photos-file.yml)
is a ready-made route for its file provider. It also allows only GET and HEAD, shows the site's own 404
page, adds a strict Content Security Policy and strips the S3 headers. Point it at the S3 server directly
(for example `http://rustfs:9000`), never at the public S3 host name: Traefik would send the request back
to itself as the photos address and loop until it falls over.

The [all-in-one stack](install.md#all-in-one-stack) has the same route built in, with HTTPS.

## Bucket permissions

Two sets of permissions matter: what I-Mage's access key may do, and what anonymous visitors may do.

### I-Mage's access key

`S3_KEY` / `S3_SECRET` need only these, on I-Mage's own bucket:

| Permission | On | Used for |
| --- | --- | --- |
| `s3:ListBucket` | the bucket | Publish compares the bucket with the site, so only changed files are uploaded |
| `s3:PutObject` | its objects | Uploading pages, photos, zoom tiles and encrypted shares |
| `s3:DeleteObject` | its objects | Removing what was unpublished, made private, revoked or expired |
| `s3:GetBucketPolicy`, `s3:PutBucketPolicy` | the bucket | `setup-bucket` only |
| `s3:CreateBucket` | the bucket | `setup-bucket` only, if the bucket doesn't exist yet |

It never reads objects back, uses no ACLs and touches no other bucket. A policy for the key (RustFS,
MinIO and AWS IAM all take this form), with the bucket called `photos`:

```json
{
  "Version": "2012-10-17",
  "Statement": [
    { "Effect": "Allow", "Action": ["s3:ListBucket", "s3:GetBucketPolicy", "s3:PutBucketPolicy", "s3:CreateBucket"],
      "Resource": ["arn:aws:s3:::photos"] },
    { "Effect": "Allow", "Action": ["s3:PutObject", "s3:DeleteObject"],
      "Resource": ["arn:aws:s3:::photos/*"] }
  ]
}
```

If you set the bucket policy yourself instead of running `setup-bucket`, the first statement only needs
`s3:ListBucket`. With `S3_PREFIX`, use `photos/<prefix>/*` in the second statement.

### Anonymous visitors

Visitors may read single files and nothing else. This is the bucket policy `setup-bucket` writes (it
keeps any other statements already there):

```json
{
  "Version": "2012-10-17",
  "Statement": [
    { "Sid": "IMagePublicRead", "Effect": "Allow", "Principal": { "AWS": ["*"] },
      "Action": ["s3:GetObject"], "Resource": ["arn:aws:s3:::photos/*"] }
  ]
}
```

**Never allow anonymous `s3:ListBucket`.** Visitors could then list every object, including the encrypted
files of private shares and galleries that aren't linked anywhere. `setup-bucket` warns if an existing
policy allows it. On AWS, the bucket's Block Public Access settings must allow a public bucket policy.

## What is published

Only public and unlisted galleries, their pages, and the encrypted files of active shares. Published
image files carry no EXIF, so GPS positions and serial numbers never leave the library, and the original
file names and folder paths aren't published either. Originals are never published, except encrypted in
a share that allows downloads.

Publish only deletes from a bucket or prefix that carries I-Mage's `.i-mage-site` marker, so a wrong
`S3_BUCKET` can't wipe another bucket.
