"""Build opt-in D lip variants, never merge the field revision into the default.

The comparison changes exactly three renderer sources on each arm. Require
the archived D base, model-adapter control and the field renderer digests.
"""
import argparse
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import zipfile

import voice_trial_package as trial


FIELD = {
    'engine50.py': '02998303f22531f97b87001fc2d21ff392c04919654182a78ae79d4c6ae4c03e',
    'render50.py': '0170f2379a1311aa0d9d2ded7b90a477d2e23aa83c66334c54f6537cdc1ca1dc',
    'lip_stability.py': '9597414c63e32befd212b15c40cdbb90915a2d698e7be2edb969b4d70c7e610f',
}
CONTROL = '2fa4e3cb41217f908a20368c0d852aca9f9c703f16e54a09530579c008a754a7'


def verified_renderers(folder):
    data = {}
    for name, expected in FIELD.items():
        path = folder / name
        body = path.read_bytes().replace(b'\r\n', b'\n')
        if trial.digest(body) != expected:
            raise ValueError('Field revision mismatch: '+name)
        data[trial.RENDER+name] = body
    return data


def combine(original, modular, field):
    with TemporaryDirectory() as temp:
        root = Path(temp)
        for name, data in [('base', original), ('modular', modular), ('field', field)]:
            (root/name).write_bytes(data.replace(b'\r\n', b'\n'))
        result = subprocess.run(['git','merge-file','-p','modular','base','field'],
                                cwd=root, capture_output=True)
        if result.returncode:
            raise ValueError('Renderer merge requires manual review')
        return result.stdout.replace(b'\r\n', b'\n')


def write(files, path):
    manifest = trial.manifest(files)
    with zipfile.ZipFile(path, 'x') as z:
        for name, body in sorted({**files, 'SHA256SUMS': manifest}.items()):
            info = zipfile.ZipInfo(name)
            info.external_attr = 0o100644 << 16
            z.writestr(info, body, compress_type=zipfile.ZIP_DEFLATED)
    print(path.name, trial.digest(manifest)[:12], trial.digest(path.read_bytes()))


def build(baseline, control, folder, target_control, target_modular):
    if target_control.exists() or target_modular.exists() or target_control.resolve()==target_modular.resolve():
        raise FileExistsError('Two distinct new archive names required')
    original = trial.load_baseline(baseline)
    modular = trial.overlay(original)
    if trial.digest(control.read_bytes()) != CONTROL:
        raise ValueError('Expected the pinned model-adapter archive')
    with zipfile.ZipFile(control) as z:
        old = {name:z.read(name) for name in z.namelist() if name!='SHA256SUMS'}
    for name, body in verified_renderers(folder).items():
        if old[name].replace(b'\r\n', b'\n') != original[name].replace(b'\r\n', b'\n'):
            raise ValueError('Different base renderer '+name)
        old[name] = body
        modular[name] = combine(original[name],modular[name],body)
        compile(modular[name],name,'exec')
    write(old,target_control)
    write(modular,target_modular)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ('baseline','control','folder','target_control','target_modular'):
        parser.add_argument(key,type=Path)
    build(**vars(parser.parse_args()))
