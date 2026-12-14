import heapq
import os
import re
import shutil
import stat
import uuid
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

from .common import (
    History,
    check_unchanged,
    confirmation,
    copy_and_hash,
    data_dir,
    is_link,
    is_link_stat,
    output,
    positive_int,
    preview,
    safe_path,
)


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
        command.add_argument("path", nargs="?", default=".", help="File or directory (default is .).")
        if name in {"find", "search", "duplicates", "large", "stats"}:
            command.add_argument("--name", default="*", help="Filename glob (default: *).")
            command.add_argument("--no-recursive", action="store_true", help="Scan only this directory.")
        if name == "find":
            command.add_argument("--min-size", type=int, default=0, help="Minimum size in bytes.")
            command.add_argument("--max-size", type=int, help="Maximum size in bytes.")
            command.add_argument("--limit", type=positive_int, help="Stop after this many files.")
        if name in {"search", "large"}:
            command.add_argument("--limit", type=positive_int, default=20, help="Maximum results (20).")
    batch = commands.add_parser("batch", help="Preview copy, move or recoverable delete of regular files.")
    batch.add_argument("operation", choices=("copy", "move", "delete"))
    batch.add_argument("sources", nargs="+", type=Path, help="Regular files to operate on.")
    batch.add_argument("--destination", type=Path, help="Existing destination directory for copy or move.")
    restore = commands.add_parser("restore", help="Restore files from a recorded delete.")
    restore.add_argument("record_id", type=positive_int, help="Delete record ID from files history.")
    for command in (batch, restore):
        confirmation(command)
    history = commands.add_parser("history", help="Show recorded file operations.")
    history.add_argument("--limit", type=positive_int, default=20)


def timestamp(value):
    return datetime.fromtimestamp(value, timezone.utc).isoformat()


def metadata(path, info):
    if is_link_stat(info):
        kind = "link"
    elif stat.S_ISDIR(info.st_mode):
        kind = "directory"
    else:
        kind = "file" if stat.S_ISREG(info.st_mode) else "special"
    return {"path": str(path), "type": kind, "size": info.st_size, "modified_at": timestamp(info.st_mtime)}


def scan(root, args, warnings):
    info = root.lstat()
    if is_link_stat(info):
        raise ValueError("Scanning symbolic links and junctions is not supported.")
    if stat.S_ISREG(info.st_mode):
        if root.match(args.name):
            yield root, info
        return
    if not stat.S_ISDIR(info.st_mode):
        raise ValueError(f"Expected a regular file or directory: {root}")
    for directory, folders, names in os.walk(root, onerror=lambda exc: warnings.append(str(exc))):
        parent = Path(directory)
        children = []
        if not args.no_recursive:
            for name in sorted(folders):
                try:
                    if not is_link(parent / name):
                        children.append(name)
                except OSError as exc:
                    warnings.append(str(exc))
        folders[:] = children
        for name in sorted(names):
            path = parent / name
            if not path.match(args.name):
                continue
            try:
                info = path.lstat()
                if stat.S_ISREG(info.st_mode) and not is_link_stat(info):
                    yield path, info
            except OSError as exc:
                warnings.append(str(exc))


def directory_stats(entries):
    extensions = Counter()
    total = 0
    for path, info in entries:
        extensions[path.suffix.lower() or "(none)"] += 1
        total += info.st_size
    return {"file_count": extensions.total(), "total_size": total, "extensions": dict(extensions)}


def duplicates(entries, warnings):
    by_size = defaultdict(list)
    seen = set()
    for path, info in entries:
        identity = info.st_dev, info.st_ino
        if info.st_ino and info.st_nlink > 1:
            if identity in seen:
                continue
            seen.add(identity)
        by_size[info.st_size].append((path, info))
    groups = []
    for size, candidates in by_size.items():
        if len(candidates) < 2:
            continue
        hashes = defaultdict(list)
        for path, info in candidates:
            try:
                with path.open("rb") as stream:
                    digest = copy_and_hash(stream)
                check_unchanged(path, info)
                hashes[digest].append(str(path))
            except OSError as exc:
                warnings.append(str(exc))
        for digest, paths in hashes.items():
            if len(paths) > 1:
                groups.append({"sha256": digest, "size": size, "files": paths,
                               "reclaimable_size": size * (len(paths) - 1)})
    groups.sort(key=lambda group: -group["reclaimable_size"])
    return {"groups": groups, "reclaimable_size": sum(group["reclaimable_size"] for group in groups)}


