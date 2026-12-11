import hashlib
import os
import re
import shutil
import stat
import uuid
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

from scripts.common import History, data_dir, output, positive_int


def register(subparsers):
    parser = subparsers.add_parser("files", help="Find, inspect and safely manage files.")
    parser.set_defaults(func=files, file_action="list", path=".")
    commands = parser.add_subparsers(dest="file_action")
    for name, help_text in {
        "list": "List directory entries.",
        "find": "Find files by name and size.",
        "search": "Search text files without loading them into memory.",
        "info": "Inspect file metadata.",
        "duplicates": "Find identical files using SHA-256.",
        "large": "Show the largest files.",
        "stats": "Summarize directory contents.",
    }.items():
        command = commands.add_parser(name, help=help_text)
        if name == "search":
            command.add_argument("text", help="Literal text or regular expression to find.")
            command.add_argument("--ignore-case", action="store_true", help="Ignore letter case.")
            command.add_argument("--regex", action="store_true", help="Treat text as a regular expression.")
        command.add_argument("path", nargs="?", default=".", help="File or directory (default: current directory).")
        if name in {"find", "search", "duplicates", "large", "stats"}:
            command.add_argument("--name", default="*", help="Filename glob (default: *).")
            command.add_argument("--no-recursive", action="store_true", help="Scan only this directory.")
        if name == "find":
            command.add_argument("--min-size", type=int, default=0, help="Minimum size in bytes.")
            command.add_argument("--max-size", type=int, help="Maximum size in bytes.")
        if name in {"search", "large"}:
            command.add_argument("--limit", type=positive_int, default=20, help="Maximum results (default: 20).")
    batch = commands.add_parser("batch", help="Preview copy, move or recoverable delete of regular files.")
    batch.add_argument("operation", choices=("copy", "move", "delete"))
    batch.add_argument("sources", nargs="+", type=Path, help="Regular files to operate on.")
    batch.add_argument("--destination", type=Path, help="Existing destination directory for copy or move.")
    restore = commands.add_parser("restore", help="Restore files from a recorded delete.")
    restore.add_argument("record_id", type=positive_int, help="Delete record ID from files history.")
    for command in (batch, restore):
        command.add_argument("--yes", action="store_true", help="Execute the previewed operation.")
        command.add_argument("--dry-run", action="store_true", help="Preview only, including when --yes is set.")
    history = commands.add_parser("history", help="Show recorded file operations.")
    history.add_argument("--limit", type=positive_int, default=20)


def timestamp(value):
    return datetime.fromtimestamp(value, timezone.utc).isoformat()


def is_link(path):
    info = path.lstat()
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0) & 0x400)


def metadata(path):
    info = path.lstat()
    kind = "link" if is_link(path) else "directory" if stat.S_ISDIR(info.st_mode) else "file"
    return {"path": str(path), "type": kind, "size": info.st_size, "modified_at": timestamp(info.st_mtime)}


def scan(root, args, warnings):
    if is_link(root):
        raise ValueError("Scanning symbolic links and junctions is not supported.")
    if root.is_file():
        if root.match(args.name):
            yield root
        return
    for directory, folders, names in os.walk(root, followlinks=False, onerror=lambda exc: warnings.append(str(exc))):
        parent = Path(directory)
        safe_folders = []
        for name in sorted(folders):
            try:
                if not is_link(parent / name):
                    safe_folders.append(name)
            except OSError as exc:
                warnings.append(str(exc))
        folders[:] = [] if args.no_recursive else safe_folders
        for name in sorted(names):
            path = parent / name
            try:
                if path.match(args.name) and not is_link(path) and path.is_file():
                    yield path
            except OSError as exc:
                warnings.append(str(exc))


def inspect_files(args):
    root = Path(args.path).expanduser().absolute()
    root.lstat()
    action = args.file_action or "list"
    warnings = []
    result = {"path": str(root), "warnings": warnings}
    if action == "info":
        result.update(metadata(root))
        info = root.lstat()
        result.update(permissions=stat.filemode(info.st_mode), accessed_at=timestamp(info.st_atime), changed_at=timestamp(info.st_ctime))
        return result
    if action == "list":
        entries = sorted(root.iterdir(), key=lambda path: path.name.casefold()) if root.is_dir() and not is_link(root) else [root]
        result["files"] = []
        for path in entries:
            try:
                result["files"].append(metadata(path))
            except OSError as exc:
                warnings.append(str(exc))
        return result
    if action == "find" and (args.min_size < 0 or args.max_size is not None and args.max_size < args.min_size):
        raise ValueError("File sizes must be nonnegative and maximum must be at least minimum.")
    if action == "search":
        return search_files(root, args, result)
    entries = []
    for path in scan(root, args, warnings):
        try:
            row = metadata(path)
            if action != "find" or row["size"] >= args.min_size and (args.max_size is None or row["size"] <= args.max_size):
                entries.append(row)
        except OSError as exc:
            warnings.append(str(exc))
    if action == "stats":
        result.update(file_count=len(entries), total_size=sum(row["size"] for row in entries), extensions=dict(Counter(Path(row["path"]).suffix.lower() or "(none)" for row in entries)))
    elif action == "duplicates":
        groups = defaultdict(list)
        for row in entries:
            groups[row["size"]].append(row["path"])
        duplicates = []
        for size, paths in groups.items():
            if len(paths) < 2:
                continue
            hashes = defaultdict(list)
            seen = set()
            for path in paths:
                try:
                    info = Path(path).stat()
                    identity = (info.st_dev, info.st_ino)
                    if info.st_ino and identity in seen:
                        continue
                    seen.add(identity)
                    digest = hashlib.sha256()
                    with Path(path).open("rb") as stream:
                        for block in iter(lambda: stream.read(1024 * 1024), b""):
                            digest.update(block)
                    hashes[digest.hexdigest()].append(path)
                except OSError as exc:
                    warnings.append(str(exc))
            duplicates.extend({"sha256": digest, "size": size, "files": paths, "reclaimable_size": size * (len(paths) - 1)} for digest, paths in hashes.items() if len(paths) > 1)
        result.update(groups=duplicates, reclaimable_size=sum(group["reclaimable_size"] for group in duplicates))
    else:
        result["files"] = sorted(entries, key=lambda row: (-row["size"], row["path"]))[:args.limit] if action == "large" else entries
    return result


