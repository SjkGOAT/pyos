import os
import re
import tempfile
import uuid
from datetime import datetime, timezone
from pathlib import Path

from . import archive
from .common import History, confirmation, data_dir, output, positive_int, preview, safe_path
from .config import relative_to_config, validate_exclusions


def register(commands):
    parser = commands.add_parser("backup", help="Create, verify and restore ZIP backups.")
    actions = parser.add_subparsers(dest="backup_action", required=True)
    actions.add_parser("profiles", help="Show configured backup profiles.")
    create = actions.add_parser("create", help="Create a verified backup of a file or directory.")
    create.add_argument("source", nargs="?", type=Path, help="Override the profile source (defaults to .).")
    create.add_argument("--compression", choices=archive.COMPRESSION)
    create.add_argument("--exclude", action="append", metavar="GLOB", help="Skip names at any depth.")
    create.add_argument("--dry-run", action="store_true", help="Count files and bytes without writing.")
    listing = actions.add_parser("list", help="List archives for a profile.")
    prune = actions.add_parser("prune", help="Preview removal of older archives for a profile.")
    prune.add_argument("--source", type=Path, help="Override the original source to match.")
    prune.add_argument("--keep", type=positive_int, help="Retain this many newest backups.")
    for command in (create, listing, prune):
        command.add_argument("--profile", help="Select a configured profile (default 'default').")
        command.add_argument("--destination", type=Path, help="Directory for backup archives.")
    verify = actions.add_parser("verify", help="Check every file against its SHA-256 digest.")
    manifest = actions.add_parser("manifest", help="Read the embedded manifest.")
    restore = actions.add_parser("restore", help="Verify and preview restoring to a new directory.")
    for command in (verify, manifest, restore):
        command.add_argument("archive", type=Path)
    restore.add_argument("--destination", type=Path, required=True, help="New directory to create.")
    for command in (restore, prune):
        confirmation(command)
    history = actions.add_parser("history", help="Show recorded backup actions.")
    history.add_argument("--limit", type=positive_int, default=20)
    parser.set_defaults(func=run)


def profile_options(args, name=None):
    profiles = args.settings.get("backups", {})
    if name and name not in profiles:
        raise ValueError(f"Unknown backup profile {name!r}.")
    profile = profiles.get(name or "default", {}).copy()
    if profile:
        for key in ("source", "destination"):
            profile[key] = relative_to_config(profile[key], args.config)
    else:
        profile = {"source": Path.cwd(), "destination": data_dir() / "backups"}
    profile.setdefault("compression", "deflate")
    profile["profile"] = name or "default"
    return profile


def summary(path, manifest):
    return {"archive": str(path), "profile": manifest["profile"], "created_at": manifest["created_at"],
            "source": manifest["source"], "file_count": len(manifest["files"]),
            "total_bytes": sum(row["size"] for row in manifest["files"])}


def create_backup(options, history, dry_run=False):
    source = safe_path(options["source"])
    target = safe_path(options["destination"])
    if target.is_relative_to(source):
        raise ValueError("Backup destination must be outside the source.")
    if target.exists() and not target.is_dir():
        raise NotADirectoryError(f"Expected a destination directory: {target}")
    if not source.is_dir() and not source.is_file():
        raise FileNotFoundError(f"Source does not exist or is not a regular file or directory: {source}")
    exclude = options.get("exclude", [])
    validate_exclusions(exclude)
    if dry_run:
        sizes = (item.stat().st_size for item, _ in archive.entries(source, exclude) if item.is_file())
        count = total = 0
        for size in sizes:
            count += 1
            total += size
        return {**options, "source": str(source), "destination": str(target), "status": "preview",
                "file_count": count, "total_bytes": total}
    history.prepare()
    target.mkdir(parents=True, exist_ok=True)
    now = datetime.now(timezone.utc)
    name = f"{options['profile']}-{now:%Y%m%dT%H%M%S%fZ}-{uuid.uuid4().hex[:8]}.zip"
    path = target / name
    with tempfile.TemporaryDirectory(dir=target) as staging:
        temp = Path(staging) / name
        archive.write(temp, source, options["profile"], now.isoformat(), options["compression"], exclude)
        with archive.open_backup(temp) as (reader, manifest):
            archive.verify(reader, manifest)
        if os.path.lexists(path):
            raise FileExistsError(f"Archive already exists: {path}")
        temp.rename(path)
    result = {**summary(path, manifest), "operation": "create", "status": "verified"}
    result["record_id"] = history.add("backup", result)
    return result


