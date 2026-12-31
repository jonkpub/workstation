"""Scratch admission fixtures: explicit independent reservations, no GC/build."""
import json
from io import StringIO
from dataclasses import replace
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "lib"))
import workspace_storage as storage
import workspace_lease as lease


@unittest.skipUnless(sys.platform.startswith("linux"), "Linux owned scratch admission only")
class LeaseTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.home = self.root / "home"
        self.home.mkdir(mode=0o700)
        self.layout = storage.resolve(ROOT, self.home, "Linux")
        self.profile = "desktop"
        self.request = lease.MIN_RESERVATION

    def plan(self):
        return lease.inspect(self.layout, self.profile, self.request)

    def reserve(self):
        return lease.reserve(self.layout, self.profile, self.request)

    def test_preview_and_oversize_create_nothing(self):
        plan = self.plan()
        self.assertTrue(plan["admitted"])
        self.assertEqual(plan["existing_reservations"], 0)
        self.assertEqual(plan["candidates"], [])
        self.assertEqual(list(self.home.iterdir()), [])
        with self.assertRaises(ValueError):
            lease.reserve(self.layout, self.profile, storage.CAPS[self.profile]["scratch"] + 1)
        self.assertEqual(list(self.home.iterdir()), [])
        with patch.object(lease, "free_bytes", return_value=lease.FREE_FLOOR):
            with self.assertRaisesRegex(ValueError, "filesystem space"):
                self.reserve()
        self.assertEqual(list(self.home.iterdir()), [])

    def test_create_stage_once_and_no_touch_protected_data(self):
        protected = [self.layout.active, self.layout.previous,
                     self.layout.generations / "synthetic" / "file",
                     self.layout.legacy_service_data / "service/key",
                     self.layout.legacy_sync_data / "data"]
        for file in protected:
            file.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            file.write_bytes(b"synthetic protected data")
        snapshots = [(p.stat().st_ino, p.stat().st_mtime_ns, p.read_bytes()) for p in protected]
        # The new stage command must not invoke any compiler or process.
        with patch.object(subprocess, "Popen", side_effect=AssertionError("build launched")):
            first = self.reserve()
        stage = Path(first["stage"])
        self.assertEqual(first["state"], "reserved")
        self.assertFalse(first["launches_build"])
        self.assertFalse(first["deletes_files"])
        self.assertTrue(storage.under(stage, self.layout.scratch))
        self.assertFalse(storage.under(stage, ROOT))
        self.assertEqual(list(stage.iterdir()), [])
        self.assertEqual(stage.stat().st_mode & 0o777, 0o700)
        self.assertEqual((stage.parent / lease.RECEIPT).stat().st_mode & 0o777, 0o600)
        data = json.loads((stage.parent / lease.RECEIPT).read_text())
        self.assertEqual(data["owner_uid"], os.geteuid())
        self.assertEqual(data["reserved_bytes"], self.request)
        self.assertEqual(first["existing_reservations"], 1)
        self.assertEqual(snapshots, [(p.stat().st_ino, p.stat().st_mtime_ns, p.read_bytes())
                                     for p in protected])

    def test_account_each_reservation_once_and_refuse_next(self):
        first = self.reserve()
        work = Path(first["stage"])
        before = self.plan()
        # Actual bytes are included within reserved capacity, not added twice.
        (work / "small").write_bytes(b"x" * 16384)
        after = self.plan()
        self.assertEqual(before["scratch_committed_bytes"], after["scratch_committed_bytes"])
        self.assertGreater(after["scratch_actual_bytes"], before["scratch_actual_bytes"])
        self.assertEqual(before["scratch_actual_bytes"] - after["scratch_actual_bytes"],
                         after["outstanding_unspent_bytes"] - before["outstanding_unspent_bytes"])
        cap = after["scratch_committed_bytes"] + self.request + lease.ROOT_ALLOWANCE
        budgets = {**storage.CAPS[self.profile], "scratch": cap}
        with patch.dict(storage.CAPS, {self.profile: budgets}):
            second = self.reserve()
            self.assertEqual(second["existing_reservations"], 2)
            self.assertEqual(second["reserved_bytes"], 2 * self.request)
            with self.assertRaisesRegex(lease.AdmissionError, "reservation budget") as denied:
                self.reserve()
            self.assertEqual(denied.exception.report["existing_reservations"], 2)
            self.assertFalse(denied.exception.report["admitted"])
            self.assertTrue(work.is_dir())
            self.assertTrue(Path(second["stage"]).is_dir())

    def test_overdrawn_or_unknown_lease_held_no_cleanup(self):
        result = self.reserve()
        stage = Path(result["stage"])
        data = stage / "oversize"
        data.write_bytes(b"x" * (2 * lease.MIB))
        with self.assertRaisesRegex(ValueError, "overdrawn"):
            self.reserve()
        self.assertTrue(data.is_file())
        self.assertEqual(data.stat().st_size, 2 * lease.MIB)
        self.assertEqual(len(list(self.layout.scratch.iterdir())), 1)

    def test_unknown_root_entries_and_receipt_mismatch_fail_closed(self):
        self.layout.cache.mkdir(parents=True, mode=0o700)
        sentinel = self.layout.cache / "unknown"
        sentinel.write_text("synthetic unknown")
        with self.assertRaises((OSError, ValueError)):
            self.reserve()
        self.assertEqual(sentinel.read_text(), "synthetic unknown")
        self.assertEqual(list(self.layout.cache.iterdir()), [sentinel])
        # Use a separate synthetic HOME, never an alternate root in the same HOME.
        other = self.root / "other-home"
        other.mkdir(mode=0o700)
        self.layout = lease.stage_layout(ROOT, other)
        result = self.reserve()
        receipt = Path(result["stage"]).parent / lease.RECEIPT
        damaged = json.loads(receipt.read_text())
        damaged["cache_id"] = "0" * 32
        receipt.write_text(json.dumps(damaged))
        with self.assertRaisesRegex(ValueError, "invalid scratch reservation"):
            self.reserve()
        self.assertEqual(json.loads(receipt.read_text()), damaged)
        self.assertEqual(len(list(self.layout.scratch.iterdir())), 1)
        # Duplicate keys are also malformed, even if the final value would
        # otherwise pass ownership validation.
        receipt.write_text('{"schema":1,"schema":1}')
        with self.assertRaisesRegex(ValueError, "duplicate"):
            self.reserve()
        self.assertEqual(receipt.read_text(), '{"schema":1,"schema":1}')

    def test_locked_admission_and_link_hold(self):
        first = self.reserve()
        with lease.admission_lock(self.layout):
            with self.assertRaisesRegex(ValueError, "holds the lock"):
                self.reserve()
        self.assertEqual(len(list(self.layout.scratch.iterdir())), 1)
        target = self.root / "foreign"
        target.mkdir()
        (target / "private").write_text("synthetic foreign")
        (Path(first["stage"]) / "redirect").symlink_to(target, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, "inventory incomplete"):
            self.reserve()
        self.assertEqual((target / "private").read_text(), "synthetic foreign")
        self.assertTrue((Path(first["stage"]) / "redirect").is_symlink())

    def test_one_authority_rejects_alternate_xdg_before_target_io(self):
        request = 1536 * lease.MIB
        free = 2304 * lease.MIB
        with patch.object(lease, "free_bytes", return_value=free):
            first = lease.reserve(self.layout, self.profile, request)
            self.assertEqual(first["reserved_bytes"], request)
            other = self.home / "other-cache"
            # Public stage resolver rejects an incompatible XDG string before
            # delegating to stage-one path resolution.
            with patch.object(storage, "resolve", side_effect=AssertionError("alternate target probed")):
                with self.assertRaisesRegex(ValueError, "alternate XDG"):
                    lease.stage_layout(ROOT, self.home, str(other))
            alternate = replace(self.layout, cache=other / "workstation",
                                scratch=other / "workstation/scratch")
            with patch.object(lease.private, "directory", side_effect=AssertionError("alternate root opened")):
                with self.assertRaisesRegex(ValueError, "alternate scratch"):
                    lease.reserve(alternate, self.profile, request)
            self.assertFalse(other.exists())
            with self.assertRaisesRegex(lease.AdmissionError, "reservation budget"):
                lease.reserve(self.layout, self.profile, request)
        self.assertEqual(len(list(self.layout.scratch.iterdir())), 1)
        self.assertTrue(Path(first["stage"]).is_dir())

    def test_scratch_replacement_after_locked_inspect_is_held(self):
        request = 1536 * lease.MIB
        moved = self.home / "held-old-scratch"
        with patch.object(lease, "free_bytes", return_value=2304 * lease.MIB):
            first = lease.reserve(self.layout, self.profile, request)
            original = lease.inspect_bound
            calls = 0
            def relocate_after_locked_check(*args, **kwargs):
                nonlocal calls
                result = original(*args, **kwargs)
                calls += 1
                if calls == 2:  # shared preview, then exclusive admission
                    self.layout.scratch.rename(moved)
                    self.layout.scratch.mkdir(mode=0o700)
                return result
            with patch.object(lease, "inspect_bound", side_effect=relocate_after_locked_check):
                with self.assertRaisesRegex(ValueError, "bound scratch replaced"):
                    lease.reserve(self.layout, self.profile, self.request)
            self.assertEqual(list(self.layout.scratch.iterdir()), [])
            self.assertEqual(len(list(moved.iterdir())), 1)
            old_receipt = moved / Path(first["stage"]).parent.name / lease.RECEIPT
            self.assertEqual(json.loads(old_receipt.read_text())["reserved_bytes"], request)
            with self.assertRaisesRegex(ValueError, "bound scratch replaced"):
                lease.reserve(self.layout, self.profile, request)
            self.assertEqual(list(self.layout.scratch.iterdir()), [])

    def test_cache_replacement_after_locked_inspect_is_held(self):
        first = self.reserve()
        moved = self.home / "held-cache-during-admission"
        original = lease.inspect_bound
        calls = 0
        def relocate_after_locked_check(*args, **kwargs):
            nonlocal calls
            result = original(*args, **kwargs)
            calls += 1
            if calls == 2:
                self.layout.cache.rename(moved)
                self.layout.cache.mkdir(mode=0o700)
                shutil.copy2(moved / lease.OWNER, self.layout.cache / lease.OWNER)
                self.layout.scratch.mkdir(mode=0o700)
            return result
        with patch.object(lease, "inspect_bound", side_effect=relocate_after_locked_check):
            with self.assertRaisesRegex(ValueError, "bound cache replaced"):
                self.reserve()
        self.assertEqual(list(self.layout.scratch.iterdir()), [])
        self.assertEqual(len(list(moved.joinpath("scratch").iterdir())), 1)
        self.assertTrue((moved / "scratch" / Path(first["stage"]).parent.name / lease.RECEIPT).is_file())
        with self.assertRaisesRegex(ValueError, "bound cache replaced"):
            self.reserve()

    def test_cache_relocation_and_replacement_between_calls_held(self):
        first = self.reserve()
        old = self.home / "held-old-cache"
        self.layout.cache.rename(old)
        with self.assertRaises((OSError, ValueError)):
            self.reserve()
        self.assertFalse(self.layout.cache.exists())
        self.layout.cache.mkdir(mode=0o700)
        shutil.copy2(old / lease.OWNER, self.layout.cache / lease.OWNER)
        (self.layout.cache / "scratch").mkdir(mode=0o700)
        with self.assertRaisesRegex(ValueError, "bound cache replaced"):
            self.reserve()
        self.assertEqual(list((self.layout.cache / "scratch").iterdir()), [])
        self.assertTrue((old / "scratch" / Path(first["stage"]).parent.name / lease.RECEIPT).is_file())

    def test_scratch_missing_between_calls_never_recreated(self):
        first = self.reserve()
        old = self.home / "held-old-scratch"
        self.layout.scratch.rename(old)
        with self.assertRaises((OSError, ValueError)):
            self.reserve()
        self.assertFalse(self.layout.scratch.exists())
        self.assertTrue((old / Path(first["stage"]).parent.name / lease.RECEIPT).is_file())

    def test_partial_authority_and_replaced_lock_held(self):
        authority = lease.fixed_scope(self.layout)
        authority.mkdir(parents=True, mode=0o700)
        with self.assertRaisesRegex(ValueError, "partial or unknown"):
            self.reserve()
        self.assertFalse(self.layout.cache.exists())
        self.assertEqual(list(authority.iterdir()), [])
        # Separately initialized fixture: a replaced persistent lock cannot
        # become a second authority for the same cache.
        other = self.root / "second-home"
        other.mkdir(mode=0o700)
        self.layout = lease.stage_layout(ROOT, other)
        first = self.reserve()
        authority = lease.fixed_scope(self.layout)
        old_lock = other / "held-old-lock"
        (authority / lease.LOCK).rename(old_lock)
        (authority / lease.LOCK).touch(mode=0o600)
        with self.assertRaisesRegex(ValueError, "bound admission lock replaced"):
            self.reserve()
        self.assertEqual(len(list(self.layout.scratch.iterdir())), 1)
        self.assertTrue(Path(first["stage"]).is_dir())

    def ledger_path(self, result):
        return lease.fixed_scope(self.layout) / lease.LEDGER / ("lease-" + result["lease_id"] + ".json")

    def test_individual_lease_displacement_keeps_commitment(self):
        request = 1536 * lease.MIB
        with patch.object(lease, "free_bytes", return_value=2304 * lease.MIB):
            first = lease.reserve(self.layout, self.profile, request)
            ledger = self.ledger_path(first)
            saved = ledger.read_bytes()
            moved = self.home / "displaced-individual-lease"
            Path(first["stage"]).parent.rename(moved)
            for action in (lease.inspect, lease.reserve):
                with self.assertRaisesRegex(ValueError, "missing or displaced"):
                    action(self.layout, self.profile, request)
            self.assertEqual(list(self.layout.scratch.iterdir()), [])
            self.assertEqual(ledger.read_bytes(), saved)
            self.assertEqual(json.loads(saved)["receipt"]["reserved_bytes"], request)
            self.assertTrue((moved / lease.RECEIPT).is_file())

    def test_same_name_lease_and_work_replacement_held(self):
        first = self.reserve()
        stage = Path(first["stage"])
        old = self.home / "old-lease"
        stage.parent.rename(old)
        shutil.copytree(old, stage.parent)
        with self.assertRaisesRegex(ValueError, "authoritative lease metadata or identity"):
            self.reserve()
        shutil.rmtree(stage.parent)
        old.rename(stage.parent)
        old_work = self.home / "old-work"
        stage.rename(old_work)
        stage.mkdir(mode=0o700)
        with self.assertRaisesRegex(ValueError, "authoritative lease metadata or identity"):
            self.reserve()
        self.assertTrue(old_work.is_dir())
        self.assertEqual(len(list(self.layout.scratch.iterdir())), 1)

    def test_lease_move_after_locked_inspect_before_creation_held(self):
        first = self.reserve()
        moved = self.home / "held-lease"
        original = lease.inspect_bound
        calls = 0
        def relocate_after_locked_check(*args, **kwargs):
            nonlocal calls
            report = original(*args, **kwargs)
            calls += 1
            if calls == 2:
                Path(first["stage"]).parent.rename(moved)
            return report
        with patch.object(lease, "inspect_bound", side_effect=relocate_after_locked_check):
            with self.assertRaisesRegex(ValueError, "missing or displaced"):
                self.reserve()
        self.assertEqual(list(self.layout.scratch.iterdir()), [])
        self.assertTrue(self.ledger_path(first).is_file())
        self.assertTrue(moved.is_dir())

    def test_authority_missing_forged_or_shrunk_metadata_held(self):
        first = lease.reserve(self.layout, self.profile, 1536 * lease.MIB)
        ledger = self.ledger_path(first)
        original = ledger.read_bytes()
        receipt = Path(first["stage"]).parent / lease.RECEIPT
        original_receipt = receipt.read_bytes()
        self.assertEqual(ledger.stat().st_mode & 0o777, 0o600)
        ledger.unlink()
        with self.assertRaisesRegex(ValueError, "missing authoritative"):
            self.plan()
        ledger.write_bytes(original)
        ledger.chmod(0o600)
        forged = json.loads(original)
        forged["receipt"]["reserved_bytes"] = self.request
        ledger.write_text(json.dumps(forged))
        with self.assertRaisesRegex(ValueError, "authoritative lease metadata"):
            self.reserve()
        ledger.write_bytes(original)
        damaged = json.loads(original_receipt)
        damaged["reserved_bytes"] = self.request
        receipt.write_text(json.dumps(damaged))
        with self.assertRaisesRegex(ValueError, "authoritative lease metadata"):
            self.reserve()
        receipt.write_bytes(original_receipt)
        ghost = ledger.parent / ("lease-" + "0" * 32 + ".json")
        forged = json.loads(original)
        forged["receipt"]["lease_id"] = "0" * 32
        ghost.write_text(json.dumps(forged))
        ghost.chmod(0o600)
        with self.assertRaisesRegex(ValueError, "missing or displaced"):
            self.plan()
        self.assertTrue(ghost.exists())
        self.assertEqual(len(list(self.layout.scratch.iterdir())), 1)

    def test_ledger_directory_replacement_and_partial_publication_held(self):
        initial = self.reserve()
        ledger = self.ledger_path(initial).parent
        old = self.home / "old-ledger"
        ledger.rename(old)
        shutil.copytree(old, ledger)
        with self.assertRaisesRegex(ValueError, "bound descriptor identity changed|ledger replaced"):
            self.reserve()
        self.assertTrue(old.is_dir())
        shutil.rmtree(ledger)
        old.rename(ledger)
        exclusive = lease.private.exclusive
        def fail_ledger(parent, name, data):
            if name.startswith("lease-"):
                raise OSError("synthetic crash before ledger publication")
            return exclusive(parent, name, data)
        with patch.object(lease.private, "exclusive", side_effect=fail_ledger):
            with self.assertRaisesRegex(ValueError, "reservation lease-.* held"):
                self.reserve()
        self.assertEqual(len(list(self.layout.scratch.iterdir())), 2)
        self.assertEqual(len(list(ledger.iterdir())), 1)
        with self.assertRaisesRegex(ValueError, "missing authoritative"):
            self.reserve()

    def test_unsupported_platform_holds_before_home_or_resolver(self):
        # Exercise the unsupported gate even on an x86-64 test runner.
        for mode in ("--plan", "--apply"):
            output = StringIO()
            argv = ["workspace_lease.py", "--bytes", str(self.request), "--json", mode]
            with patch.object(storage, "platform_info", return_value={"supported": False}), \
                 patch.object(Path, "home", side_effect=AssertionError("HOME probed")), \
                 patch.object(lease, "stage_layout", side_effect=AssertionError("resolver called")), \
                 patch.object(sys, "argv", argv), patch.object(sys, "stdout", output):
                self.assertEqual(lease.main(), 1)
            report = json.loads(output.getvalue())
            self.assertFalse(report["admitted"])
            self.assertIn("unsupported Linux platform", report["reason"])
            self.assertEqual(list(self.home.iterdir()), [])

    def test_actual_entrypoint_preview_apply(self):
        if not shutil.which("zsh"):
            self.skipTest("zsh not present")
        env = {**os.environ, "HOME": str(self.home), "XDG_CACHE_HOME": str(self.home / ".cache")}
        cmd = [str(ROOT / "bin/workspace"), "storage", "stage", "--bytes", str(self.request), "--json"]
        if not storage.platform_info()["supported"]:
            # A hosted ARM64 build target does not authorize this x86-64
            # reservation worker. Test the public held behavior instead.
            for mode in ("--plan", "--apply"):
                held = subprocess.run(cmd + [mode], env=env, capture_output=True, text=True)
                self.assertNotEqual(held.returncode, 0, held.stdout)
                report = json.loads(held.stdout)
                self.assertFalse(report["admitted"])
                self.assertIn("unsupported Linux platform", report["reason"])
                self.assertEqual(list(self.home.iterdir()), [])
            return
        a = subprocess.run(cmd, env=env, capture_output=True, text=True)
        self.assertEqual(a.returncode, 0, a.stderr)
        self.assertTrue(json.loads(a.stdout)["preview"])
        self.assertEqual(list(self.home.iterdir()), [])
        b = subprocess.run(cmd + ["--apply"], env=env, capture_output=True, text=True)
        self.assertEqual(b.returncode, 0, b.stderr)
        result = json.loads(b.stdout)
        self.assertFalse(result["preview"])
        self.assertEqual(list(Path(result["stage"]).iterdir()), [])

class DarwinStageHoldTests(unittest.TestCase):
    def test_darwin_stage_held_before_external_tool(self):
        zsh = shutil.which("zsh")
        if not zsh:
            self.skipTest("zsh not present")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            absent = root / "absent"
            traps = root / "traps"
            traps.mkdir()
            marker = root / "called"
            for name in ("python3", "git", "stat", "du", "find", "realpath", "uname"):
                p = traps / name
                p.write_text("#!/bin/sh\nprintf called > " + str(marker) + "\nexit 99\n")
                p.chmod(0o700)
            env = {**os.environ, "HOME": str(absent), "PATH": str(traps)}
            for option in ("--plan", "--apply"):
                run = subprocess.run([zsh, "-fc",
                    'OSTYPE=darwin; source "$1" storage stage --bytes 1048576 "$2"',
                    "fixture", str(ROOT / "bin/workspace"), option],
                    env=env, capture_output=True, text=True)
                self.assertNotEqual(run.returncode, 0)
                self.assertIn("held", run.stderr)
            self.assertFalse(absent.exists())
            self.assertFalse(marker.exists())


if __name__ == "__main__":
    unittest.main()
