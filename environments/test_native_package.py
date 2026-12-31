"""A downloaded native package must be checked before linking commands."""
import importlib.util
import json
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch

script = Path(__file__).resolve().parents[1] / "lib/native_package.py"
spec = importlib.util.spec_from_file_location("native_package", script)
package = importlib.util.module_from_spec(spec)
spec.loader.exec_module(package)


def elf(machine):
    return (b"\x7fELF\x02\x01".ljust(16, b"\0") + struct.pack("<HH", 3, machine)
            + b"\0GLIBC_2.4\0GLIBC_2.34\0")


class NativePackage(unittest.TestCase):
    def test_machine_and_minimum(self):
        macho = struct.pack("<8I", 0xfeedfacf, 0x0100000c, 0, 2, 1, 24, 0, 0)
        macho += struct.pack("<6I", 0x32, 24, 1, 15 << 16, 0, 0)
        for target, sample, expected in (("macos-arm64", macho, (15, 0, 0)),
                                         ("linux-x86_64", elf(62), (2, 34, 0)),
                                         ("linux-arm64", elf(183), (2, 34, 0))):
            with self.subTest(target=target), patch.object(package, "TARGET", target):
                self.assertEqual(package.minimum(sample, "fixture"), expected)
                for other in (macho, elf(62), elf(183), b"text"):
                    if other != sample:
                        with self.assertRaises(ValueError):
                            package.minimum(other, "fixture")

    def test_refuse_changed_unsafe_and_wrong_host(self):
        with tempfile.TemporaryDirectory(prefix="native package ") as folder:
            root = Path(folder).resolve()
            receipt, exe = root / "release.json", root / "app"
            with (patch.object(package, "BUILD", root), patch.object(package, "RECEIPT", receipt),
                  patch.object(package, "TARGET", "linux-arm64"), patch.object(package, "PROGRAMS", ["app"]),
                  patch.object(package, "EXTRA", []), patch.object(package.os, "confstr", return_value="glibc 2.39")):
                exe.write_bytes(elf(183))
                exe.chmod(0o755)
                _, info = package.inspect("f" * 40)
                receipt.write_text(json.dumps(info))
                package.verify()
                with patch.object(package.os, "confstr", return_value="glibc 2.33"), self.assertRaises(ValueError):
                    package.verify()
                with patch.object(package.os, "confstr", return_value=None), self.assertRaises(ValueError):
                    package.verify()
                root.chmod(0o777)
                with self.assertRaises(ValueError):
                    package.verify()
                root.chmod(0o700)
                exe.chmod(0o775)
                with self.assertRaises(ValueError):
                    package.verify()
                exe.chmod(0o755)
                receipt.write_text(json.dumps({**info, "target": "linux-x86_64"}))
                with self.assertRaises(ValueError):
                    package.verify()
                receipt.write_text(json.dumps(info))
                exe.write_bytes(elf(183) + b"edit")
                with self.assertRaises(ValueError):
                    package.verify()
                exe.unlink()
                exe.symlink_to(receipt)
                with self.assertRaises(ValueError):
                    package.verify()
