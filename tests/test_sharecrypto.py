"""Interop: data encrypted by sharecrypto.py must decrypt with share-crypto.js (WebCrypto, run in Node)."""
import json
import os
import shutil
import subprocess

import pytest

from i_mage import sharecrypto as sc

JS = os.path.join(os.path.dirname(__file__), '..', 'app', 'i_mage', 'site', 'static', 'share-crypto.js')
NODE = shutil.which('node')


def test_python_round_trip_and_tamper():
    link, content = os.urandom(32), os.urandom(32)
    meta = sc.make_meta('abc', link, content)
    assert sc.unwrap(meta, 'abc', link) == content
    with pytest.raises(sc.ShareCryptoError):
        sc.unwrap(meta, 'other-id', link)  # wrap is bound to its share
    with pytest.raises(sc.ShareCryptoError):
        sc.unwrap(meta, 'abc', os.urandom(32))
    keys = sc.ShareKeys(content)
    blob = keys.encrypt('w/x/400', b'jpeg bytes')
    assert len(blob) == len(b'jpeg bytes') + sc.OVERHEAD
    assert keys.decrypt('w/x/400', blob) == b'jpeg bytes'
    with pytest.raises(sc.ShareCryptoError):
        keys.decrypt('w/x/800', blob)  # swapped object
    bad = bytearray(blob)
    bad[20] ^= 1
    with pytest.raises(sc.ShareCryptoError):
        keys.decrypt('w/x/400', bytes(bad))
    assert keys.name('w/x/400') != keys.name('w/x/800') and len(keys.name('index')) == 32
    assert sc.ShareKeys(os.urandom(32)).name('w/x/400') != keys.name('w/x/400')


def test_password_needs_both_link_and_password():
    link, content = os.urandom(32), os.urandom(32)
    meta = sc.make_meta('abc', link, content, password='Caf\u00e9 photos', iterations=1000)
    assert meta['kdf'] == 'pbkdf2' and meta['iter'] == 1000
    assert sc.unwrap(meta, 'abc', link, 'Cafe\u0301 photos') == content  # NFC-normalised
    for args in [(link, None), (link, 'wrong'), (os.urandom(32), 'Caf\u00e9 photos')]:
        with pytest.raises(sc.ShareCryptoError):
            sc.unwrap(meta, 'abc', *args)


@pytest.mark.skipif(NODE is None, reason='node not installed')
@pytest.mark.parametrize('password', [None, 'S3cret \u00fcber'])
def test_browser_code_decrypts_python_output(tmp_path, password):
    link, content = os.urandom(32), os.urandom(32)
    meta = sc.make_meta('share123', link, content, password=password, iterations=2000)
    keys = sc.ShareKeys(content)
    plain = os.urandom(5000)
    case = {
        'meta': meta, 'id': 'share123', 'link': sc.b64u(link), 'password': password,
        'logical': 't/abc-def/14/3_7', 'name': keys.name('t/abc-def/14/3_7'),
        'blob': keys.encrypt('t/abc-def/14/3_7', plain).hex(), 'plain': plain.hex(),
    }
    (tmp_path / 'case.json').write_text(json.dumps(case))
    script = r"""
const fs = require('fs');
require(process.argv[2]);
const C = globalThis.IMageCrypto;
const c = JSON.parse(fs.readFileSync(process.argv[3], 'utf8'));
const hexToBytes = h => Uint8Array.from(h.match(/../g).map(x => parseInt(x, 16)));
(async () => {
  const out = {};
  const keys = await C.unlock(c.meta, c.id, c.link, c.password);
  out.name = await C.objectName(keys, c.logical);
  const plain = new Uint8Array(await C.decrypt(keys, c.logical, hexToBytes(c.blob)));
  out.plainOk = Buffer.from(plain).toString('hex') === c.plain;
  out.swapRejected = await C.decrypt(keys, 'w/other/400', hexToBytes(c.blob)).then(() => false, () => true);
  out.wrongIdRejected = await C.unlock(c.meta, 'otherid', c.link, c.password).then(() => false, () => true);
  out.wrongPwRejected = c.password ? await C.unlock(c.meta, c.id, c.link, 'nope').then(() => false, () => true) : true;
  console.log(JSON.stringify(out));
})().catch(e => { console.error(e); process.exit(1); });
"""
    (tmp_path / 'run.js').write_text(script)
    res = subprocess.run([str(NODE), str(tmp_path / 'run.js'), os.path.abspath(JS), str(tmp_path / 'case.json')],
                         capture_output=True, text=True, timeout=60)
    assert res.returncode == 0, res.stderr
    out = json.loads(res.stdout)
    assert out == {'name': case['name'], 'plainOk': True, 'swapRejected': True, 'wrongIdRejected': True,
                   'wrongPwRejected': True}


@pytest.mark.skipif(NODE is None, reason='node not installed')
def test_js_zip_writer_makes_valid_zips(tmp_path):
    """The share page's streaming zip (IMageZip.Writer) is readable by Python's zipfile, byte for byte."""
    import zipfile
    files = {'IMG_0001.jpg': os.urandom(300_000), 'café — ñ.jpg': os.urandom(17), 'empty.jpg': b''}
    for i, (name, data) in enumerate(files.items()):
        (tmp_path / f'in{i}').write_bytes(data)
    script = f"""
      require({json.dumps(os.path.abspath(JS))});
      const fs = require('fs');
      (async () => {{
        const fd = fs.openSync({json.dumps(str(tmp_path / 'out.zip'))}, 'w');
        const z = new globalThis.IMageZip.Writer(async (u8) => {{ fs.writeSync(fd, u8); }});
        const names = {json.dumps(list(files))};
        for (let i = 0; i < names.length; i++) {{
          const data = fs.readFileSync({json.dumps(str(tmp_path))} + '/in' + i);
          await z.begin(names[i]);
          for (let o = 0; o < data.length; o += 65536) await z.data(data.subarray(o, o + 65536));
          await z.end();
        }}
        await z.finish(); fs.closeSync(fd);
      }})();
    """
    subprocess.run([NODE, '-e', script], check=True, timeout=60)
    with zipfile.ZipFile(tmp_path / 'out.zip') as zf:
        assert zf.testzip() is None
        assert zf.namelist() == list(files)
        for name, data in files.items():
            assert zf.read(name) == data
