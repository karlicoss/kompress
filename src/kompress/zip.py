from __future__ import annotations

import errno
import os
import sys
import warnings
import zipfile
from collections.abc import Generator, Iterator
from datetime import datetime
from functools import cached_property
from pathlib import Path
from typing import Self

from .utils import ArchivePath, archive_glob, check_read_mode, not_found, walk_paths


class ZipPath(ArchivePath):
    """
    A path inside a zip archive.

    str() and os.fspath() give the archive path joined with the member path, e.g. 'export.zip/dir/file.json',
      and for the archive root it's the archive path itself.
    Methods that read the archive are overridden, while purely lexical ones (name, parents, with_suffix etc.) are inherited from pathlib.
    Derived paths stay ZipPath while they're inside the archive, otherwise they're regular paths (e.g. the parent of the archive root).
    """

    _archive: zipfile.ZipFile
    """
    The open archive, shared by all paths derived from the same ZipPath(...) call.
    It's zipfile.Path's FastLookup subclass of ZipFile, which caches the member names and also knows about implied directories.
    """

    _archive_path: Path
    """
    Path of the archive file, as it's spelled in this path's str(), e.g. relative or absolute.
    """

    _member: str
    """
    '/'-separated path inside the archive, without a trailing slash, e.g. 'dir/file.json'.
    It's '' for the archive root.
    """

    def __new__(cls, root: str | os.PathLike[str] | zipfile.ZipFile, at: str = '') -> Self:
        # `at` is a member path relative to the archive root, and zip never stores member names with a leading '/'.
        # Joining an anchored one would silently drop the archive path (like `/` does), and stripping it would be a guess.
        assert Path(at).anchor == '', f"expected a member path relative to the archive root, got {at!r}"

        base: ZipPath
        if isinstance(root, ZipPath):
            # make sure ZipPath(ZipPath(...)) works
            base = root
        else:
            if isinstance(root, zipfile.ZipFile):
                source: Path | zipfile.ZipFile = root
                filename = root.filename
                assert filename is not None, root
                archive_path = Path(filename)
            else:
                archive_path = Path(root)
                if not archive_path.exists():
                    # if it doesn't exist, zipfile can't open it
                    # so the best we can do is just return a regular path
                    return archive_path / at  # type: ignore[return-value]  # ty: ignore[invalid-explicit-return]
                source = archive_path
            archive = zipfile.Path(source).root
            base = cls._make(archive=archive, archive_path=archive_path, path=archive_path)

        # join via with_segments like any other derived path
        return base if at == '' else base / at  # type: ignore[return-value]  # ty: ignore[invalid-explicit-return]

    def __init__(self, root: str | os.PathLike[str] | zipfile.ZipFile, at: str = '') -> None:
        # already initialized via __new__/_make
        pass

    @classmethod
    def _make(cls, *, archive: zipfile.ZipFile, archive_path: Path, path: Path) -> Self:
        assert path.parts[: len(archive_path.parts)] == archive_path.parts, (path, archive_path)
        res = object.__new__(cls)
        Path.__init__(res, path)
        res._archive = archive
        res._archive_path = archive_path
        res._member = '/'.join(path.parts[len(archive_path.parts) :])
        return res

    def with_segments(self, *pathsegments: str | os.PathLike[str]) -> Self:
        path = Path(*pathsegments)
        archive_parts = self._archive_path.parts
        if path.parts[: len(archive_parts)] != archive_parts:
            # outside the archive, e.g. the parent of the archive root, or joining an absolute path
            return path  # type: ignore[return-value]  # ty: ignore[invalid-explicit-return]
        return self._make(archive=self._archive, archive_path=self._archive_path, path=path)

    def _with_archive_path(self, archive_path: Path) -> Self:
        """
        The same member of the same open archive, with the archive file's path spelled as archive_path.

        absolute() and expanduser() only change how the archive file's own path is written,
          e.g. ZipPath('export.zip') / 'dir' becomes '/home/user/export.zip/dir' after absolute().
        So they transform the archive path and keep the member, instead of opening the archive again via ZipPath(...).
        """
        return self._make(archive=self._archive, archive_path=archive_path, path=archive_path / self._member)

    def __reduce__(self):
        return type(self), (self._archive_path, self._member)

    # Paths are immutable, while copying via __reduce__ would open the archive again,
    #   or give a regular path if the archive path is relative and the working directory changed.
    def __copy__(self) -> Self:
        return self

    def __deepcopy__(self, _memo: dict) -> Self:
        return self

    @cached_property
    def _zpath(self) -> zipfile.Path:
        # joining resolves directories, which zipfile.Path keeps with a trailing slash
        return zipfile.Path(self._archive) / self._member

    @property
    def filepath(self) -> Path:
        return self._archive_path

    @property
    def subpath(self) -> Path:
        return Path(self._member)

    def absolute(self) -> Self:
        return self._with_archive_path(self._archive_path.absolute())

    def expanduser(self) -> Self:
        return self._with_archive_path(self._archive_path.expanduser())

    def resolve(self, strict: bool = False) -> Self:  # noqa: FBT001,FBT002
        archive_path = self._archive_path.resolve(strict=strict)
        resolved_root = self._make(archive=self._archive, archive_path=archive_path, path=archive_path)
        # There are no symlinks inside the archive, so collapsing '..' lexically is enough.
        # It can lead outside the archive, e.g. (root / '..').resolve() is the archive's directory, hence with_segments.
        res = resolved_root.with_segments(os.path.normpath(archive_path / self._member))
        if strict and not res.exists():
            raise not_found(res)
        return res

    def exists(self, *, follow_symlinks: bool = True) -> bool:
        if self._member == '':
            return self._archive_path.exists(follow_symlinks=follow_symlinks)
        return self._zpath.exists()

    def is_dir(self, *, follow_symlinks: bool = True) -> bool:  # noqa: ARG002
        return self._zpath.is_dir()

    def is_file(self, *, follow_symlinks: bool = True) -> bool:  # noqa: ARG002
        return self._zpath.is_file()

    def iterdir(self) -> Generator[Self, None, None]:
        if not self.exists():
            raise not_found(self)
        if not self.is_dir():
            raise NotADirectoryError(errno.ENOTDIR, os.strerror(errno.ENOTDIR), str(self))
        for child in self._zpath.iterdir():
            yield self / child.name

    def walk(
        self,
        top_down: bool = True,  # noqa: FBT001,FBT002
        on_error=None,
        follow_symlinks: bool = False,  # noqa: FBT001,FBT002,ARG002
    ) -> Iterator[tuple[Self, list[str], list[str]]]:
        assert top_down, "specifying top_down isn't supported for ZipPath yet"
        assert on_error is None, "on_error isn't supported for ZipPath yet"

        if not self.is_dir():
            return

        prefix = '' if self._member == '' else self._member + '/'
        names = sorted(n[len(prefix) :] for n in self._archive.namelist() if n.startswith(prefix) and n != prefix)

        # note: zip always uses forward slashes, regardless of OS
        for r, dirs, files in walk_paths(names, separator='/'):
            # pathlib drops '.' segments, so the root comes back as self
            yield self / r, dirs, files

    def glob(self: ZipPath, pattern: str | os.PathLike[str], **kwargs) -> Iterator[ZipPath]:  # type: ignore[override, unused-ignore]  # ty: ignore[incompatible-method-override]
        yield from archive_glob(self, pattern, recursive=False, **kwargs)

    def rglob(self: ZipPath, pattern: str | os.PathLike[str], **kwargs) -> Iterator[ZipPath]:  # type: ignore[override, unused-ignore]  # ty: ignore[incompatible-method-override]
        yield from archive_glob(self, pattern, recursive=True, **kwargs)

    def relative_to(self, other: str | os.PathLike[str], *, walk_up: bool = False) -> Path:  # type: ignore[override]  # ty: ignore[incompatible-method-override]
        # a relative path isn't a member of the archive anymore, so return a regular path
        return Path(self).relative_to(other, walk_up=walk_up)

    def open(
        self,
        mode: str = 'r',
        buffering: int = -1,
        encoding: str | None = None,
        errors: str | None = None,
        newline: str | None = None,
    ):
        check_read_mode(mode=mode, path=self)
        if buffering not in {-1, 0}:
            warnings.warn(f"while opening {self}: ZipPath doesn't support buffering", stacklevel=2)
        if 'b' in mode:
            if encoding is not None or errors is not None or newline is not None:
                raise ValueError("binary mode doesn't take encoding, errors, or newline arguments")
            return self._zpath.open('rb')
        return self._zpath.open('r', encoding=encoding, errors=errors, newline=newline)

    def stat(self, *, follow_symlinks: bool = True) -> os.stat_result:
        if self._member == '':
            # the archive root is the archive file itself
            return self._archive_path.stat(follow_symlinks=follow_symlinks)

        zpath = self._zpath
        if not zpath.exists():
            raise not_found(self)
        # NOTE: this also works for implied directories, for which zipfile synthesizes a ZipInfo with the default date
        info = self._archive.getinfo(zpath.at)

        # NOTE: zip datetimes have no notion of time zone, usually they just keep local time?
        # see https://en.wikipedia.org/wiki/ZIP_(file_format)#Structure
        date_time = info.date_time
        if date_time[0] == 1980:
            # This is the min/default date in zip (or at least in python wrapper)
            # Most likely this means that the zip doesn't contain actual datetime info in "central directory"
            #  , but instead uses some OS extension ("Extended Timestamp"?)
            # In particular, that started happening to google takeouts sinse Feb 2024
            # Doesn't look like these are supported for python at the moment, see https://github.com/python/cpython/issues/49707
            # So the best we can do in that case (which still might be wrong) is taking the archive's timestamps.
            archive_stat = self._archive_path.stat()
            atime = archive_stat.st_atime
            mtime = archive_stat.st_mtime
            if sys.platform == 'win32':
                ctime = archive_stat.st_birthtime
            else:
                ctime = archive_stat.st_ctime
        else:
            # TODO: prefer the UT extra field when present, to better match an extracted regular file.
            # For gdpr_export/comments/comments.json, unzip -l reports 2021-07-01 09:43 from that
            # extra field, while zipfile exposes the central-directory DOS timestamp as 01:43.
            dt = datetime(*info.date_time)
            ts = int(dt.timestamp())
            atime = ts
            mtime = ts
            ctime = ts
        params = {
            'st_mode': 0,
            'st_ino': 0,
            'st_dev': 0,
            'st_nlink': 1,
            'st_uid': 1000,
            'st_gid': 1000,
            'st_size': info.file_size,
            'st_atime': atime,
            'st_mtime': mtime,
            'st_ctime': ctime,
        }
        return os.stat_result(tuple(params.values()))
