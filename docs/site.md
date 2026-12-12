# The public site

The site is built from your public and unlisted galleries: a home page, one page per gallery with a
justified photo grid, and a full-screen viewer with deep zoom. Everything about it is set in the admin
under **Settings → Site**, and stored in the config folder:

```
config/
  site.yaml
  custom.css            # optional, loaded after the theme
  themes/<name>/theme.css
  assets/               # logo, watermark, font files
```

**Preview** builds the real site with the saved settings and opens it inside the admin before anything is
published; saving rebuilds it. A save is checked like a build, so a bad colour or a missing file is
refused with a message. The previous `site.yaml` is kept as `site.yaml.bak`.

## site.yaml

You can also edit it by hand. Every setting is optional:

```yaml
title: Jermanoid Photography
description: Landscapes and travel
base_url: https://photos.example.com   # the site's address, for share links and link previews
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

Comments in a hand-written `site.yaml` are not kept when the admin saves it.

## Themes

A theme is a set of CSS variables: colours, fonts, page margin, photo gap and row height. Copy
`app/i_mage/site/themes/dark.css` to `config/themes/<name>/theme.css` to start your own. Every value is
validated, so a typo or an unsafe value stops the build with a message instead of shipping a broken
site.

## Watermark

Turn it on per gallery. Your logo is repeated in a faint, angled pattern across the whole photo, white or
black (`auto` picks whichever stands out against the photo under it). It is burned into the image files
at full resolution, before every size and zoom tile is made from them, so opening an image address
directly doesn't get around it. HDR is kept. Shares of a watermarked gallery are watermarked too;
downloaded originals are not. The logo must be a PNG or WebP (a transparent background works best).

## Link previews

Pasted links show a card in Messages, Discord, Slack, X and the like. A gallery link shows its cover
photo, title and description; other pages show your loading-screen logo (PNG, WebP or JPEG; preview apps
don't show SVG). Every page also gets your logo as the browser-tab icon and your theme's `--accent` colour
(Discord's embed stripe). Pictures need the site's address set (`base_url` or `S3_PUBLIC_URL`), because
preview apps only follow full addresses.

## The viewer

Arrow keys, swipe or the side buttons move between photos. Click, double-tap, scroll, pinch or press `1`
to zoom; `0` fits the photo again. Once zoomed in, drag (one finger on a phone, two-finger scroll on a
trackpad) to look around; a mouse wheel zooms. `i` shows
details and `Esc` closes. Each photo has its own address
(`/portfolio/#scotland-0213`).

## Why tiles

Besides a few whole-photo sizes for the grid and the viewer, every photo is cut into 512-pixel tiles at
several zoom levels (a deep-zoom pyramid, like map apps use). The viewer fetches only the tiles on screen:

- A 100 MP photo is hundreds of megabytes once a browser decodes it, and phones quietly show a blurry,
  downscaled copy instead. A screen full of tiles is only a few megapixels at any zoom.
- Zooming to 100% downloads just the part you're looking at, so it starts fast on any connection.
- Every tile is its own gain-map JPEG, so HDR holds at every zoom level.
- Tiles never change once written, so browsers and caches keep them, and republishing uploads only what
  changed.

Every pixel is drawn by a plain `<img>`, never a canvas, because browsers only render HDR in images.