def search_files(root, args, result):
    try:
        pattern = re.compile(args.text if args.regex else re.escape(args.text), re.IGNORECASE if args.ignore_case else 0)
    except re.error as exc:
        raise ValueError(f"Invalid regular expression: {exc}") from exc
    result["matches"] = []
    for path in scan(root, args, result["warnings"]):
        try:
            with path.open("rb") as stream:
                if b"\x00" in stream.read(8192):
                    continue
                stream.seek(0)
                for number, raw in enumerate(stream, 1):
                    line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
                    if pattern.search(line):
                        result["matches"].append({"path": str(path), "line": number, "text": line[:2000]})
                        if len(result["matches"]) >= args.limit:
                            result["limit_reached"] = True
                            return result
        except OSError as exc:
            result["warnings"].append(str(exc))
    result["limit_reached"] = False
    return result


def safe_path(path):
    path = Path(os.path.abspath(path.expanduser()))
    for part in (path, *path.parents):
        if os.path.lexists(part) and is_link(part):
            raise ValueError(f"Symbolic links and junctions are not allowed: {part}")
    return path


def validate_plan(plan, history_path):
    sources, destinations = set(), set()
    history_path = safe_path(history_path)
    for entry in plan:
        source, destination = safe_path(Path(entry["source"])), safe_path(Path(entry["destination"]))
        if not source.is_file():
            raise ValueError(f"Source must be a regular file: {source}")
        if history_path in (source, destination) or history_path.exists() and source.samefile(history_path):
            raise ValueError("File operations cannot modify the active history database.")
        if source in sources or destination in destinations or source == destination:
            raise ValueError("Duplicate sources, duplicate destinations and self-overwrites are not allowed.")
        if os.path.lexists(destination):
            raise FileExistsError(f"Destination already exists: {destination}")
        sources.add(source)
        destinations.add(destination)
    if sources & destinations:
        raise ValueError("A destination cannot also be a source in the same batch.")


def transfer(source, destination, remove):
    safe_path(source)
    safe_path(destination)
    info = source.stat()
    created = False
    try:
        with source.open("rb") as incoming, destination.open("xb") as outgoing:
            created = True
            shutil.copyfileobj(incoming, outgoing, 1024 * 1024)
        shutil.copystat(source, destination, follow_symlinks=False)
        current = source.lstat()
        if (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns) != (current.st_dev, current.st_ino, current.st_size, current.st_mtime_ns) or is_link(source):
            raise OSError(f"Source changed during operation: {source}")
        if remove:
            source.unlink()
    except OSError:
        if created:
            destination.unlink(missing_ok=True)
        raise


def batch_files(args):
    operation = args.operation
    if operation == "delete":
        if args.destination:
            raise ValueError("Delete does not accept a destination; files are moved to recoverable storage.")
        destination = safe_path(data_dir() / "trash" / uuid.uuid4().hex)
    else:
        if not args.destination:
            raise ValueError("Copy and move require --destination.")
        destination = safe_path(args.destination)
        if not destination.is_dir():
            raise NotADirectoryError(f"Destination must be an existing directory: {destination}")
    plan = [{"source": str(safe_path(path)), "destination": str(destination / path.name)} for path in args.sources]
    validate_plan(plan, History(args.history_db).path)
    return execute_plan(args, operation, plan, destination if operation == "delete" else None)


def restore_files(args):
    record = History(args.history_db).get("files", args.record_id)
    if not record or record["data"].get("operation") != "delete":
        raise ValueError("Record must identify a file delete operation.")
    plan = []
    trash = safe_path(data_dir() / "trash")
    for entry in record["data"]["files"]:
        source, destination = Path(entry["destination"]), Path(entry["source"])
        if not safe_path(source).is_relative_to(trash):
            raise ValueError("Restore source is outside recoverable storage.")
        if not safe_path(destination.parent).is_dir():
            raise NotADirectoryError(f"Original directory no longer exists: {destination.parent}")
        plan.append({"source": str(source), "destination": str(destination)})
    validate_plan(plan, History(args.history_db).path)
    return execute_plan(args, "restore", plan)


def execute_plan(args, operation, plan, create_directory=None):
    result = {"operation": operation, "status": "preview", "files": plan}
    if not args.yes or args.dry_run:
        return result
    history = History(args.history_db)
    history.prepare()
    completed = []
    try:
        if create_directory:
            create_directory.mkdir(parents=True, exist_ok=False)
        for entry in plan:
            transfer(Path(entry["source"]), Path(entry["destination"]), operation != "copy")
            completed.append(entry)
        result["status"] = "complete"
    except (OSError, ValueError) as exc:
        result.update(status="partial", error=str(exc))
    result["files"] = completed
    result["record_id"] = history.add("files", result)
    return result


def files(args):
    action = args.file_action or "list"
    if action == "history":
        result = History(args.history_db).list("files", args.limit)
    elif action == "batch":
        result = batch_files(args)
    elif action == "restore":
        result = restore_files(args)
    else:
        result = inspect_files(args)
    output(result, args)
    return int(isinstance(result, dict) and result.get("status") == "partial")
