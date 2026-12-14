# pyos

pyos is a collection of operating system utilities written in Python, all accessible through one command.

I wanted to make something that would let me check what's using my RAM, find large files, manage processes and back up directories without having to leave the terminal or remember a bunch of different commands.

Despite the name, it's just a CLI toolkit.

## Installation

You'll need Python 3.10 or newer.

Clone this repository, open a terminal in the project directory and run

```bash
python -m pip install -e .
```

That's it. You should now be able to run `pyos` from anywhere in your terminal.

```bash
pyos --help
```

The only external dependency is `psutil`, which gets installed automatically.

## What can it do?

### System information

```bash
pyos system info
pyos system cpu
pyos system memory
pyos system battery
pyos system uptime
```

You can check individual components or get a summary of your entire system.

### Live monitoring

```bash
pyos monitor --tui
```

This opens a live dashboard in your terminal showing CPU usage, memory usage, disk activity, network speeds and running processes.

Press `Ctrl+C` to exit.

You can also record samples and look at them later.

```bash
pyos monitor --interval 2 --count 10 --record
pyos monitor history
pyos monitor report
```

### Processes

```bash
pyos process list
pyos process search python
pyos process list --sort memory --limit 10
pyos process inspect 1234
```

You can suspend, resume and terminate processes using their PID.

```bash
pyos process terminate 1234
```

This gives you a preview of what will happen. Add `--yes` to actually terminate the process.

### Files

```bash
pyos files find . --name "*.py"
pyos files search "TODO" .
pyos files duplicates .
pyos files large .
pyos files stats .
```

The duplicate finder groups files by size and compares their SHA-256 hashes, so two files with completely different names can still be identified as duplicates.

You can also copy, move and delete multiple files at once.

```bash
pyos files batch delete example.txt
```

Deleted files are moved into recoverable storage. You can use `pyos files history` to find the operation ID and restore them later.

### Disk and networking

```bash
pyos disk usage
pyos disk list
pyos disk io

pyos network status
pyos network interfaces
pyos network connections
pyos network dns localhost
```

### Backups

```bash
pyos backup create ./documents --destination ./backups
```

This creates a ZIP archive containing your files and a manifest with their checksums.

Each backup is verified after creation. You can also verify it yourself, restore it into a new directory or remove older backups.

```bash
pyos backup list --destination ./backups
pyos backup verify backup.zip
pyos backup restore backup.zip --destination ./restored --yes
```

Replace `backup.zip` with the actual archive path.

### Automation

Start by creating a configuration file.

```bash
pyos config init
pyos config show
```

The default configuration includes a task called `nightly-backup`.

```bash
pyos automate run nightly-backup --dry-run
```

Once you've checked the source and destination, remove `--dry-run` to run it.

Tasks support dependencies, retries, variables, timeouts and daily schedules. You can also view previous runs using `pyos automate logs`.

```bash
pyos automate schedule --watch
```

This keeps the scheduler running until you stop it.

### Diagnostics

```bash
pyos diagnostics health
pyos diagnostics permissions .
pyos diagnostics config
pyos diagnostics report --output report.json
```

These commands check resource usage, disk space, file permissions and configuration issues.

## A few other things

- Add `--json` to get machine-readable output.
- Use `--dry-run` to preview supported operations.
- Run `pyos history` to see recorded activity.
- Run `pyos api serve` to start a local read-only REST API.
- Use `pyos config path` to find your configuration file.

Every command has its own help page. For example, `pyos backup --help` lists everything you can do with backups.

## How it works

I split the project into separate Python modules for each group of commands.

`argparse` handles the CLI, `psutil` collects system information and SQLite stores monitoring history, task results and file operations.

Backups use Python's built-in `zipfile` and `hashlib` modules. The terminal dashboard also works without any additional UI libraries.

One thing I had to account for was deleting two files with the same name from different directories. Each file gets its own location in recoverable storage, and its original path is saved in SQLite so both can be restored correctly.

## Running the tests

```bash
python -m unittest discover
```

The tests cover command parsing, monitoring, process management, file operations, backups, automation, networking and diagnostics.

## AI Declaration

I used AI for the definition of the build parser and some of the logic needed for the proper actual build needed for the CLI itself.