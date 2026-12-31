"""Resource governor tests live only in synthetic HOME/temp fixtures."""
import contextlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "lib"))
import workspace_lease as lease
import workspace_resources as resource
import workspace_storage as storage


@unittest.skipUnless(sys.platform.startswith("linux"), "Linux admission only")
class ResourceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name).resolve() / "home"
        self.home.mkdir(mode=0o700)
        self.layout = lease.stage_layout(ROOT, self.home)
        self.boot = resource.current_boot()
        self.scope = {"device": 1, "inode": 2, "mount": 3}
        self.request = resource.MIB

    def sample(self, **kwargs):
        return {"boot_id": self.boot, "scope": self.scope.copy(), "sample_ns": time.monotonic_ns(),
                "host_available_bytes": 4 * 1024**3, "host_swap_used_bytes": 0,
                "cgroup_available_bytes": 2 * 1024**3,
                "host_some": 0, "host_full": 0, "cgroup_some": 0, "cgroup_full": 0, **kwargs}

    def test_native_mirror_exact_boundary_and_overflow(self):
        boundary = 1342242816
        self.assertTrue(resource.fits(boundary, lease.FREE_FLOOR, resource.DISK_UNMANAGED,
                                     536870912, 134217728, lease.ROOT_ALLOWANCE))
        self.assertFalse(resource.fits(boundary - 1, lease.FREE_FLOOR, resource.DISK_UNMANAGED,
                                      536870912, 134217728, lease.ROOT_ALLOWANCE))
        self.assertFalse(resource.fits(2**64 - 1, 2**64 - 1, 1))
        with self.assertRaises(ValueError):
            resource.fits(1, -1)

    def test_actual_remaining_bytes_and_fresh_free_space(self):
        first = lease.reserve(self.layout, "desktop", 4 * resource.MIB)
        path = Path(first["stage"]) / "synthetic"
        path.write_bytes(b"x" * resource.MIB)
        plan = lease.inspect(self.layout, "desktop", self.request)
        self.assertLess(plan["outstanding_unspent_bytes"], 4 * resource.MIB)
        self.assertEqual(plan["required_free_bytes"],
            lease.FREE_FLOOR + resource.DISK_UNMANAGED + plan["outstanding_unspent_bytes"]
            + self.request + lease.ROOT_ALLOWANCE)
        inv = storage.inventory
        observed = []
        def inventory(*args, **kwargs):
            value = inv(*args, **kwargs)
            observed.append(True)
            return value
        def free(_fd):
            self.assertTrue(observed, "free sampled before allocated consumption")
            return plan["required_free_bytes"]
        with patch.object(storage, "inventory", side_effect=inventory):
            with patch.object(lease, "free_bytes", side_effect=free):
                self.assertTrue(lease.inspect(self.layout, "desktop", self.request)["admitted"])
        with patch.object(lease, "free_bytes", return_value=plan["required_free_bytes"] - 1):
            with self.assertRaisesRegex(lease.AdmissionError, "filesystem space"):
                lease.inspect(self.layout, "desktop", self.request)
        self.assertEqual(path.stat().st_size, resource.MIB)

    def test_free_sample_bracket_holds_shrinking_and_growing_consumption(self):
        first = lease.reserve(self.layout, "desktop", 4 * resource.MIB)
        payload = Path(first["stage"]) / "synthetic"
        payload.write_bytes(b"x" * resource.MIB)
        plan = lease.inspect(self.layout, "desktop", self.request)
        old_boundary = plan["required_free_bytes"]

        for new_size in (0, 2 * resource.MIB):
            payload.write_bytes(b"x" * resource.MIB)
            called = []
            def changing_free(_fd):
                if not called:
                    called.append(True)
                    # Real allocation change inside the first free-space sample,
                    # after the original inventory and before the second scan.
                    payload.write_bytes(b"x" * new_size)
                return old_boundary
            with patch.object(lease, "free_bytes", side_effect=changing_free):
                with self.assertRaisesRegex(ValueError, "lease allocation changed"):
                    lease.inspect(self.layout, "desktop", self.request)
            self.assertTrue(called)
            self.assertEqual(payload.stat().st_size, new_size)
        # Stage remains intact; lower equal-allocation bracket sample governs.
        payload.write_bytes(b"x" * resource.MIB)
        with patch.object(lease, "free_bytes", side_effect=[old_boundary + resource.MIB, old_boundary - 1]):
            with self.assertRaisesRegex(lease.AdmissionError, "filesystem space"):
                lease.inspect(self.layout, "desktop", self.request)
        calls = []
        def changing_second(_fd):
            calls.append(True)
            if len(calls) == 2:
                payload.write_bytes(b"")
            return old_boundary
        with patch.object(lease, "free_bytes", side_effect=changing_second):
            with self.assertRaisesRegex(ValueError, "lease allocation changed"):
                lease.inspect(self.layout, "desktop", self.request)
        self.assertEqual(len(list(self.layout.scratch.iterdir())), 1)

        # Equal aggregate allocation is not enough: moving one MiB of
        # consumption between leases during a sample is also inconsistent.
        payload.write_bytes(b"x" * resource.MIB)
        second = lease.reserve(self.layout, "desktop", 4 * resource.MIB)
        other = Path(second["stage"]) / "synthetic"
        other.write_bytes(b"")
        calls = []
        def transfer_allocation(_fd):
            if not calls:
                payload.write_bytes(b"")
                other.write_bytes(b"x" * resource.MIB)
                calls.append(True)
            return 4 * 1024**3
        with patch.object(lease, "free_bytes", side_effect=transfer_allocation):
            with self.assertRaisesRegex(ValueError, "lease allocation changed"):
                lease.inspect(self.layout, "desktop", self.request)

    def test_pressure_unknown_stale_and_high_preview_no_writes(self):
        for sample in (self.sample(sample_ns=time.monotonic_ns() - resource.SAMPLE_NS - 1),
                       self.sample(sample_ns=time.monotonic_ns() + 10**9),
                       self.sample(host_some=1001), self.sample(cgroup_full=101)):
            with patch.object(resource, "sample_memory", return_value=sample):
                with self.assertRaises(lease.AdmissionError):
                    lease.reserve(self.layout, "desktop", self.request, memory_requested=self.request)
            self.assertEqual(list(self.home.iterdir()), [])
        with patch.object(resource, "sample_memory", side_effect=FileNotFoundError("masked fixture")):
            with self.assertRaisesRegex(lease.AdmissionError, "sample unavailable"):
                lease.reserve(self.layout, "desktop", self.request, memory_requested=self.request)
        self.assertEqual(list(self.home.iterdir()), [])

    def test_memory_immutable_commitment_and_scope(self):
        with patch.object(resource, "sample_memory", side_effect=self.sample):
            first = lease.reserve(self.layout, "desktop", self.request, memory_requested=700 * resource.MIB)
            self.assertTrue(first["memory_pressure_checked"])
            self.assertEqual(first["memory_reserved_bytes"], 700 * resource.MIB)
            self.assertEqual(first["lease_memory_reserved_bytes"], 700 * resource.MIB)
            with self.assertRaisesRegex(lease.AdmissionError, "unreserved memory"):
                lease.reserve(self.layout, "desktop", self.request, memory_requested=700 * resource.MIB)
        with patch.object(resource, "sample_memory", side_effect=lambda: self.sample(scope={"device": 1, "inode": 9, "mount": 3})):
            with self.assertRaisesRegex(lease.AdmissionError, "scope changed"):
                lease.inspect(self.layout, "desktop", self.request, memory_requested=self.request)
        receipt = Path(first["stage"]).parent / lease.RECEIPT
        changed = json.loads(receipt.read_text());changed["memory_reserved_bytes"] = self.request
        receipt.write_text(json.dumps(changed))
        with patch.object(resource, "sample_memory", side_effect=self.sample):
            with self.assertRaisesRegex(ValueError, "authoritative lease"):
                lease.reserve(self.layout, "desktop", self.request, memory_requested=self.request)
        self.assertEqual(len(list(self.layout.scratch.iterdir())), 1)

    def test_unknown_legacy_memory_and_boot_change_hold(self):
        first = lease.reserve(self.layout, "desktop", self.request)
        with patch.object(resource, "sample_memory", side_effect=AssertionError("unknown commitments sampled")):
            with self.assertRaisesRegex(lease.AdmissionError, "unknown memory commitment"):
                lease.reserve(self.layout, "desktop", self.request, memory_requested=self.request)
        with patch.object(resource, "current_boot", return_value="00000000-0000-0000-0000-000000000000"):
            with self.assertRaisesRegex(ValueError, "boot identity changed"):
                lease.reserve(self.layout, "desktop", self.request)
        self.assertTrue(Path(first["stage"]).is_dir())

    def test_pressure_resampled_under_lock_and_after_publish(self):
        samples = [self.sample(), self.sample(host_some=1001)]
        # First read-only check passes, exclusive lock check must sample again.
        with patch.object(resource, "sample_memory", side_effect=samples):
            with self.assertRaisesRegex(lease.AdmissionError, "pressure too high"):
                lease.reserve(self.layout, "desktop", self.request, memory_requested=self.request)
        self.assertEqual(list(self.layout.scratch.iterdir()), [])
        self.assertEqual(list((lease.fixed_scope(self.layout) / lease.LEDGER).iterdir()), [])
        # Post-publication failure retains commitment instead of cleanup.
        samples = [self.sample(), self.sample(), self.sample(cgroup_full=101)]
        with patch.object(resource, "sample_memory", side_effect=samples):
            with self.assertRaisesRegex(ValueError, "held; inspect retained"):
                lease.reserve(self.layout, "desktop", self.request, memory_requested=self.request)
        self.assertEqual(len(list(self.layout.scratch.iterdir())), 1)
        self.assertEqual(len(list((lease.fixed_scope(self.layout) / lease.LEDGER).iterdir())), 1)

    def test_parallel_memory_reservations_serialize(self):
        # Independent processes, real persistent flock, deterministic memory
        # samples only in the tests (no CLI/environment override).
        script = r'''
import json,os,pathlib,sys,time
from unittest.mock import patch
root=pathlib.Path(sys.argv[1]);home=pathlib.Path(sys.argv[2])
sys.path.insert(0,str(root/"lib"))
import workspace_lease as l
import workspace_resources as r
def sample():
 return {"boot_id":r.current_boot(),"scope":{"device":1,"inode":2,"mount":3},"sample_ns":time.monotonic_ns(),
 "host_available_bytes":4*1024**3,"host_swap_used_bytes":0,"cgroup_available_bytes":2*1024**3,
 "host_some":0,"host_full":0,"cgroup_some":0,"cgroup_full":0}
try:
 with patch.object(r,"sample_memory",side_effect=sample):
  report=l.reserve(l.stage_layout(root,home),"desktop",r.MIB,memory_requested=700*r.MIB)
 print(json.dumps({"admitted":report["admitted"]}))
except (OSError,ValueError) as e:
 print(json.dumps({"admitted":False,"reason":str(e)}))
'''
        procs = [subprocess.Popen([sys.executable, "-I", "-B", "-c", script, str(ROOT), str(self.home)],
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for _ in range(4)]
        rows = []
        for proc in procs:
            out, err = proc.communicate(timeout=30)
            self.assertEqual(proc.returncode, 0, err)
            rows.append(json.loads(out))
        self.assertEqual(sum(row["admitted"] for row in rows), 1, rows)
        with patch.object(resource, "sample_memory", side_effect=self.sample):
            report = lease.inspect(self.layout, "desktop", self.request, memory_requested=self.request)
        self.assertEqual(report["existing_reservations"], 1)
        self.assertEqual(report["memory_reserved_bytes"], 700 * resource.MIB)

    def test_full_sampler_visible_hierarchy_and_partial_controller(self):
        # Real descriptor reads on a disposable synthetic kernel tree;
        # mock only the fixed kernel-root selector and boot identity.
        proc = self.home / "fixture-proc"
        cg = self.home / "fixture-cgroup"
        for path in (proc / "pressure", proc / str(os.getpid()), cg / "slice/job"):
            path.mkdir(parents=True)
        (proc / "meminfo").write_text("MemTotal: 8388608 kB\nMemAvailable: 4194304 kB\nSwapTotal: 1024 kB\nSwapFree: 512 kB\n")
        membership = proc / str(os.getpid()) / "cgroup"
        membership.write_text("0::/slice/job\n")
        psi = "some avg10=0.50 avg60=0.00 avg300=0.00 total=1\nfull avg10=0.10 avg60=0.00 avg300=0.00 total=1\n"
        (proc / "pressure/memory").write_text(psi)
        for node in (cg, cg / "slice", cg / "slice/job"):
            (node / "memory.pressure").write_text(psi)
        for node, current, maximum, high in (
                (cg / "slice", 512, 4096, 2048),
                (cg / "slice/job", 256, 4096, 3072)):
            for key, value in (("memory.current", current), ("memory.max", maximum), ("memory.high", high)):
                (node / key).write_text(str(value * resource.MIB) + "\n")
        @contextlib.contextmanager
        def kernel_root(path, fs, mounts):
            target = proc if path == "/proc" else cg
            fd = os.open(target, os.O_RDONLY | os.O_DIRECTORY)
            try:
                yield fd, storage.mount_id(fd)
            finally:
                os.close(fd)
        with patch.object(resource, "kernel_root", side_effect=kernel_root), patch.object(resource, "current_boot", return_value=self.boot):
            sample = resource.sample_memory()
            self.assertEqual(sample["cgroup_available_bytes"], 1536 * resource.MIB)
            self.assertEqual(sample["host_available_bytes"], 4 * 1024**3)
            self.assertEqual(sample["host_swap_used_bytes"], 512 * 1024)
            self.assertEqual((sample["host_some"], sample["cgroup_full"]), (50, 10))
            self.assertEqual(sample["scope"]["inode"], (cg / "slice/job").stat().st_ino)
            # Ancestor pressure can be driven by a sibling invisible to leaf PSI.
            ancestor = cg / "slice/memory.pressure"
            high = psi.replace("avg10=0.50", "avg10=25.00").replace("avg10=0.10", "avg10=10.00")
            ancestor.write_text(high)
            sample = resource.sample_memory()
            self.assertEqual((sample["cgroup_some"], sample["cgroup_full"]), (2500, 1000))
            with self.assertRaisesRegex(ValueError, "pressure too high"):
                resource.memory_gate(sample, self.boot, None, 0, self.request, 0)
            ancestor.unlink()
            with self.assertRaises(FileNotFoundError):
                resource.sample_memory()
            ancestor.write_text(psi.splitlines()[0] + "\n")
            with self.assertRaisesRegex(ValueError, "memory pressure unavailable"):
                resource.sample_memory()
            ancestor.write_text(psi)
            # The visible root also cannot be omitted just because it lacks
            # explicit memory controller limits.
            root_pressure = cg / "memory.pressure"
            root_pressure.unlink()
            with self.assertRaises(FileNotFoundError):
                resource.sample_memory()
            root_pressure.write_text(psi)
            # A visible root with only part of the memory controller is unknown.
            partial = cg / "memory.current"
            partial.write_text("0\n")
            with self.assertRaisesRegex(ValueError, "partial cgroup"):
                resource.sample_memory()
            partial.unlink()
            # No finite limit can never be treated like infinite memory.
            for name in ("slice/memory.max", "slice/memory.high", "slice/job/memory.max", "slice/job/memory.high"):
                (cg / name).write_text("max\n")
            with self.assertRaisesRegex(ValueError, "finite visible"):
                resource.sample_memory()

    def test_kernel_parsers_and_memory_limits(self):
        self.assertEqual(resource.parse_meminfo("MemTotal: 100 kB\nMemAvailable: 70 kB\nSwapTotal: 10 kB\nSwapFree: 4 kB")["MemAvailable"], 71680)
        with self.assertRaises(ValueError):
            resource.parse_meminfo("MemTotal: 100 kB\nMemAvailable: 70 kB")
        pressure = "some avg10=10.00 avg60=0.00 avg300=0.00 total=123\nfull avg10=1.00 avg60=0.00 avg300=0.00 total=2\n"
        self.assertEqual(resource.parse_pressure(pressure), {"some": 1000, "full": 100})
        with self.assertRaises(ValueError):
            resource.parse_pressure(pressure.replace("avg10=10.00", "avg10=NaN"))
        self.assertEqual(resource.cgroup_parts("0::/user.slice/job.scope\n"), ["user.slice", "job.scope"])
        for path in ("0::/../else\n", "0:://other\n", "1:memory:/job\n"):
            with self.assertRaises(ValueError):
                resource.cgroup_parts(path)
        self.assertIsNone(resource.finite_limit("max\n"))
        self.assertEqual(resource.finite_limit("1024\n"), 1024)
        sample = self.sample(cgroup_available_bytes=1879048192, host_some=1000, cgroup_full=100)
        self.assertEqual(resource.memory_gate(sample, self.boot, None, 536870912, 536870912, 0), self.scope)
        with self.assertRaisesRegex(ValueError, "unreserved memory"):
            resource.memory_gate(self.sample(cgroup_available_bytes=1879048191), self.boot,
                                 None, 536870912, 536870912, 0)


if __name__ == "__main__":
    unittest.main()
