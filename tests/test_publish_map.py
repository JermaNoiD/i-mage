"""Publish's change map: what a publish does, as blocks (one per photo or page), and the job that tracks it."""
import json

from i_mage.publish import Existing, FolderTarget, change_map, make_plan
from i_mage.services import Job
from i_mage.site_builder import Obj, IMMUTABLE


def _o(key, data=b'x', unit=None, cache='no-store'):
    return Obj(key, 'application/octet-stream', cache, data=data, unit=unit)


def _photo(folder, gallery, name, files=3, data=b'p'):
    return {f'{folder}{i}.jpg': _o(f'{folder}{i}.jpg', data, (folder, gallery, name), IMMUTABLE) for i in range(files)}


def _groups(m):
    return {g['g']: g for g in m['groups']}


def test_map_counts_photos_not_files(tmp_path):
    objects = {**_photo('r/a/', 'Coast', 'A.jpg'), **_photo('r/b/', 'Coast', 'B.jpg'),
               'coast/index.html': _o('coast/index.html', b'new page', ('coast/index.html', 'Coast', 'Gallery page')),
               'index.html': _o('index.html', b'home', ('index.html', 'Site', 'Home page'))}
    existing = {k: Existing(o.size, o.md5) for k, o in objects.items() if k.startswith('r/a/') or k == 'index.html'}
    existing['coast/index.html'] = Existing(3, 'old')
    existing.update({'r/gone/0.jpg': Existing(1), 'r/gone/1.jpg': Existing(1)})
    plan = make_plan(objects, existing, prune=True)
    m = change_map('site', objects, existing, plan)
    coast = _groups(m)['Coast']
    assert (coast['n'], coast['u'], coast['s']) == (1, 1, 1)  # B is new, the page changed, A untouched
    new = [it for it in coast['items'] if it[1] == 'n'][0]
    assert new[0] == 'B.jpg' and new[2] == max(i + 1 for i, o in enumerate(plan.uploads) if o.key.startswith('r/b/'))
    assert _groups(m)['Removed']['d'] == 1  # two files, one photo
    assert _groups(m)['Site']['s'] == 1
    assert m['groups'][0]['g'] == 'Coast'  # changed galleries first, shared files and removals after


def test_removed_photos_are_named_from_the_last_publish(tmp_path):
    target = FolderTarget(str(tmp_path / 'site'))
    mem = str(tmp_path / 'labels.json')
    objects = {**_photo('r/a/', 'Cities', 'Night.jpg'), '.i-mage-site': _o('.i-mage-site', b'{}', ('.i-mage-site', 'Site', 'Marker'))}
    lines = []
    target.sync(objects, memory=mem, log=lines.append)
    assert json.load(open(mem))['units']['r/a/'] == ['Cities', 'Night.jpg']
    lines.clear()
    target.sync({'.i-mage-site': objects['.i-mage-site']}, memory=mem, log=lines.append)
    m = json.loads([ln for ln in lines if ln.startswith('@map ')][0][5:])
    cities = _groups(m)['Cities']
    assert cities['d'] == 1 and cities['items'][0][:2] == ['Night.jpg', 'd']
    assert '  deleted 3/3' in lines


def test_job_follows_the_map():
    job = Job('j', 'publish', 'Publish', [])
    m = {'t': 'site', 'up': 4, 'del': 2, 'groups': [{'g': 'Coast', 'n': 2, 'u': 1, 'd': 1, 's': 5, 'items': [], 'more': 0}]}
    job.feed('/bucket: 4 to upload, 9 unchanged, 2 to delete')
    job.feed('@map ' + json.dumps(m))
    job.feed('  uploaded 3/4')
    job.feed('  deleted 2/2')
    assert job.maps[0]['done'] == 3 and job.maps[0]['deld'] == 2
    assert not any(ln.startswith('@map') for ln in job.lines)  # the log stays readable
    assert job.to_dict()['changes'] == {'n': 2, 'u': 1, 'd': 1}
    assert 'maps' in job.to_dict(log_lines=10) and 'maps' not in job.to_dict()