def search_files(entries, args, warnings):
    try:
        expression = args.text if args.regex else re.escape(args.text)
        pattern = re.compile(expression, re.IGNORECASE if args.ignore_case else 0)
    except re.error as exc:
        raise ValueError(f"Invalid regular expression: {exc}") from exc
    matches = []
    for path, _ in entries:
        try:
            with path.open("rb") as stream:
                if b"\x00" in stream.read(8192):
                    continue
                stream.seek(0)
                for number, raw in enumerate(stream, 1):
                    line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
                    match = pattern.search(line)
                    if match:
                        start = max(0, match.start() - 500) if len(line) > 2000 else 0
                        matches.append({"path": str(path), "line": number, "text": line[start:start + 2000]})
                        if len(matches) >= args.limit:
                            return {"matches": matches, "limit_reached": True}
        except OSError as exc:
            warnings.append(str(exc))
    return {"matches": matches, "limit_reached": False}


def inspect_files(args):
    root = Path(args.path).expanduser().absolute()
    action = args.file_action or "list"
    warnings = []
    result = {"path": str(root), "warnings": warnings}
    if action == "info":
        info = root.lstat()
        result.update(metadata(root, info), permissions=stat.filemode(info.st_mode),
                      accessed_at=timestamp(info.st_atime), changed_at=timestamp(info.st_ctime))
        if hasattr(info, "st_birthtime"):
            result["created_at"] = timestamp(info.st_birthtime)
        return result
    if action == "list":
        info = root.lstat()
        if not stat.S_ISDIR(info.st_mode) or is_link_stat(info):
            return {**result, "files": [metadata(root, info)]}
        result["files"] = []
        for path in sorted(root.iterdir(), key=lambda item: item.name.casefold()):
            try:
                result["files"].append(metadata(path, path.lstat()))
            except OSError as exc:
                warnings.append(str(exc))
        return result
    entries = scan(root, args, warnings)
    if action == "search":
        result.update(search_files(entries, args, warnings))
    elif action == "stats":
        result.update(directory_stats(entries))
    elif action == "duplicates":
        result.update(duplicates(entries, warnings))
    elif action == "large":
        largest = heapq.nsmallest(args.limit, entries, key=lambda item: (-item[1].st_size, str(item[0])))
        result["files"] = [metadata(path, info) for path, info in largest]
    else:
        if args.min_size < 0 or args.max_size is not None and args.max_size < args.min_size:
            raise ValueError("File sizes must be nonnegative and maximum must be at least minimum.")
        result["files"] = []
        for path, info in entries:
            if info.st_size < args.min_size or args.max_size is not None and info.st_size > args.max_size:
                continue
            result["files"].append(metadata(path, info))
            if len(result["files"]) == args.limit:
                result["limit_reached"] = True
                break
    return result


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
        check_unchanged(source, info)
        if remove:
            source.unlink()
    except (OSError, KeyboardInterrupt):
        if created and source.exists():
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
    plan = []
    for index, path in enumerate(args.sources):
        source = safe_path(path)
        target = destination / str(index) if operation == "delete" else destination / source.name
        plan.append({"source": str(source), "destination": str(target)})
    validate_plan(plan, History(args.history_db).path)
    return execute_plan(args, operation, plan, destination if operation == "delete" else None)


def restore_files(args):
    record = History(args.history_db).get("files", args.record_id)
    data = record["data"] if record else None
    if (not isinstance(data, dict) or data.get("operation") != "delete"
            or not isinstance(data.get("files"), list)):
        raise ValueError("Record must identify a file delete operation.")
    plan = []
    trash = safe_path(data_dir() / "trash")
    for entry in data["files"]:
        if (not isinstance(entry, dict)
                or not all(isinstance(entry.get(k), str) for k in ("source", "destination"))):
            raise ValueError("Invalid delete record.")
        source, destination = safe_path(Path(entry["destination"])), safe_path(Path(entry["source"]))
        if not source.is_relative_to(trash):
            raise ValueError("Restore source is outside recoverable storage.")
        if data.get("status") == "running" and destination.exists():
            continue
        if not destination.parent.is_dir():
            raise NotADirectoryError(f"Original directory no longer exists: {destination.parent}")
        plan.append({"source": str(source), "destination": str(destination)})
    if not plan:
        raise ValueError("This delete record has no files to restore.")
    validate_plan(plan, History(args.history_db).path)
    return execute_plan(args, "restore", plan)


def execute_plan(args, operation, plan, create_directory=None):
    result = {"operation": operation, "status": "preview", "files": plan}
    if preview(args):
        return result
    history = History(args.history_db)
    history.prepare()
    result["status"] = "running"
    record_id = history.add("files", result)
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
    except KeyboardInterrupt:
        result["status"] = "interrupted"
        raise
    finally:
        result["files"] = completed
        history.update("files", record_id, result)
    result["record_id"] = record_id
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
