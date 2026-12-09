# Development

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

```sh
swiftc -O scripts/hdrcheck.swift -o hdrcheck && ./hdrcheck file.jpg
```

The code is in `app/i_mage/`: the library and image pipeline (`library.py`, `gainmap.py`,
`renditions.py`), the site builder (`site_builder.py`, `site/`), publishing (`publish.py`), shares
(`shares.py`, `sharecrypto.py`) and the web admin (`admin/`).
