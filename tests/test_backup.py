import hashlib
import json
import stat
from pathlib import Path
from unittest.mock import patch
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile, ZipInfo

from pyos import archive
from tests.support import CliTest


class BackupTests(CliTest):
    def setUp(self):
        super().setUp()
        self.source = self.root / "docs"
        self.destination = self.root / "copies"
        (self.source / "empty").mkdir(parents=True)
        (self.source / "nested").mkdir()
        self.document = self.source / "nested" / "notes.txt"
        self.document.write_bytes(bytes(range(256)) * 12000)
        (self.source / "zero").touch()
        profile = {"source": "docs", "destination": "copies", "keep": 1}
        self.settings(backups={"default": profile, "other": profile})

    def create(self, *args):
        return Path(self.cli("backup", "create", *args)["archive"])

    def test_round_trip_with_compression_and_empty_directories(self):
        for codec, method in (("deflate", ZIP_DEFLATED), ("stored", ZIP_STORED)):
            with self.subTest(codec=codec):
                path = self.create("--compression", codec)
                with ZipFile(path) as reader:
                    self.assertEqual(reader.getinfo("data/nested/notes.txt").compress_type, method)
                manifest = self.cli("backup", "manifest", path)
                record = next(item for item in manifest["files"] if item["path"] == "nested/notes.txt")
                self.assertEqual(record["sha256"], hashlib.sha256(self.document.read_bytes()).hexdigest())
                result = self.cli("backup", "verify", path)
                self.assertEqual((result["file_count"], result["status"]), (2, "verified"))
                target = self.root / codec
                restore = ("backup", "restore", path, "--destination", target)
                for flags in ((), ("--dry-run", "--yes")):
                    self.assertEqual(self.cli(*restore, *flags)["status"], "preview")
                    self.assertFalse(target.exists())
                self.assertEqual(self.cli(*restore, "--yes")["status"], "restored")
                self.assertTrue((target / "empty").is_dir())
                self.assertEqual((target / "zero").stat().st_size, 0)
                self.assertEqual((target / "nested" / "notes.txt").read_bytes(), self.document.read_bytes())
                self.assertIn("error", self.cli(*restore, "--yes", code=1))
        rows = self.cli("backup", "history")
        self.assertEqual([row["data"]["operation"] for row in rows], ["restore", "create"] * 2)

    def test_preview_is_read_only(self):
        result = self.cli("backup", "create", "--dry-run")
        self.assertEqual(result["total_bytes"], self.document.stat().st_size)
        self.assertEqual(result["file_count"], 2)
        self.assertFalse(self.db.exists())
        self.assertFalse(self.destination.exists())

    def test_profile_and_cli_exclusions_match_preview_and_manifest(self):
        profile = {"source": "docs", "destination": "copies", "exclude": ["cache", "*.tmp"]}
        self.settings(backups={"default": profile})
        cache = self.source / "nested" / "cache"
        cache.mkdir()
        (cache / "temp.txt").write_bytes(b"skip")
        (self.source / "nested" / "skip.tmp").write_bytes(b"skip")
        preview = self.cli("backup", "create", "--exclude", "zero", "--dry-run")
        self.assertEqual(preview["file_count"], 1)
        self.assertEqual(preview["total_bytes"], self.document.stat().st_size)
        path = self.create("--exclude", "zero")
        manifest = self.cli("backup", "manifest", path)
        self.assertEqual(manifest["exclude"], ["cache", "*.tmp", "zero"])
        self.assertEqual([row["path"] for row in manifest["files"]], ["nested/notes.txt"])
        self.assertNotIn("nested/cache", manifest["directories"])
        self.assertTrue((cache / "temp.txt").is_file())

    def test_invalid_exclusion_is_rejected_before_creation(self):
        self.cli("backup", "create", "--exclude", "nested/*.tmp", code=1)
        self.assertFalse(self.destination.exists())
        self.assertFalse(self.db.exists())

    def test_single_file_and_custom_source_retention(self):
        first = self.create(self.document)
        latest = self.create(self.document)
        self.assertEqual(self.cli("backup", "prune")["archives"], [])
        result = self.cli("backup", "prune", "--source", self.document, "--yes")
        self.assertEqual(result["archives"], [str(first)])
        self.assertFalse(first.exists())
        self.assertTrue(latest.exists())
        self.assertEqual(self.cli("backup", "manifest", latest)["files"][0]["path"], "notes.txt")

    def test_prune_is_scoped_to_profile_and_preserves_unrelated_files(self):
        old = self.create()
        other = self.create("--profile", "other")
        latest = self.create()
        extra = self.destination / "default-unrelated.zip"
        extra.write_bytes(b"keep")
        self.assertEqual(len(self.cli("backup", "list")), 2)
        self.assertEqual(self.cli("backup", "prune")["archives"], [str(old)])
        self.cli("backup", "prune", "--yes", "--dry-run")
        self.assertTrue(old.exists())
        self.cli("backup", "prune", "--yes")
        self.assertFalse(old.exists())
        self.assertTrue(other.exists() and latest.exists() and extra.exists())
        self.assertEqual(len(self.cli("backup", "list", "--profile", "other")), 1)

    def test_invalid_storage_or_history_prevents_creation(self):
        self.cli("backup", "create", "--destination", self.source / "subfolder", code=1)
        self.assertFalse((self.source / "subfolder").exists())
        self.cli("backup", "create", "--profile", "missing", code=1)
        self.db.write_bytes(b"invalid database")
        self.cli("backup", "create", code=1)
        self.assertFalse(self.destination.exists())

    def test_failed_creation_leaves_no_partial_archive(self):
        with patch.object(archive, "verify", side_effect=ValueError("corrupt")):
            self.cli("backup", "create", code=1)
        self.assertEqual(list(self.destination.iterdir()), [])

    def test_invalid_zip_is_reported_as_json(self):
        self.assertIn("Invalid backup", self.cli("backup", "verify", self.document, code=1)["error"])

    def test_corrupted_contents_do_not_restore_or_displace_previous_backup(self):
        old = self.create()
        latest = self.create()
        with ZipFile(latest) as reader:
            entries = {key: reader.read(key) for key in reader.namelist()}
        key = "data/nested/notes.txt"
        entries[key] = b"x" * len(entries[key])
        with ZipFile(latest, "w") as writer:
            for key, data in entries.items():
                writer.writestr(key, data)
        self.assertIn("Checksum", self.cli("backup", "verify", latest, code=1)["error"])
        target = self.root / "restore"
        self.cli("backup", "restore", latest, "--destination", target, "--yes", code=1)
        self.assertFalse(target.exists())
        self.cli("backup", "prune", "--yes", code=1)
        self.assertTrue(old.exists())

    def test_rejects_invalid_names_and_link_members(self):
        path = self.root / "invalid.zip"
        target = self.root / "target"
        for name in ("../stray", "/stray", "C:/stray", "a\\stray", "con.txt", "zero.", "safe"):
            with self.subTest(name=name), ZipFile(path, "w") as writer:
                record = {"path": name, "size": 0, "mode": 0o644, "mtime_ns": 0,
                          "sha256": hashlib.sha256(b"").hexdigest()}
                manifest = {"format": "pyos-1", "files": [record], "directories": [], "source": "src",
                            "created_at": "2026-01-01", "profile": "default"}
                writer.writestr("manifest.json", json.dumps(manifest))
                member = ZipInfo(f"data/{name}")
                if name == "safe":
                    member.external_attr = stat.S_IFLNK << 16
                writer.writestr(member, b"")
            self.cli("backup", "restore", path, "--destination", target, "--yes", code=1)
            self.assertFalse(target.exists())
            self.assertFalse((self.root / "stray").exists())

    def test_source_changes_abort_the_backup(self):
        original = archive.copy_and_hash

        def change(incoming, outgoing):
            result = original(incoming, outgoing)
            with open(incoming.name, "ab") as stream:
                stream.write(b"more")
            return result

        with patch.object(archive, "copy_and_hash", change):
            self.assertIn("changed", self.cli("backup", "create", code=1)["error"])
        self.assertEqual(list(self.destination.iterdir()), [])
