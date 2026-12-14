import argparse
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from pyos import files


class FilesTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name).resolve()
        self.parser = argparse.ArgumentParser()
        files.register(self.parser.add_subparsers(dest="command"))

    def run_command(self, *arguments, history_db=None):
        args = self.parser.parse_args(["files", *map(str, arguments)])
        args.history_db = history_db or self.root / "state" / "history.sqlite3"
        args.json = True
        with (
            patch("pyos.files.output") as emit,
            patch("pyos.files.data_dir", return_value=self.root / "state"),
        ):
            code = files.files(args)
        return code, emit.call_args.args[0]

    def test_default_lists_every_entry_in_current_directory(self):
        (self.root / "one.txt").write_text("one")
        (self.root / "two.txt").write_text("two")
        with patch("pyos.files.Path.absolute", return_value=self.root):
            code, result = self.run_command()
        self.assertEqual(code, 0)
        self.assertEqual(len(result["files"]), 2)

    def test_search_is_recursive_skips_binary_and_limits_results(self):
        folder = self.root / "nested"
        folder.mkdir()
        (folder / "words.txt").write_text("Alpha\nALPHA\nalpha\n", encoding="utf-8")
        (self.root / "binary.dat").write_bytes(b"\x00alpha")
        code, result = self.run_command("search", "alpha", self.root, "--ignore-case", "--limit", "2")
        self.assertEqual(code, 0)
        self.assertEqual([row["line"] for row in result["matches"]], [1, 2])
        self.assertTrue(result["limit_reached"])

    def test_duplicates_confirm_content_and_report_reclaimable_size(self):
        for name, value in {"a": b"same", "b": b"same", "c": b"diff"}.items():
            (self.root / name).write_bytes(value)
        _, result = self.run_command("duplicates", self.root)
        self.assertEqual(len(result["groups"]), 1)
        self.assertEqual(result["reclaimable_size"], 4)
        self.assertEqual(len(result["groups"][0]["files"]), 2)

    def test_duplicates_count_hardlinked_content_once(self):
        source = self.root / "first"
        source.write_bytes(b"same")
        os.link(source, self.root / "hardlink")
        (self.root / "second").write_bytes(b"same")
        _, result = self.run_command("duplicates", self.root)
        self.assertEqual(result["reclaimable_size"], 4)
        self.assertEqual(len(result["groups"][0]["files"]), 2)

    def test_find_size_and_stats(self):
        (self.root / "small.txt").write_bytes(b"a")
        (self.root / "large.bin").write_bytes(b"large")
        _, result = self.run_command("find", self.root, "--min-size", "2", "--name", "*.bin")
        self.assertEqual([Path(row["path"]).name for row in result["files"]], ["large.bin"])
        _, result = self.run_command("stats", self.root)
        self.assertEqual((result["file_count"], result["total_size"]), (2, 6))
        self.assertEqual(result["extensions"], {".bin": 1, ".txt": 1})

    def test_largest_and_limited_find(self):
        for index in range(10):
            (self.root / f"file{index}").write_bytes(b"x" * index)
        _, largest = self.run_command("large", self.root, "--limit", 3)
        self.assertEqual([row["size"] for row in largest["files"]], [9, 8, 7])
        _, found = self.run_command("find", self.root, "--min-size", 2, "--limit", 2)
        self.assertEqual([row["size"] for row in found["files"]], [2, 3])
        self.assertTrue(found["limit_reached"])

    def test_search_preview_includes_late_matches(self):
        (self.root / "long.txt").write_text("a" * 6000 + "needle", encoding="utf-8")
        _, result = self.run_command("search", "needle", self.root)
        self.assertIn("needle", result["matches"][0]["text"])

    def test_invalid_regex_is_a_readable_error(self):
        with self.assertRaisesRegex(ValueError, "Invalid regular expression"):
            self.run_command("search", "[", self.root, "--regex")

    def test_batch_defaults_to_preview_and_dry_run_overrides_yes(self):
        source = self.root / "source.txt"
        source.write_text("keep")
        for flags in [(), ("--yes", "--dry-run")]:
            _, result = self.run_command("batch", "delete", source, *flags)
            self.assertEqual(result["status"], "preview")
            self.assertTrue(source.exists())
            self.assertFalse((self.root / "state").exists())

    def test_batch_validates_all_targets_before_copy(self):
        destination = self.root / "destination"
        destination.mkdir()
        first, second = self.root / "first", self.root / "second"
        first.write_text("first")
        second.write_text("second")
        (destination / "second").write_text("existing")
        with self.assertRaises(FileExistsError):
            self.run_command("batch", "copy", first, second, "--destination", destination, "--yes")
        self.assertFalse((destination / "first").exists())
        self.assertEqual((destination / "second").read_text(), "existing")

    def test_bad_history_database_prevents_mutation(self):
        source = self.root / "source.txt"
        source.write_text("keep")
        invalid_database = self.root / "invalid.sqlite3"
        invalid_database.write_text("not sqlite")
        with self.assertRaises(sqlite3.Error):
            self.run_command("batch", "delete", source, "--yes", history_db=invalid_database)
        self.assertEqual(source.read_text(), "keep")
        self.assertFalse((self.root / "state").exists())

    def test_active_history_database_cannot_be_deleted_or_overwritten(self):
        database = self.root / "history.sqlite3"
        database.write_text("keep history")
        with self.assertRaisesRegex(ValueError, "active history database"):
            self.run_command("batch", "delete", database, "--yes", history_db=database)
        source = self.root / "file.txt"
        source.write_text("keep source")
        with self.assertRaisesRegex(ValueError, "active history database"):
            self.run_command("batch", "copy", source, "--destination", self.root, "--yes", history_db=source)
        destination = self.root / "destination"
        destination.mkdir()
        with self.assertRaisesRegex(ValueError, "active history database"):
            self.run_command("batch", "copy", source, "--destination", destination, "--yes",
                             history_db=destination / source.name)
        self.assertFalse((destination / source.name).exists())
        self.assertEqual(database.read_text(), "keep history")

    def test_partial_batch_records_only_completed_prefix(self):
        destination = self.root / "destination"
        destination.mkdir()
        sources = [self.root / name for name in ("first", "second", "third")]
        for source in sources:
            source.write_text(source.name)
        transfer = files.transfer

        def fail_on_second(source, target, remove):
            if source == sources[1]:
                raise ValueError("Source replaced by junction")
            transfer(source, target, remove)

        with patch("pyos.files.transfer", side_effect=fail_on_second):
            code, result = self.run_command("batch", "move", *sources, "--destination", destination, "--yes")
        self.assertEqual((code, result["status"]), (1, "partial"))
        self.assertEqual([row["source"] for row in result["files"]], [str(sources[0])])
        self.assertFalse(sources[0].exists())
        self.assertEqual((destination / "first").read_text(), "first")
        self.assertTrue(all(source.exists() for source in sources[1:]))
        _, history = self.run_command("history")
        self.assertEqual(history[0]["data"]["files"], result["files"])
        self.assertEqual(history[0]["data"]["status"], "partial")

    def test_copy_and_move_execute_without_losing_content(self):
        source = self.root / "source.txt"
        source.write_bytes(b"content")
        destination = self.root / "destination"
        destination.mkdir()
        code, copied = self.run_command("batch", "copy", source, "--destination", destination, "--yes")
        self.assertEqual((code, copied["status"]), (0, "complete"))
        self.assertEqual((destination / source.name).read_bytes(), source.read_bytes())
        moved = self.root / "moved"
        moved.mkdir()
        code, result = self.run_command("batch", "move", source, "--destination", moved, "--yes")
        self.assertEqual((code, result["status"]), (0, "complete"))
        self.assertFalse(source.exists())
        self.assertEqual((moved / source.name).read_bytes(), b"content")

    def test_delete_history_and_restore_preserve_content(self):
        source = self.root / "source.txt"
        source.write_bytes(b"recover me")
        code, deleted = self.run_command("batch", "delete", source, "--yes")
        self.assertEqual(code, 0)
        self.assertFalse(source.exists())
        self.assertEqual(Path(deleted["files"][0]["destination"]).read_bytes(), b"recover me")
        _, preview = self.run_command("restore", deleted["record_id"])
        self.assertEqual(preview["status"], "preview")
        code, restored = self.run_command("restore", deleted["record_id"], "--yes")
        self.assertEqual((code, restored["status"]), (0, "complete"))
        self.assertEqual(source.read_bytes(), b"recover me")
        _, history = self.run_command("history")
        self.assertEqual([record["data"]["operation"] for record in history], ["restore", "delete"])

    def test_restore_refuses_to_overwrite_new_file(self):
        source = self.root / "source.txt"
        source.write_text("original")
        _, deleted = self.run_command("batch", "delete", source, "--yes")
        source.write_text("replacement")
        with self.assertRaises(FileExistsError):
            self.run_command("restore", deleted["record_id"], "--yes")
        self.assertEqual(source.read_text(), "replacement")

    def test_delete_and_restore_distinct_files_with_the_same_name(self):
        paths = [self.root / folder / "notes.txt" for folder in ("one", "two")]
        for path in paths:
            path.parent.mkdir()
            path.write_text(path.parent.name)
        _, deleted = self.run_command("batch", "delete", *paths, "--yes")
        self.assertEqual(len({row["destination"] for row in deleted["files"]}), 2)
        self.assertFalse(any(path.exists() for path in paths))
        self.run_command("restore", deleted["record_id"], "--yes")
        self.assertEqual([path.read_text() for path in paths], ["one", "two"])

    def test_interrupted_delete_can_be_restored(self):
        paths = [self.root / name for name in ("first", "second")]
        for path in paths:
            path.write_text(path.name)
        transfer = files.transfer

        def interrupt(source, target, remove):
            if source == paths[1]:
                raise KeyboardInterrupt
            transfer(source, target, remove)

        with patch.object(files, "transfer", side_effect=interrupt), self.assertRaises(KeyboardInterrupt):
            self.run_command("batch", "delete", *paths, "--yes")
        _, records = self.run_command("history")
        self.assertEqual(records[0]["data"]["status"], "interrupted")
        self.run_command("restore", records[0]["id"], "--yes")
        self.assertEqual([p.read_text() for p in paths], ["first", "second"])

    def test_scan_and_batch_reject_links(self):
        original = self.root / "original.txt"
        original.write_text("text")
        link = self.root / "link.txt"
        try:
            link.symlink_to(original)
        except OSError:
            self.skipTest("Creating symbolic links is not permitted.")
        _, result = self.run_command("find", self.root)
        self.assertEqual(len(result["files"]), 1)
        with self.assertRaises(ValueError):
            self.run_command("batch", "delete", link, "--yes")

    def test_reparse_directory_is_not_traversed_or_modified(self):
        junction = self.root / "junction"
        junction.mkdir()
        hidden = junction / "hidden.txt"
        hidden.write_text("keep")
        visible = self.root / "visible.txt"
        visible.write_text("visible")
        original_lstat = Path.lstat

        def reparse_lstat(path, *args, **kwargs):
            info = original_lstat(path, *args, **kwargs)
            if path == junction:
                return SimpleNamespace(st_mode=info.st_mode, st_file_attributes=0x400)
            return info

        with patch("pyos.files.Path.lstat", reparse_lstat):
            self.assertTrue(files.is_link(junction))
            _, result = self.run_command("find", self.root)
            self.assertEqual([row["path"] for row in result["files"]], [str(visible)])
            with self.assertRaisesRegex(ValueError, "junctions are not allowed"):
                self.run_command("batch", "delete", hidden, "--yes")
        self.assertEqual(hidden.read_text(), "keep")

    @unittest.skipUnless(os.name == "nt", "Junctions require Windows.")
    def test_windows_junction(self):
        import _winapi

        folder = self.root / "folder"
        folder.mkdir()
        (folder / "item").write_text("original")
        junction = self.root / "junction"
        _winapi.CreateJunction(str(folder), str(junction))
        self.addCleanup(junction.rmdir)
        _, result = self.run_command("find", self.root)
        self.assertEqual(len(result["files"]), 1)
        with self.assertRaisesRegex(ValueError, "junctions"):
            self.run_command("batch", "delete", junction / "item", "--yes")
        self.assertEqual((folder / "item").read_text(), "original")


if __name__ == "__main__":
    unittest.main()
