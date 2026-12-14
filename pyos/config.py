import json
import math
import os
import re
from pathlib import Path

from .common import History, data_dir, output, same_file, write_json


def example():
    return {
        "monitor": {"interval": 1, "cpu_threshold": 90, "memory_threshold": 90, "disk_threshold": 90},
        "backups": {"default": {"source": str(Path.cwd()), "destination": str(data_dir() / "backups"),
                                "compression": "deflate", "keep": 7}},
        "variables": {},
        "tasks": {"nightly-backup": {"backup": "default", "schedule": "02:00", "retries": 1, "notify": True}},
    }


def register(commands):
    parser = commands.add_parser("config", help="Create, inspect and validate configuration.")
    actions = parser.add_subparsers(dest="config_action", required=True)
    actions.add_parser("path", help="Show the selected configuration path.")
    actions.add_parser("init", help="Write a starter configuration without replacing an existing file.")
    actions.add_parser("show", help="Print the loaded configuration.")
    actions.add_parser("check", help="Check types, profiles and task dependencies.")
    parser.set_defaults(func=run)


def run(args):
    result = {"path": args.config}
    if args.config_action == "init":
        args.config.parent.mkdir(parents=True, exist_ok=True)
        write_json(args.config, example())
        result["created"] = True
    elif args.config_action == "show":
        result["settings"] = args.settings
    elif args.config_action == "check":
        result.update(valid=True, exists=args.config.exists())
    output(result, args)


def fields(value, allowed, label):
    if not isinstance(value, dict):
        raise ValueError(f"{label} must be an object.")
    unknown = value.keys() - allowed
    if unknown:
        raise ValueError(f"Unknown {label} field: {min(unknown)}")


def text(value):
    return isinstance(value, str) and bool(value.strip()) and "\0" not in value


def validate_exclusions(patterns):
    if not isinstance(patterns, list) or any(not text(p) or "/" in p or "\\" in p for p in patterns):
        raise ValueError("Backup exclusions must be a list of filename patterns without path separators.")


def number(value, minimum=0, maximum=math.inf):
    return type(value) in (int, float) and math.isfinite(value) and minimum <= value <= maximum


def task_order(tasks, names, skip=()):
    order = {}
    visiting = set()

    def visit(name):
        if name in visiting:
            raise ValueError(f"Circular task dependency at {name!r}.")
        if name not in tasks:
            raise ValueError(f"Unknown task {name!r}. Run 'pyos config init' for a sample configuration.")
        if name in order or name in skip:
            return
        visiting.add(name)
        for dependency in tasks[name].get("depends_on", []):
            visit(dependency)
        visiting.remove(name)
        order[name] = None

    for name in names:
        visit(name)
    return list(order)


def validate_task(name, task, profiles):
    allowed = {"command", "backup", "cwd", "depends_on", "schedule",
               "retries", "retry_delay", "timeout", "notify"}
    fields(task, allowed, f"task {name}")
    if ("command" in task) == ("backup" in task):
        raise ValueError(f"Task {name} needs exactly one of command or backup.")
    if "backup" in task:
        if not text(task["backup"]) or task["backup"] not in profiles:
            raise ValueError(f"Unknown backup profile for task {name}.")
        if "cwd" in task or "timeout" in task:
            raise ValueError(f"Only command tasks support cwd and timeout ({name}).")
    else:
        command = task["command"]
        if (not isinstance(command, list) or not command or not text(command[0])
                or not all(isinstance(arg, str) and "\0" not in arg for arg in command)):
            raise ValueError(f"Task {name} requires a nonempty command array of strings.")
        if "cwd" in task and not text(task["cwd"]):
            raise ValueError(f"Invalid working directory for {name}.")
    dependencies = task.get("depends_on", [])
    if not isinstance(dependencies, list) or not all(map(text, dependencies)):
        raise ValueError(f"Task {name} requires a list of dependency names.")
    schedule = task.get("schedule", "00:00")
    if not text(schedule) or not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", schedule):
        raise ValueError(f"Task {name} schedule must be a local time in HH:MM format.")
    retries = task.get("retries", 0)
    if type(retries) is not int or retries < 0 or not number(task.get("retry_delay", 1)):
        raise ValueError(f"Invalid retry settings for {name}.")
    if not number(task.get("timeout", 1)) or task.get("timeout") == 0:
        raise ValueError(f"Task {name} timeout must be positive.")
    if not isinstance(task.get("notify", False), bool):
        raise ValueError(f"Task {name} notify must be true or false.")