def list_backups(options):
    target = safe_path(options["destination"])
    if not target.exists():
        return []
    profile = options["profile"]
    pattern = re.compile(re.escape(profile) + r"-[0-9]{8}T[0-9]{12}Z-[0-9a-f]{8}\.zip")
    rows = []
    for path in sorted(target.iterdir(), reverse=True):
        if pattern.fullmatch(path.name) and path.is_file():
            with archive.open_backup(safe_path(path)) as (_, manifest):
                if manifest["profile"] == profile:
                    rows.append(summary(path, manifest))
    return rows


def prune_backups(options, history, preview):
    keep = options.get("keep")
    if not keep:
        raise ValueError("Choose --keep or configure a retention count for this profile.")
    source = safe_path(options["source"])
    rows = [row for row in list_backups(options) if Path(row["source"]) == source]
    removed = [row["archive"] for row in rows[keep:]]
    result = {"operation": "prune", "status": "preview" if preview else "complete", "source": str(source),
              "keep": keep, "archives": removed}
    if preview or not removed:
        return result
    for row in rows[:keep]:
        with archive.open_backup(Path(row["archive"])) as (reader, manifest):
            archive.verify(reader, manifest)
    history.prepare()
    result.update(status="complete", archives=[])
    for path in removed:
        try:
            safe_path(Path(path)).unlink()
            result["archives"].append(path)
        except (OSError, ValueError) as exc:
            result.update(status="partial", error=str(exc))
            break
    result["record_id"] = history.add("backup", result)
    return result


def inspect_backup(args, history):
    path = safe_path(args.archive)
    with archive.open_backup(path) as (reader, manifest):
        if args.backup_action == "manifest":
            return manifest
        result = summary(path, manifest)
        if args.backup_action == "verify":
            archive.verify(reader, manifest)
            return {**result, "status": "verified"}
        target = safe_path(args.destination)
        if os.path.lexists(target):
            raise FileExistsError(f"Restore requires a new directory: {target}")
        result.update(operation="restore", destination=str(target), status="preview")
        if preview(args):
            archive.verify(reader, manifest)
            return result
        history.prepare()
        target.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=target.parent) as staging:
            root = Path(staging) / "restore"
            root.mkdir()
            archive.verify(reader, manifest, root)
            if os.path.lexists(target):
                raise FileExistsError(f"Restore destination appeared during extraction: {target}")
            root.rename(target)
        result["status"] = "restored"
        result["record_id"] = history.add("backup", result)
        return result


def run(args):
    history = History(args.history_db)
    action = args.backup_action
    if action == "history":
        result = history.list("backup", args.limit)
    elif action == "profiles":
        result = [profile_options(args, name) for name in args.settings.get("backups", {})]
    elif action in ("restore", "verify", "manifest"):
        result = inspect_backup(args, history)
    else:
        options = profile_options(args, args.profile)
        for key in ("source", "destination", "compression", "keep"):
            if getattr(args, key, None) is not None:
                options[key] = getattr(args, key)
        if action == "create":
            if args.exclude:
                options["exclude"] = options.get("exclude", []) + args.exclude
            result = create_backup(options, history, args.dry_run)
        elif action == "list":
            result = list_backups(options)
        else:
            result = prune_backups(options, history, preview(args))
    output(result, args)
    return int(isinstance(result, dict) and result.get("status") == "partial")
