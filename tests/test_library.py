import json
import os

import pytest

from i_mage.cli import main
from i_mage.library import GallerySettings, Library, LibraryError, slugify


def test_discovers_galleries_and_defaults_to_private(library):
    gs = {g.rel: g for g in Library(str(library)).galleries()}
    assert set(gs) == {'portfolio', 'clients/smith'}  # @eaDir skipped
    assert gs['portfolio'].public and gs['portfolio'].title == 'Portfolio'
    smith = gs['clients/smith']
    assert not smith.public and smith.title == 'smith' and smith.slug == 'clients/smith'
    assert [p.name for p in gs['portfolio'].photos] == ['a_sdr.jpg', 'b_hdr.jpg']
    assert gs['portfolio'].cover.name == 'a_sdr.jpg'


def _settings(tmp_path, text):
    p = tmp_path / 'gallery.yaml'
    p.write_text(text)
    return GallerySettings.load(str(p))


def test_settings_validation(tmp_path):
    s = _settings(tmp_path, 'visibility: Public\ndownloads: yes\nsort: manual\norder: [b.jpg, a.jpg]\ncover: b.jpg\n')
    assert s.visibility == 'public' and s.downloads == 'yes' and s.order == ('b.jpg', 'a.jpg')
    assert _settings(tmp_path, 'downloads: no\n').downloads == 'no'
    assert _settings(tmp_path, '').visibility == 'private'
    for bad, msg in [('visibilty: public\n', 'unknown setting'), ('visibility: secret\n', 'visibility must be'),
                     ('sort: random\n', 'sort must be'), ('order: b.jpg\n', 'order must be a list'),
                     ('- a\n- b\n', 'key: value'), ('title: [unclosed\n', 'not valid YAML')]:
        with pytest.raises(LibraryError, match=msg):
            _settings(tmp_path, bad)


def test_manual_order_and_cover(library):
    (library / 'portfolio' / 'gallery.yaml').write_text('visibility: public\nsort: manual\norder: [b_hdr.jpg]\ncover: b_hdr.jpg\n')
    g = Library(str(library)).gallery('portfolio')
    assert [p.name for p in g.photos] == ['b_hdr.jpg', 'a_sdr.jpg'] and g.cover.name == 'b_hdr.jpg'


def test_slug_collisions_are_errors(library):
    (library / 'clients' / 'smith!').mkdir()  # differs only in punctuation, so works on case-insensitive disks too
    (library / 'clients' / 'smith!' / 'x.jpg').write_bytes(b'x')
    with pytest.raises(LibraryError, match='both become'):
        Library(str(library)).galleries()
    assert slugify('Smith & Jones Wedding – 2026') == 'smith-jones-wedding-2026'


def test_missing_library(tmp_path):
    with pytest.raises(LibraryError, match='does not exist'):
        Library(str(tmp_path / 'nope')).galleries()


def test_cli_scan_inspect_render(library, tmp_path, monkeypatch, capsys):
    monkeypatch.setenv('LIBRARY_DIR', str(library))
    monkeypatch.setenv('DATA_DIR', str(tmp_path / 'data'))
    monkeypatch.setenv('RENDITION_WIDTHS', '400,800')
    monkeypatch.setenv('TILE_SIZE', '256')
    assert main(['scan']) == 0
    out = capsys.readouterr().out
    assert 'portfolio' in out and 'public' in out and 'clients/smith' in out and '2 galleries, 3 photos' in out

    assert main(['inspect', str(library / 'portfolio' / 'b_hdr.jpg'), str(library / 'portfolio' / 'a_sdr.jpg')]) == 0
    out = capsys.readouterr().out
    assert 'HDR gain map (ISO 21496-1, Ultra HDR XMP), headroom 3 stops' in out and 'SDR (no gain map)' in out

    assert main(['render', '--workers', '1']) == 0
    out = capsys.readouterr().out
    assert '3 rendered, 0 up to date, 0 failed' in out
    assert main(['render', 'portfolio', '--workers', '1']) == 0
    assert '0 rendered, 2 up to date' in capsys.readouterr().out
    manifests = [json.load(open(os.path.join(tmp_path, 'data', 'renditions', k, 'manifest.json')))
                 for k in os.listdir(tmp_path / 'data' / 'renditions')]
    assert sorted(m['hdr'] for m in manifests) == [False, True, True]


def test_cli_bad_config_and_bad_file(library, tmp_path, monkeypatch, capsys):
    monkeypatch.setenv('LIBRARY_DIR', str(library))
    monkeypatch.setenv('DATA_DIR', str(tmp_path / 'data'))
    monkeypatch.setenv('TILE_SIZE', 'big')
    assert main(['scan']) == 2
    assert 'TILE_SIZE must be a whole number' in capsys.readouterr().err
    monkeypatch.setenv('TILE_SIZE', '256')
    (library / 'portfolio' / 'broken.jpg').write_bytes(b'nope')
    assert main(['render', '--workers', '1', '--no-tiles']) == 1
    assert 'FAILED' in capsys.readouterr().out
