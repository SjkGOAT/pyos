import hashlib
import json
import os
import re
import stat
import zlib
from contextlib import contextmanager
from pathlib import PureWindowsPath
from zipfile import ZIP_DEFLATED, ZIP_STORED, BadZipFile, ZipFile

from scripts.common import is_link, safe_path

COMPRESSION = {"deflate": ZIP_DEFLATED, "stored": ZIP_STORED}
MANIFEST = "manifest.json"


def check_name(name):
    if not isinstance(name, str) or not name or any(c in name for c in '\\:*?"<>|'):
        raise ValueError(f"Unsafe archive path {name!r}.")
    for part in name.split("/"):
        reserved = os.path.isreserved(part) if hasattr(os.path, "isreserved") else PureWindowsPath(part).is_reserved()
        if not part or part.endswith((".", " ")) or reserved or min(part) < " ":
            raise ValueError(f"Unsafe archive path {name!r}.")


def entries(source):
    if source.is_file():
        check_name(source.name)
        yield source, source.name
        return
    if not source.is_dir():
        raise ValueError(f"Expected an existing file or directory: {source}")

    def walk(folder):
        for path in sorted(folder.iterdir()):
            if is_link(path) or not (path.is_file() or path.is_dir()):
                raise ValueError(f"Backups require regular files and directories: {path}")
            relative = path.relative_to(source).as_posix()
            check_name(relative)
            yield path, relative
            if path.is_dir():
                yield from walk(path)

    yield from walk(source)


def copy_and_hash(incoming, outgoing=None):
    digest = hashlib.sha256()
    for chunk in iter(lambda: incoming.read(1024 * 1024), b""):
        digest.update(chunk)
        if outgoing is not None:
            outgoing.write(chunk)
    return digest.hexdigest()


def write(path, source, profile, created, compression):
    manifest = {"format": "pyos-1", "created_at": created, "source": str(source), "profile": profile,
                "directories": [], "files": []}
    with ZipFile(path, "x", compression=COMPRESSION[compression], strict_timestamps=False) as archive:
        for item, name in entries(source):
            if item.is_dir():
                manifest["directories"].append(name)
                continue
            info = item.stat()
            with item.open("rb") as incoming, archive.open(f"data/{name}", "w", force_zip64=True) as outgoing:
                digest = copy_and_hash(incoming, outgoing)
            current = item.stat()
            if not os.path.samestat(info, current) or (info.st_size, info.st_mtime_ns) != (current.st_size, current.st_mtime_ns):
                raise OSError(f"File changed during backup: {item}")
            manifest["files"].append({"path": name, "size": info.st_size, "sha256": digest,
                                      "mtime_ns": info.st_mtime_ns, "mode": stat.S_IMODE(info.st_mode) & 0o777})
        archive.writestr(MANIFEST, json.dumps(manifest, separators=(",", ":")))
    return manifest


def read_manifest(archive):
    members = archive.infolist()
    names = {info.filename for info in members}
    if MANIFEST not in names or len(names) != len(members):
        raise ValueError("Missing manifest or duplicate archive members.")
    for info in members:
        kind = stat.S_IFMT(info.external_attr >> 16)
        if kind not in (0, stat.S_IFREG) or info.flag_bits & 1 or info.orig_filename != info.filename:
            raise ValueError(f"Unsupported archive member {info.filename!r}.")
    manifest = json.loads(archive.read(MANIFEST))
    if not isinstance(manifest, dict) or manifest.get("format") != "pyos-1":
        raise ValueError("Unsupported backup format.")
    if not all(isinstance(manifest.get(field), str) for field in ("source", "profile", "created_at")):
        raise ValueError("Invalid backup metadata.")
    files, directories = manifest.get("files"), manifest.get("directories")
    if not isinstance(files, list) or not isinstance(directories, list):
        raise ValueError("Invalid manifest contents.")
    seen = set()
    folders = {""}

    def validate_path(name):
        check_name(name)
        if name.casefold() in seen or name.rpartition("/")[0] not in folders:
            raise ValueError(f"Conflicting or unlisted archive path {name!r}.")
        seen.add(name.casefold())

    for folder in directories:
        validate_path(folder)
        folders.add(folder)
    for row in files:
        if not isinstance(row, dict):
            raise ValueError("Invalid file record.")
        name = row.get("path")
        validate_path(name)
        member = f"data/{name}"
        if member not in names or type(row.get("size")) is not int or archive.getinfo(member).file_size != row["size"]:
            raise ValueError(f"Missing or incorrect size for {name!r}.")
        if not isinstance(row.get("sha256"), str) or not re.fullmatch("[0-9a-f]{64}", row["sha256"]):
            raise ValueError(f"Invalid checksum for {name!r}.")
        if type(row.get("mtime_ns")) is not int or type(row.get("mode")) is not int or not 0 <= row["mode"] <= 0o777:
            raise ValueError(f"Invalid metadata for {name!r}.")
    if len(names) != len(files) + 1:
        raise ValueError("Archive contains unlisted files.")
    return manifest


@contextmanager
def open_backup(path):
    try:
        with ZipFile(path) as archive:
            yield archive, read_manifest(archive)
    except (BadZipFile, EOFError, zlib.error, NotImplementedError) as exc:
        raise ValueError(f"Invalid backup: {exc}") from exc


def verify(archive, manifest, destination=None):
    if destination is not None:
        for directory in manifest["directories"]:
            safe_path(destination / directory).mkdir()
    for record in manifest["files"]:
        name = record["path"]
        with archive.open(f"data/{name}") as incoming:
            if destination is None:
                digest = copy_and_hash(incoming)
            else:
                path = safe_path(destination / name)
                with path.open("xb") as outgoing:
                    digest = copy_and_hash(incoming, outgoing)
                os.utime(path, ns=(record["mtime_ns"], record["mtime_ns"]))
                path.chmod(record["mode"])
        if digest != record["sha256"]:
            raise ValueError(f"Checksum mismatch for {name!r}.")
