# Command line

Everything the admin does is also a command, for scripts and cron. With the sample Compose file:
`docker compose run --rm i-mage <command>`. With a running admin container:
`docker exec i-mage-admin python -m i_mage <command>`.

## Site

```sh
scan                     # galleries, visibility, photo counts
inspect /library/portfolio/Scotland_0213.jpg   # a photo's HDR gain map
render                   # image sizes and zoom tiles for every photo (only new or changed ones)
build                    # the public site into /data/site
serve                    # preview the built site on port 8080
setup-bucket             # once: create the bucket, allow anonymous reads (never listing)
publish --dry-run        # what would change in the bucket
publish
```

`build` and `publish` render whatever is missing first. `publish` uploads only what changed and deletes
what the site no longer holds, so a gallery made private disappears on the next publish. It refuses to
delete from a folder or bucket that doesn't carry I-Mage's `.i-mage-site` marker, so a wrong
`S3_BUCKET` can't wipe another bucket. The site never touches `shares/`, which belongs to the shares.

Run `publish` on a schedule (for example daily from cron) so expired shares are removed on time:

```
0 4 * * *  cd /srv/i-mage && docker compose run --rm i-mage publish
```

## Shares

```sh
share create clients/smith-wedding                 # prints the link
share create clients/smith-wedding --password --expires 2027-01-31 --downloads no   # needs -it for the password prompt
share list                                         # --all includes expired and revoked
share link <id>                                    # the link again
share update <id> --expires 14d                    # also --downloads, --password, --no-password, --title, --gallery, --[no-]preview
share revoke <id>                                  # deleted from the bucket right away
```

`SHARE_PASSWORD` sets the password without a prompt.

## Archive

```sh
archive <gallery> [--format zip]     # also folder (the default) or tar
archives                             # what's in ARCHIVE_DIR
restore <id>
```

## Accounts

```sh
user list
user reset-password <name>           # needs -it; signs out their sessions
```
