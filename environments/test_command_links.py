import importlib.util
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location("command_links", Path(__file__).resolve().parents[1] / "lib/command_links.py")
commands = importlib.util.module_from_spec(spec)
spec.loader.exec_module(commands)


class Links(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        env = patch.dict(os.environ, HOME=str(self.home))
        env.start()
        self.addCleanup(env.stop)
        self.dest = self.home / ".local/bin"
        self.paths = ["bin/build-core", "bin/with-blood"]

    def test_preview_install_unlink(self):
        commands.change("preview", self.paths)
        self.assertFalse(self.dest.parent.exists())
        for _ in range(2):
            commands.change("link", self.paths)
            self.assertEqual((self.dest / "build-core").resolve(), commands.ROOT / self.paths[0])
        commands.change("unlink-preview", self.paths)
        self.assertTrue((self.dest / "with-blood").is_symlink())
        commands.change("unlink", self.paths)
        self.assertEqual(list(self.dest.iterdir()), [])

    def test_occupied_and_redirected(self):
        self.dest.mkdir(parents=True)
        victim = self.dest / "with-blood"
        victim.write_text("local")
        for action in ["link", "unlink"]:
            with self.assertRaises(ValueError):
                commands.change(action, self.paths)
        self.assertEqual(victim.read_text(), "local")
        self.assertFalse((self.dest / "build-core").is_symlink())
        self.dest.rename(self.home / "other")
        self.dest.symlink_to(self.home / "other")
        with self.assertRaises(OSError):
            commands.change("link", self.paths[:1])

    def test_rollback(self):
        link = os.symlink
        def partial(source, name, **options):
            if name == "with-blood":
                raise OSError("simulated interruption")
            link(source, name, **options)
        with patch.object(os, "symlink", partial), self.assertRaises(OSError):
            commands.change("link", self.paths)
        self.assertEqual(list(self.dest.iterdir()), [])