def validate(settings):
    fields(settings, {"history_db", "log_file", "monitor", "backups", "variables", "tasks"}, "configuration")
    for key in ("history_db", "log_file"):
        if key in settings and not text(settings[key]):
            raise ValueError(f"{key} must be a nonempty path.")
    monitor = settings.get("monitor", {})
    fields(monitor, {"interval", "cpu_threshold", "memory_threshold", "disk_threshold"}, "monitor")
    for key, value in monitor.items():
        if key == "interval":
            if not number(value) or value == 0:
                raise ValueError("Monitor interval must be positive.")
        elif not number(value, 0, 100):
            raise ValueError(f"{key} must be between 0 and 100.")
    for key in ("variables", "backups", "tasks"):
        section = settings.get(key, {})
        if not isinstance(section, dict) or not all(map(text, section)):
            raise ValueError(f"{key} must be an object with nonempty names.")
    for key, value in settings.get("variables", {}).items():
        if not key.isidentifier() or not isinstance(value, str) or "\0" in value:
            raise ValueError(f"Invalid variable {key!r}. Use a name and a string value.")
    profiles = settings.get("backups", {})
    for name, profile in profiles.items():
        fields(profile, {"source", "destination", "compression", "keep", "exclude"}, f"backup {name}")
        validate_exclusions(profile.get("exclude", []))
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", name):
            raise ValueError(f"Invalid backup profile name {name!r}.")
        if not text(profile.get("source")) or not text(profile.get("destination")):
            raise ValueError(f"Backup {name} requires source and destination paths.")
        if profile.get("compression", "deflate") not in ("deflate", "stored"):
            raise ValueError(f"Invalid compression for {name}.")
        if type(profile.get("keep", 1)) is not int or profile.get("keep", 1) < 1:
            raise ValueError(f"Backup {name} keep must be a positive integer.")
    tasks = settings.get("tasks", {})
    for name, task in tasks.items():
        validate_task(name, task, profiles)
    task_order(tasks, tasks)


def unique_fields(pairs):
    result = {}
    for name, value in pairs:
        if name in result:
            raise ValueError(f"Duplicate configuration key {name!r}.")
        result[name] = value
    return result


def read(path, required=False):
    try:
        settings = json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=unique_fields)
    except FileNotFoundError:
        if required:
            raise ValueError(f"Missing configuration at {path}. Run 'pyos config init' first.") from None
        return {}
    except json.JSONDecodeError as exc:
        raise ValueError(f"Invalid JSON in {path}: {exc}") from exc
    validate(settings)
    return settings


def relative_to_config(path, config):
    return Path(os.path.abspath(config.parent / Path(path).expanduser()))


def storage_paths(args):
    for key in ("history_db", "log_file"):
        value = getattr(args, key, None)
        if not value and key in args.settings:
            value = relative_to_config(args.settings[key], args.config)
        setattr(args, key, value)
    history = History(args.history_db).path
    if same_file(history, args.config):
        raise ValueError("Configuration and history must use separate files.")
    if args.log_file:
        log = args.log_file.expanduser()
        if same_file(log, args.config) or same_file(log, history):
            raise ValueError("The command log must be separate from configuration and history.")


def configure(args):
    selected = getattr(args, "config", None) or os.environ.get("PYOS_CONFIG")
    args.config = Path(os.path.abspath(Path(selected or data_dir() / "config.json").expanduser()))
    args.settings = {}
    if getattr(args, "config_action", None) in ("init", "path"):
        return
    try:
        args.settings = read(args.config, required=bool(selected))
        storage_paths(args)
    except (OSError, ValueError, OverflowError) as exc:
        if not hasattr(args, "diagnostic_action"):
            raise
        args.config_error = str(exc)
    if hasattr(args, "monitor_action") or hasattr(args, "diagnostic_action"):
        for key, value in args.settings.get("monitor", {}).items():
            if hasattr(args, key) and getattr(args, key) is None:
                setattr(args, key, value)
