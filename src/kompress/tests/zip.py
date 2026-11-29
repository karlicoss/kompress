from __future__ import annotations

import copy
import os
import pickle
import sys
import zipfile
from pathlib import Path

import pytest

from .. import ZipPath

structure_data: Path = Path(__file__).parent / "structure_data"


def test_zippath_direct_member_constructor_read_modes() -> None:
    path = ZipPath(structure_data / 'gdpr_export.zip', 'gdpr_export/messages/index.csv')

    assert path.read_text() == 'test message\n'
    assert path.open(mode='rb').read() == b'test message\n'
    assert path.open(mode='r').read() == 'test message\n'


def test_missing_zip_member_constructor_falls_back_to_regular_path(tmp_path: Path) -> None:
    target = tmp_path / 'missing.zip'

    # typed as ZipPath, but it's actually a regular path since the archive doesn't exist
    path: Path = ZipPath(target, 'member.txt')

    assert not target.exists()
    assert type(path) is type(tmp_path)
    assert path == target / 'member.txt'
    assert not path.exists()


def test_zip_stat_uses_archive_timestamps_when_datetime_is_default(tmp_path: Path) -> None:
    """
    ZIP entries can use 1980-01-01 as a placeholder when Python can't read their real timestamp.
    In that case, ZipPath.stat() borrows the archive file's timestamps instead of reporting the placeholder date.
    """
    target = tmp_path / 'archive.zip'
    info = zipfile.ZipInfo('file.txt')

    with zipfile.ZipFile(target, 'w') as z:
        z.writestr(info, b'abc')

    path = ZipPath(target) / 'file.txt'

    stat = path.stat()
    archive_stat = target.stat()
    assert stat.st_size == len(b'abc')
    assert stat.st_atime == archive_stat.st_atime
    assert stat.st_mtime == archive_stat.st_mtime
    if sys.platform == 'win32':
        assert stat[9] == archive_stat.st_birthtime
    else:
        assert stat.st_ctime == archive_stat.st_ctime


def _write_zip(target: Path) -> Path:
    with zipfile.ZipFile(target, 'w') as z:
        z.writestr('dir/', '')
        z.writestr('dir/file.txt', 'hello')
        # no explicit entry for 'implied/', zipfile.Path synthesizes it
        z.writestr('implied/nested.txt', 'nested')
    return target


def test_zippath_pathlib_operations(tmp_path: Path) -> None:
    target = _write_zip(tmp_path / 'archive.zip')
    root = ZipPath(target)
    file = root / 'dir' / 'file.txt'

    assert type(file) is ZipPath
    # str() and os.fspath() join the archive path with the member path, the same way as for TarPath
    assert str(root) == os.fspath(root) == str(target)
    assert str(file) == os.fspath(file) == str(target / 'dir' / 'file.txt')
    assert file.as_posix() == (target / 'dir' / 'file.txt').as_posix()

    # lexical operations stay ZipPath while they're inside the archive
    with_suffix = file.with_suffix('.md')
    assert isinstance(with_suffix, ZipPath)
    assert with_suffix == root / 'dir' / 'file.md'
    assert not with_suffix.exists()
    parents = list(file.parents)
    assert parents[:2] == [root / 'dir', root]
    assert all(isinstance(p, ZipPath) for p in parents[:2])
    assert parents[0].is_dir()

    # outside the archive they're regular paths
    assert type(root.parent) is type(tmp_path)
    assert root.parent == tmp_path
    assert type(parents[2]) is type(tmp_path)
    assert type(root.with_suffix('.tar')) is type(tmp_path)
    assert type(root / tmp_path) is type(tmp_path)

    resolved = file.resolve()
    assert isinstance(resolved, ZipPath)
    assert resolved.read_text() == 'hello'
    with pytest.raises(FileNotFoundError):
        (root / 'missing').resolve(strict=True)
    # pathlib keeps '..' in lexical operations, but resolve() collapses it, also when it leads outside the archive
    assert (root / 'implied' / '..' / 'dir' / 'file.txt').resolve() == resolved
    assert (root / '..').resolve() == tmp_path.resolve()
    assert type((root / '..').resolve()) is type(tmp_path)

    assert file.relative_to(root) == Path('dir', 'file.txt')
    assert file.relative_to(Path(str(root))) == Path('dir', 'file.txt')
    assert file.relative_to(other=root) == Path('dir', 'file.txt')


def test_zippath_relative_archive_absolute(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    target = _write_zip(tmp_path / 'archive.zip')
    monkeypatch.chdir(tmp_path)

    relative = ZipPath('archive.zip') / 'dir'
    assert not relative.is_absolute()

    absolute = relative.absolute()
    assert isinstance(absolute, ZipPath)
    assert absolute == ZipPath(target) / 'dir'
    assert absolute.filepath == target
    assert absolute.is_dir()


def test_zippath_constructor_joins_member(tmp_path: Path) -> None:
    target = _write_zip(tmp_path / 'archive.zip')
    root = ZipPath(target)

    assert ZipPath(root) is root
    assert ZipPath(target, 'dir/file.txt').read_text() == 'hello'
    assert ZipPath(root, 'dir/file.txt').read_text() == 'hello'
    assert ZipPath(root / 'dir', 'file.txt').read_text() == 'hello'

    # zip member names never start with '/', so an anchored member is a mistake rather than something to guess about
    for base in [target, root, tmp_path / 'missing.zip']:
        with pytest.raises(AssertionError, match='expected a member path relative to the archive root'):
            ZipPath(base, '/dir/file.txt')

    # whereas `/` follows pathlib, where joining an absolute path replaces the archive path (on Windows it keeps the drive)
    joined = root / '/dir/file.txt'
    assert type(joined) is type(tmp_path)
    assert joined == target / '/dir/file.txt'


def test_zip_root_and_implied_dir_stat(tmp_path: Path) -> None:
    target = _write_zip(tmp_path / 'archive.zip')
    root = ZipPath(target)

    # the archive root is the archive file itself
    assert root.stat() == target.stat()

    implied = root / 'implied'
    assert implied.is_dir()
    implied_stat = implied.stat()
    assert implied_stat.st_size == 0
    assert implied_stat.st_mtime == target.stat().st_mtime

    with pytest.raises(FileNotFoundError):
        (root / 'missing').stat()


def test_zip_iterdir_errors(tmp_path: Path) -> None:
    root = ZipPath(_write_zip(tmp_path / 'archive.zip'))

    assert sorted(p.name for p in root.iterdir()) == ['dir', 'implied']
    assert [p.name for p in (root / 'implied').iterdir()] == ['nested.txt']

    with pytest.raises(NotADirectoryError):
        list((root / 'dir' / 'file.txt').iterdir())
    with pytest.raises(FileNotFoundError):
        list((root / 'missing').iterdir())


def test_zippath_pickle_and_copy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    file = ZipPath(_write_zip(tmp_path / 'archive.zip')) / 'dir' / 'file.txt'

    unpickled = pickle.loads(pickle.dumps(file))
    assert type(unpickled) is ZipPath
    assert unpickled == file
    assert unpickled.read_text() == 'hello'

    # copies share the open archive, so they keep working after the working directory changes
    monkeypatch.chdir(tmp_path)
    relative = ZipPath('archive.zip') / 'dir' / 'file.txt'
    monkeypatch.chdir(tmp_path.parent)
    assert copy.copy(relative) is relative
    assert copy.deepcopy(relative) is relative
    assert relative.read_text() == 'hello'
