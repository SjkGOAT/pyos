import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from pyos.cli import main


class CliTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.config = self.root / "config.json"
        self.db = self.root / "history.sqlite3"
        self.log = self.root / "pyos.log"
        state = str(self.root)
        env = patch.dict(os.environ, PYOS_CONFIG="", LOCALAPPDATA=state, XDG_STATE_HOME=state)
        env.start()
        self.addCleanup(env.stop)

    def settings(self, **values):
        self.config.write_text(json.dumps(values), encoding="utf-8")

    def cli(self, *args, code=0, config=True, history=True, json_output=True):
        argv = ["--json"] if json_output else []
        if config:
            argv.extend(["--config", str(self.config)])
        if history:
            argv.extend(["--history-db", str(self.db)])
        with redirect_stdout(io.StringIO()) as stdout, redirect_stderr(io.StringIO()) as stderr:
            status = main([*argv, *map(str, args)])
        self.stderr = stderr.getvalue()
        self.assertEqual(status, code, (args, stdout.getvalue(), self.stderr))
        result = stdout.getvalue() or self.stderr
        return json.loads(result) if json_output else result
