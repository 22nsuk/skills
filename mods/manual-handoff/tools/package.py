#!/usr/bin/env python3
"""Build/check a single-plugin ZIP with the standard library. Not a host validator.

Runtime needs neither Python nor this script. This checks the archive actually
being delivered, not just the source folder that happened to be tested.
"""
from __future__ import annotations
import argparse
import hashlib
import json
from pathlib import Path, PurePosixPath
import posixpath
import re
import stat
from zipfile import ZipFile, ZipInfo, ZIP_DEFLATED, ZIP_STORED, BadZipFile

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = '.claude-plugin/plugin.json'
TOP_FILES = {'README.md', 'CHANGELOG.md', 'LICENSE', 'NOTICE.md', 'package.json', '.gitignore'}
TOP_DIRS = {'.claude-plugin', 'hooks', 'types', 'tests', 'docs', 'tools'}


def require(ok: bool, message: str) -> None:
    if not ok:
        raise ValueError(message)


def check_archive(path: Path) -> dict:
    """Check packaging boundaries, shipped entry/imports and optional checksums."""
    with ZipFile(path) as archive:
        entries = [i for i in archive.infolist() if not i.is_dir()]
        names = [i.filename for i in entries]
        require(0 < len(names) <= 5000, 'Invalid archive file count')
        require(len(names) == len(set(names)), 'Duplicate ZIP member')
        require(sum(i.file_size for i in entries) <= 200 * 1024 * 1024, 'Archive is too large')
        for item in archive.infolist():
            parts = PurePosixPath(item.filename).parts
            require(not item.filename.startswith('/') and '..' not in parts and '\\' not in item.filename,
                    'Unsafe archive path: ' + item.filename)
            require(re.fullmatch(r'[\w .\-/(),]+', item.filename, re.UNICODE) is not None,
                    'Unsupported archive path: ' + item.filename)
            require(len(parts) <= 12 and len(item.filename) <= 472 and all(len(p) <= 255 for p in parts),
                    'Archive path exceeds upload limits')
            require(item.compress_type in (ZIP_STORED, ZIP_DEFLATED), 'Unsupported ZIP compression')
            require(not item.flag_bits & 1, 'Encrypted ZIP member')
            require(not stat.S_ISLNK(item.external_attr >> 16), 'ZIP symlink is not allowed')
            require(not item.filename.lower().endswith('.zip'), 'Nested ZIP is not allowed')
        manifests = [name for name in names if name == MANIFEST or name.endswith('/' + MANIFEST)]
        require(len(manifests) == 1, 'Exactly one plugin manifest is required')
        # The service also accepts one wrapper directory, but never a marketplace tree.
        prefix = manifests[0][:-len(MANIFEST)]
        require(not prefix or (prefix.count('/') == 1 and all(n.startswith(prefix) for n in names)),
                'Plugin manifest is nested too deeply; upload one plugin, not a marketplace')
        files = {name[len(prefix):]: archive.read(name) for name in names}
        require(not any(n.startswith('bin/') for n in files), 'Top-level bin/ is not permitted')
        require(archive.testzip() is None, 'ZIP CRC failure')
        manifest = json.loads(files[MANIFEST])
        require(re.fullmatch(r'[a-z0-9-]{1,64}', manifest.get('name', '')) is not None, 'Invalid plugin name')
        require(isinstance(manifest.get('description'), str) and 0 < len(manifest['description']) <= 500,
                'A nonempty description of at most 500 characters is required')
        require('hooks/hooks.json' in files, 'Missing mod hooks index')
        modules = json.loads(files['hooks/hooks.json']).get('modules')
        require(isinstance(modules, list) and len(modules) == 1, 'Expected one mod entry module')
        require(isinstance(modules[0], str) and modules[0].startswith('./'), 'Entry must be a relative module path')
        entry = posixpath.normpath(posixpath.join('hooks', modules[0]))
        require(entry.startswith('hooks/') and entry in files, 'Missing mod entry module')
        pending, visited = [entry], set()
        while pending:
            module = pending.pop()
            if module in visited:
                continue
            visited.add(module)
            source = files[module].decode('utf-8')
            for imported in re.findall(r'\bfrom\s+[\'"]([^\'"]+)[\'"]', source):
                require(imported.startswith('./'), 'Only shipped relative imports are supported')
                resolved = posixpath.normpath(posixpath.join(posixpath.dirname(module), imported))
                require(resolved in files, 'Missing imported module: ' + resolved)
                pending.append(resolved)
        if 'package.json' in files:
            package = json.loads(files['package.json'])
            require(package.get('version') == manifest.get('version'), 'Version mismatch')
        if 'SHA256SUMS.txt' in files:
            expected = {}
            for line in files['SHA256SUMS.txt'].decode('utf-8').splitlines():
                digest, name = line.split('  ', 1)
                require(name not in expected, 'Duplicate checksum entry')
                expected[name] = digest
            require(set(expected) == set(files) - {'SHA256SUMS.txt'}, 'Checksum inventory mismatch')
            for name, digest in expected.items():
                require(hashlib.sha256(files[name]).hexdigest() == digest, 'Checksum mismatch: ' + name)
        return {'name': manifest['name'], 'version': manifest.get('version'),
                'files': len(files), 'modules': len(visited), 'root': prefix or '<archive root>',
                'checksums': 'SHA256SUMS.txt' in files}


def build_archive(root: Path, destination: Path) -> dict:
    require(not destination.exists(), 'Refusing to overwrite an existing archive: ' + str(destination))
    payload = {}
    for path in sorted(root.rglob('*')):
        relative = path.relative_to(root)
        if any(part == '__pycache__' for part in relative.parts) or path.suffix == '.pyc':
            continue
        if relative.parts[0] not in TOP_DIRS and relative.as_posix() not in TOP_FILES:
            continue
        if relative.parts[0] == '.claude-plugin' and relative.as_posix() != MANIFEST:
            continue  # Do not distribute host-generated type declarations or marketplace metadata.
        require(not path.is_symlink(), 'Source symlinks are not packaged')
        if path.is_file():
            payload[relative.as_posix()] = path.read_bytes()
    require(MANIFEST in payload, 'Build source must be one plugin root')
    hashes = ''.join(f'{hashlib.sha256(data).hexdigest()}  {name}\n' for name, data in sorted(payload.items()))
    (root / 'SHA256SUMS.txt').write_text(hashes, encoding='utf-8', newline='\n')
    payload['SHA256SUMS.txt'] = hashes.encode('utf-8')
    destination.parent.mkdir(parents=True, exist_ok=True)
    created = False
    try:
        with ZipFile(destination, 'x', compression=ZIP_DEFLATED, compresslevel=9) as archive:
            created = True
            for name, data in sorted(payload.items()):
                info = ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
                info.create_system = 3
                info.external_attr = 0o100644 << 16
                archive.writestr(info, data, compress_type=ZIP_DEFLATED, compresslevel=9)
        result = check_archive(destination)
        require(result['root'] == '<archive root>', 'Release must have no wrapper directory')
        return result
    except Exception:
        # Only the new output this invocation just created is removed on failure.
        if created:
            destination.unlink(missing_ok=True)
        raise


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('build', 'check'))
    parser.add_argument('archive', type=Path)
    args = parser.parse_args()
    try:
        result = build_archive(ROOT, args.archive) if args.action == 'build' else check_archive(args.archive)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        print('PASS: archive structure and shipped files. Native host/import acceptance is NOT tested.')
    except (ValueError, OSError, KeyError, TypeError, BadZipFile) as error:
        parser.exit(1, 'FAIL: ' + str(error) + '\n')
