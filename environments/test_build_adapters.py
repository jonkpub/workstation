"""Exercise local builds with a compiler that records exactly what it compiles."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

SOURCE = Path(__file__).resolve().parents[1]


class AdapterBuild(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="native build ")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        for name in ["bin/build-desktop-adapters", "bin/build-search-tags", "bin/build-workspace-window",
                     "lib/build_adapters.py",
                     "native/workspace-notes.c", "native/search-tags.c", "core/traversal_guard.h"]:
            dest = self.root / name
            dest.parent.mkdir(exist_ok=True)
            shutil.copy2(SOURCE / name, dest)
        self.cc = self.root / "fake compiler"
        self.cc.write_text("""#!/bin/sh
set -eu
if [ "$1" = --version ]; then echo fixture-clang; exit; fi
while [ "$1" != -o ]; do
    case "$1" in
        -MF) deps=$2; shift ;;
        native/*) source_file=$1 ;;
    esac
    shift
done
echo "adapter: $source_file native/../core/traversal_guard.h" > "$deps"
if [ "$source_file" = native/search-tags.c ] && [ -f native/helper.h ]; then
    echo 'native/helper.h' >> "$deps"
fi
if [ -n "${EDIT:-}" ]; then echo changed >> "$EDIT"; fi
echo "${2##*/}" >> calls
[ "${2##*/}" != "${FAIL_AT:-}" ] || exit 5
echo binary >"$2"
""")
        self.cc.chmod(0o755)
        self.out = self.root / ".build"
        self.targets = ["workspace-notes", "search-tags"]

    def build(self, *options, ok=True, **env):
        calls = self.root / "calls"
        calls.write_text("")
        p = subprocess.run([self.root / "bin/build-desktop-adapters", *options, *self.targets],
                           env={**os.environ, "CC": str(self.cc), **env},
                           capture_output=True, text=True)
        self.assertEqual(p.returncode == 0, ok, p.stdout + p.stderr)
        return calls.read_text().splitlines()

    def test_skip_and_invalidate(self):
        self.assertEqual(self.build("--plan"), [])
        self.assertFalse(self.out.exists())
        self.assertEqual(self.build(), self.targets)
        for path in ("native/search-tags.c", "core/traversal_guard.h"):
            os.utime(self.root / path)
        self.assertEqual(self.build(), [])
        (self.root / "core/change.blood").write_text("// independent\n")
        self.assertEqual(self.build(), [])
        with (self.root / "native/workspace-notes.c").open("a") as f:
            f.write("\n// source change\n")
        self.assertEqual(self.build(), ["workspace-notes"])
        with (self.root / "core/traversal_guard.h").open("a") as f:
            f.write("\n// shared header change\n")
        self.assertEqual(self.build(), self.targets)
        self.assertEqual(self.build(CPATH="/fixture"), self.targets)
        self.assertEqual(self.build(CPATH="/fixture"), [])
        self.cc.write_text(self.cc.read_text().replace("fixture-clang", "new-clang"))
        self.assertEqual(self.build(CPATH="/fixture"), self.targets)
        self.assertEqual(self.build("--force", CPATH="/fixture"), self.targets)

    def test_failure_and_repair(self):
        self.build()
        before = {p: p.stat().st_ino for p in self.out.iterdir()}
        self.build("--force", FAIL_AT=self.targets[-1], ok=False)
        self.assertEqual({p: p.stat().st_ino for p in self.out.iterdir()}, before)
        self.assertEqual(self.build(), [])
        (self.out / self.targets[0]).write_text("different bytes")
        self.assertEqual(self.build(), self.targets[:1])
        (self.out / self.targets[1]).unlink()
        self.assertEqual(self.build(), self.targets[1:])
        (self.out / "adapters.json").write_text("{")
        self.assertEqual(self.build(), self.targets)

        receipt = self.out / "adapters.json"
        receipt.chmod(0o666)
        self.assertEqual(self.build(), self.targets)
        self.assertEqual(self.build(), [])

    def test_header_dependencies(self):
        header = self.root / "native/helper.h"
        header.write_text("// extra dependency\n")
        self.build()
        header.write_text("// change\n")
        self.assertEqual(self.build(), ["search-tags"])
        previous = (self.out / "adapters.json").read_bytes()
        self.build("--force", EDIT="native/helper.h", ok=False)
        self.assertEqual(previous, (self.out / "adapters.json").read_bytes())
        self.assertEqual(self.build(), ["search-tags"])
        header.unlink()
        self.assertEqual(self.build(), self.targets)

    @unittest.skipUnless(os.uname().sysname == "Darwin", "AppKit is macOS-only")
    def test_optional_window(self):
        target = "workspace-window"
        shutil.copy2(SOURCE / "native/workspace-window.m", self.root / "native")
        self.targets = [target]
        command = [self.root / "bin/build-workspace-window"]
        subprocess.run(command + ["--plan"], check=True)
        self.assertFalse(self.out.exists())
        subprocess.run(command, check=True)
        contents = self.out / "Workspace Files.app/Contents"
        binary = contents / "MacOS" / target
        plist = contents / "Info.plist"
        original = binary.stat().st_ino, plist.stat().st_ino
        subprocess.run(command, check=True)
        self.assertEqual((binary.stat().st_ino, plist.stat().st_ino), original)
        metadata = plist.read_bytes()
        plist.write_bytes(b"damaged")
        subprocess.run(command, check=True)
        self.assertEqual(binary.stat().st_ino, original[0])
        self.assertEqual(plist.read_bytes(), metadata)
        plist.unlink()
        plist.symlink_to(self.cc)
        self.build(ok=False)
        plist.unlink()
        (contents / "MacOS").rename(contents / "old")
        (contents / "MacOS").symlink_to(contents / "old")
        self.build(ok=False)

    def test_redirects(self):
        self.out.symlink_to(self.root)
        self.build(ok=False)
        self.out.unlink()
        self.build()
        for name in [*self.targets, "adapters.json"]:
            p = self.out / name
            p.unlink()
            p.symlink_to(self.cc)
            self.assertEqual(self.build(ok=False), [])
            p.unlink()
            self.build()
