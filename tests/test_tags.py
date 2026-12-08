"""Automatic admin tags."""
from i_mage.tags import auto_tags, camera_name, orientation
from test_admin import Api, api, app, cfg, csrf, services, setup_account  # noqa: F401


def test_camera_names():
    assert camera_name('Hasselblad', 'X2D II 100C') == 'Hasselblad X2D II 100C'
    assert camera_name('NIKON CORPORATION', 'NIKON Z 8') == 'NIKON Z 8'
    assert camera_name('Canon', 'Canon EOS R5') == 'Canon EOS R5'
    assert camera_name('FUJIFILM', 'X-T5') == 'FUJIFILM X-T5'
    assert camera_name('OLYMPUS IMAGING CORP.', 'E-M1') == 'OLYMPUS E-M1'
    assert camera_name('Apple', '') == 'Apple' and camera_name('', 'X100V') == 'X100V' and camera_name('', '') == ''


def test_orientation():
    assert orientation(6000, 4000) == 'landscape'
    assert orientation(4000, 6000) == 'portrait'
    assert orientation(4000, 4050) == 'square'
    assert orientation(12000, 4000) == 'panorama' and orientation(0, 10) == ''


def test_auto_tags_from_preview_info():
    info = {'ready': True, 'hdr': True, 'w': 11656, 'h': 8742,
            'exif': {'make': 'Hasselblad', 'model': 'X2D II 100C', 'lens': 'XCD 2,5/55V',
                     'taken': '2026:09:14 18:02:11', 'iso': 64}}
    assert auto_tags(info, 'Scotland_0213.JPG') == [
        ['camera', 'Hasselblad X2D II 100C'], ['lens', 'XCD 2,5/55V'], ['year', '2026'],
        ['month', '2026-09 September'], ['orientation', 'landscape'], ['range', 'HDR'], ['format', 'JPEG']]


def test_auto_tags_tolerate_missing_data():
    assert auto_tags({'ready': False}, 'x.heic') == [['format', 'HEIC']]  # preview not ready: no shape/range yet
    assert auto_tags({'ready': True, 'w': 10, 'h': 15, 'hdr': False, 'exif': {'taken': 'garbage'}}, 'a.png') == [
        ['orientation', 'portrait'], ['range', 'SDR'], ['format', 'PNG']]


def test_admin_photos_carry_tags(api, services):
    api.get('/api/gallery?rel=portfolio')  # queues the previews
    services.previews.drain()
    g = api.get('/api/gallery?rel=portfolio')
    p = g['photos'][0]
    kinds = [k for k, _ in p['tags']]
    assert 'format' in kinds and 'orientation' in kinds and 'range' in kinds
    assert ['range', 'HDR' if p['hdr'] else 'SDR'] in p['tags']
