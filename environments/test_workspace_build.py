"""Synthetic homes only. Never contact a live agent, device or service."""
from dataclasses import replace
import json
import os
from pathlib import Path
import select
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "lib"))
import workspace_build as build
import workspace_darwin as mac
import workspace_jobs as jobs
import workspace_lease as lease

GIB = 1024**3
REQUEST = dict(memory_reserved_bytes=GIB, reserved_bytes=GIB // 2,
               min_free=100 * 10**9, max_jobs=2)
MAC = sys.platform == "darwin" and os.uname().machine == "arm64"


def normal():
    return mac.Sample(time.monotonic_ns(), 16 * GIB, 6 * GIB, 1, GIB, 100, GIB, 8, GIB, 0)


class ManagedEntrypointTests(unittest.TestCase):
    def test_build_core_requires_policy_before_resolving_launcher(self):
        # Exercise the actual isolated bootstrap with synthetic policy failures.
        # Neither an unverified set nor a failed readback may reach realpath.
        launcher = (ROOT / "bin/build-core").read_text()
        managed = launcher.split("\nfi\n", 1)[0]
        self.assertNotIn(":A", managed)
        self.assertNotIn(":P", managed)
        code = managed.split("-I -S -B -c '", 1)[1].split("\n' ", 1)[0]
        for setter, readback in ((-1, 1), (0, -1), (0, 0)):
            with self.subTest(setter=setter, readback=readback), \
                    patch("ctypes.CDLL") as library, \
                    patch("os.path.realpath") as resolve, patch("os.execv") as execute, \
                    patch.object(sys, "argv", ["-c", "never/open"]):
                library.return_value.setiopolicy_np.return_value = setter
                library.return_value.getiopolicy_np.return_value = readback
                with self.assertRaisesRegex(SystemExit, "no-materialization"):
                    exec(code, {})
                resolve.assert_not_called()
                execute.assert_not_called()

    @unittest.skipUnless(MAC, "Darwin policy")
    def test_managed_entrypoint_preserves_symlink_target_and_options(self):
        with tempfile.TemporaryDirectory(prefix="managed space ") as tmp:
            root = Path(tmp).resolve()
            target = root / "bin" / "build-core"
            target.parent.mkdir()
            target.write_bytes((ROOT / "bin/build-core").read_bytes())
            target.chmod(0o700)
            # Simulate only the command boundary. No build or user state.
            workspace = target.parent / "workspace"
            workspace.write_text("#!/bin/zsh -f\nprintf '%s\\0' \"$@\"\n")
            workspace.chmod(0o700)
            link = root / "indirect launcher"
            link.symlink_to(target.relative_to(root))
            args = ["--memory-mib", "256", "--wait-seconds", "0"]
            result = subprocess.run([link, "--managed", *args], cwd=root,
                                    env={"HOME": tmp, "PATH": "/usr/bin:/bin"},
                                    capture_output=True, timeout=15, check=True)
            self.assertEqual(result.stdout.decode().split("\0"),
                             ["run", *args, "--", str(target), ""])


class PlannerTests(unittest.TestCase):
    def test_retry_caps_only_sustained_resource_holds(self):
        for reason, limit in (("disk", 5), ("memory", 2), ("pressure", 2),
                              ("scratch", 2), ("overrun", 2)):
            delays = [build.retry_delay(reason, i) for i in (0, 1, 2, 3, 4, 100000)]
            self.assertEqual(delays, [0.4, 0.8, 1.6, min(3.2, limit), limit, limit])
        for reason in ("slots", "build finishing", "initialization busy", "unknown"):
            self.assertEqual(build.retry_delay(reason, 15), 0.4)

    def test_retry_observes_deadline_and_pending_signal(self):
        clock = [15.0]
        cancelled = []

        def advance(duration):
            self.assertGreater(duration, 0)
            self.assertLessEqual(duration, 0.2)
            clock[0] += duration

        with patch.object(build.time, "monotonic", side_effect=lambda: clock[0]), \
             patch.object(build.time, "sleep", side_effect=advance):
            build.wait_for_retry(5, 15.31, cancelled)
            self.assertAlmostEqual(clock[0], 15.31)
            build.wait_for_retry(5, 14.0, cancelled)
            self.assertAlmostEqual(clock[0], 15.31)
            cancelled.append(signal.SIGTERM)
            build.wait_for_retry(5, 25.0, cancelled)
            self.assertAlmostEqual(clock[0], 15.31)

    def test_retry_resets_on_reason_change_and_never_starts_after_timeout(self):
        clock = [0.0]
        seen = []
        reasons = iter(["disk", "disk", "memory", "disk", "disk", "disk", "disk", "disk"])

        def held(*args):
            seen.append(round(clock[0], 2))
            raise build.CapacityHold(next(reasons), str(len(seen)))

        def advance(duration):
            clock[0] += duration

        with patch.dict(os.environ, {"WORKSPACE_LEASE": ""}), \
             patch.object(mac, "protect"), patch.object(mac, "layout"), patch.object(mac, "sample"), \
             patch.object(build, "launch", side_effect=held), patch.object(build, "say") as output, \
             patch.object(build.signal, "signal"), patch.object(build.time, "monotonic", side_effect=lambda: clock[0]), \
             patch.object(build.time, "sleep", side_effect=advance):
            self.assertEqual(build.run(build.options(["--wait-seconds", "8", "--", "never"])), 75)
        self.assertEqual(seen, [0.12, 0.64, 1.56, 2.08, 2.6, 3.52, 5.24])
        self.assertAlmostEqual(clock[0], 8)
        self.assertEqual([c.args[0] for c in output.call_args_list],
                         ["queued: disk (1)", "queued: memory (3)", "build held: disk (7)"])

    def test_retry_cancellation_interrupts_an_extended_wait(self):
        clock = [0.0]
        cancelled = []

        def signal_after_first_slice(duration):
            clock[0] += duration
            cancelled.append(signal.SIGTERM)

        with patch.object(build.time, "monotonic", side_effect=lambda: clock[0]), \
             patch.object(build.time, "sleep", side_effect=signal_after_first_slice):
            build.wait_for_retry(5, 10, cancelled)
        self.assertLessEqual(clock[0], 0.2)
        self.assertEqual(cancelled, [signal.SIGTERM])

    def test_bad_or_missing_telemetry_is_never_admitted(self):
        first = normal()
        build.fresh(first, normal())
        for sample in [None, replace(normal(), time_ns=0), replace(normal(), swapouts=99),
                       replace(normal(), swap=-1), replace(normal(), free=7*GIB), replace(normal(), vm_busy=2),
                       replace(normal(), pressure=True), replace(normal(), compressor=17*GIB),
                       replace(normal(), time_ns=time.monotonic_ns() + 10**10),
                       replace(normal(), available=17 * GIB), replace(normal(), physical=1),
                       replace(normal(), cores=0)]:
            with self.assertRaises(mac.Unavailable):
                build.fresh(first, sample)
        with patch.object(mac, "_native", None):
            with self.assertRaises(mac.Unavailable):
                mac.sample()
            with self.assertRaises(mac.Unavailable):
                mac.group(2, 3)

    def test_refuse_missing_or_malformed_policy(self):
        with patch.object(build.subprocess, "run", side_effect=FileNotFoundError()):
            with self.assertRaisesRegex(ValueError, "unavailable"):
                build.policy([])
        with patch.object(build.subprocess, "run",
                          return_value=subprocess.CompletedProcess([], 0, b"admit\nextra\n")):
            with self.assertRaisesRegex(ValueError, "invalid"):
                build.policy([])

    def test_full_pool_waits_without_traversing_active_scratch(self):
        job = jobs.Job("fixture", dict(REQUEST, max_jobs=1), {}, {})
        with patch.object(jobs, "measure", side_effect=AssertionError("active scan")):
            with self.assertRaisesRegex(mac.Unavailable, "slots"):
                build.gate(REQUEST, [job], 0, None, 0, normal())

    def test_only_generated_paths_are_disposable(self):
        digest = "a" * 64
        for name in ("db/k2-objects/note", "db/k2-cache/private.py", "tmp/myrepo/.git/file.tmp",
                     "db/k2-tests/cohort/output.bin", "db/k2/lost.txt", "db/k2/journal.log",
                     "home/archive", "cache/blood/objs/project.o", "tmp/opencode/run/report.tmp",
                     "tmp/.bun-0-not-a-hash.dylib", "db/k2-cache/selected-build/extra/memo.a"):
            self.assertFalse(jobs.disposable(tuple(name.split("/"))), name)
        for name in ("db/k2-cache/memo.a", "tmp/opencode/stage.tmp", "db/k2/owner.info",
                     f"cache/blood/objs/o{digest}.o", f"tmp/.bun-{os.geteuid()}-{digest[:16]}.dylib"):
            self.assertTrue(jobs.disposable(tuple(name.split("/"))), name)

    def test_only_empty_generated_run_locks_are_disposable(self):
        key = "a" * 64
        for name in ("cursor-build.lock", key + ".lock"):
            parts = ("db", "run", name)
            self.assertTrue(jobs.disposable(parts, size=0))
            self.assertFalse(jobs.disposable(parts))
            self.assertFalse(jobs.disposable(parts, size=1))
            self.assertFalse(jobs.disposable(("tmp", "run", name), size=0))
        for name in ("save.lock", key[1:] + ".lock", key + ".lock.bak", "cursor-build"):
            self.assertFalse(jobs.disposable(("db", "run", name), size=0))

    def test_standalone_cache_names_are_exact(self):
        key = "c" * 64
        for name in ("db/k2-staged-checkout", "db/k2-cache/staged-sites",
                     "db/k2-objects/scan-table.v22.release",
                     f"db/k2-objects/shard-history-{key[:16]}-{key[16:32]}.v2",
                     "cache/blood/toolchain/derived/cc-identity.v5.cache",
                     f"cache/blood/toolchain/std-archive/std-archive-{key}.v2.memo",
                     "db/k2-cache/staged-checkout.index", "db/k2-cache/staged-catalog",
                     "db/k2-cache/staged-checkout.pack", "db/k2-cache/evidence-pin",
                     "db/k2-cache/build/cursor/objects", "db/k2-cache/build/selection.index",
                     f"db/k2-cache/build/presentations-v2/{key}", f"db/k2-objects/entry-unit-{key}.v3",
                     "db/k2-tests/cohort/spare/intern.a", "db/k2-tests/bundle/cohort/memo.a",
                     f"db/k2-tests/bundle/cohort/close-cache/n-{key}-4-{key}.bin"):
            self.assertTrue(jobs.disposable(tuple(name.split("/"))), name)
            for near in (name + ".bak", name + "/result.log", "home/" + name):
                self.assertFalse(jobs.disposable(tuple(near.split("/"))), near)
        for name in ("db/k2-cache/build/cursor/source.blood", "db/k2-cache/evidence.txt",
                     "db/k2-objects/scan-table.v22", "db/k2-objects/scan-table.v23.release",
                     f"db/k2-objects/shard-history-{key[:16]}-{key[16:32]}.v4",
                     f"db/k2-objects/shard-history-{key[:15]}-{key[16:32]}.v2",
                     "cache/blood/toolchain/derived/cc-identity.v7.cache",
                     "db/k2-cache/staged-source", "db/k2-tests/bundle/cohort/save.a",
                     "db/k2-tests/cohort/spare/project.a", "db/k2-objects/entry-unit-note.v3"):
            self.assertFalse(jobs.disposable(tuple(name.split("/"))), name)

    @unittest.skipUnless(mac.PLANNER.is_file(), "run bin/build-core first")
    def test_host_pressure_swap_growth_and_remaining_memory(self):
        first = normal()
        with patch.object(lease, "free_bytes", return_value=200 * 10**9):
            for update, reason in [({"pressure": 2}, "pressure"), ({"pressure": 0}, "pressure"),
                                   ({"swap": GIB+1}, "pressure"), ({"swapouts": 101}, "pressure"),
                                   ({"available": 2*GIB-1}, "memory")]:
                with patch.object(mac, "sample", side_effect=lambda: replace(normal(), **update)):
                    with self.assertRaisesRegex(mac.Unavailable, reason):
                        build.gate(REQUEST, [], 0, None, 0, first)
            job = jobs.Job("fixture", REQUEST, {}, {})
            # Existing 1 GiB commitment, 768 MiB resident. Account the
            # outstanding 256 MiB and no credit for shared disk blocks.
            with patch.object(mac, "sample", side_effect=lambda: replace(normal(), available=9*GIB//4)), \
                    patch.object(jobs, "measure", return_value=jobs.Usage(GIB//4, 0)), \
                    patch.object(jobs, "group", return_value=mac.Group(1, 3*GIB//4, 3*GIB//4, 0)):
                build.gate(REQUEST, [job], 0, None, 0, first)
                with patch.object(jobs, "group", return_value=mac.Group(1, 3*GIB//4, 0, 0)):
                    with self.assertRaisesRegex(mac.Unavailable, "memory"):
                        build.gate(REQUEST, [job], 0, None, 0, first)
                with patch.object(jobs, "group", return_value=mac.Group(1, GIB+1, 0, 0)):
                    with self.assertRaisesRegex(mac.Unavailable, "overrun"):
                        build.gate(REQUEST, [job], 0, None, 0, first)

    @unittest.skipUnless(mac.PLANNER.is_file(), "run bin/build-core first")
    def test_floor_and_private_disk_credit(self):
        job = jobs.Job("fixture", REQUEST, {}, {})
        with patch.object(mac, "sample", side_effect=normal), \
                patch.object(jobs, "group", return_value=mac.Group(1, 1, 1, 0)), \
                patch.object(lease, "free_bytes", return_value=101 * 10**9):
            with patch.object(jobs, "measure", return_value=jobs.Usage(GIB//4, GIB//4)):
                build.gate(REQUEST, [job], 0, None, 0, normal())
            with patch.object(jobs, "measure", return_value=jobs.Usage(GIB//4, 0)):
                with self.assertRaisesRegex(build.CapacityHold, "101.00 GB free, 100 GB floor, 512 MiB"):
                    build.gate(REQUEST, [job], 0, None, 0, normal())
            with patch.object(lease, "free_bytes", return_value=100 * 10**9):
                with self.assertRaisesRegex(build.CapacityHold, "100 GB floor"):
                    build.gate(dict(REQUEST, min_free=40*10**9), [], 0, None, 0, normal())

    def test_non_mac_no_worker(self):
        if sys.platform == "darwin":
            self.skipTest("non-macOS guard")
        result = subprocess.run([ROOT / "bin/workspace", "run", "--", "false"], capture_output=True)
        self.assertEqual(result.returncode, 2)
        self.assertIn(b"macOS", result.stderr)


# Pin observations only in the subprocess tests: shared CI runners can have
# <40 GB free. They still exercise real Mach process groups, APFS, ACLs,
# multiple interpreters, the compiled planner and the actual exec gate.
DRIVER = """
import os, sys, time
sys.path.insert(0, sys.argv.pop(1))
import workspace_build as b
b.lease.free_bytes = lambda fd: 200 * 10**9
def sample():
    if os.path.exists('missing'):
        raise b.mac.Unavailable('missing observation')
    pressure = 2 if os.path.exists('pressure') else 1
    vm = int(os.path.exists('vm'))
    return b.mac.Sample(time.monotonic_ns(), 16<<30, 6<<30, pressure, 0, 0, 0, 8, 1<<30, vm)
b.mac.sample = sample
sys.exit(b.main())
"""

WAIT = """
from pathlib import Path
import os, sys
root = Path(os.environ['TMPDIR'])
(root/'opencode').mkdir()
(root/'opencode'/'build.tmp').write_bytes(b'a'*65536)
print(os.environ['WORKSPACE_LEASE'], flush=True)
sys.stdin.readline()
print('done', flush=True)
"""


@unittest.skipUnless(MAC, "native Apple Silicon worker")
class ManagedTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name).resolve()
        self.env = dict(PATH=os.environ["PATH"], HOME=str(self.home), TMPDIR=str(self.home))
        mac.protect()
        self.layout = mac.layout(str(self.home))
        self.scratch = self.layout.scratch
        self.ledger = lease.fixed_scope(self.layout) / lease.LEDGER
        self.cmd = [sys.executable, "-I", "-B", "-S", "-c", DRIVER, str(ROOT / "lib")]

    def spawn(self, *opts, code=WAIT):
        p = subprocess.Popen([*self.cmd, *opts, "--", sys.executable, "-I", "-B", "-c", code],
            cwd=self.home, env=self.env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, text=True)
        self.addCleanup(self.stop, p)
        return p

    @staticmethod
    def stop(p):
        if not p.stdin.closed:
            p.stdin.close()
        if p.poll() is None:
            p.wait(timeout=15)
        p.stdout.close()
        p.stderr.close()

    def ready(self, p):
        self.assertTrue(select.select([p.stdout], [], [], 15)[0], "no build started")
        name = p.stdout.readline().strip()
        if not name:
            self.fail(p.stderr.read())
        self.assertRegex(name, r"^lease-[0-9a-f]{32}$")
        return name

    def finished(self, p, expected=0):
        out, err = p.communicate(timeout=20)
        self.assertEqual(p.returncode, expected, err)
        return out, err

    def test_native_guard_kernel_and_apfs(self):
        sample = mac.sample()
        self.assertGreater(sample.physical, sample.available)
        self.assertGreater(sample.cores, 0)
        with lease.private.directory(str(self.home)) as fd:
            self.assertGreater(mac.mount_id(fd), 0)
        with patch.object(mac, "_native", None):
            with self.assertRaises(ValueError):
                mac.layout(str(self.home))
        self.assertFalse(self.scratch.exists())

    def test_vm_probe_recognizes_same_user_helper_name(self):
        # A private pipe fixture exercises proc_name; no virtualization.
        helper = self.home / "vfkit"
        source = b'#include <unistd.h>\nint main(void){char c; write(1,"ready\\n",6); read(0,&c,1); return 0;}\n'
        subprocess.run(["cc", "-o", helper, "-x", "c", "-"], input=source, check=True)
        with subprocess.Popen([helper], stdin=subprocess.PIPE, stdout=subprocess.PIPE) as p:
            try:
                self.assertTrue(select.select([p.stdout], [], [], 5)[0])
                self.assertEqual(p.stdout.readline(), b"ready\n")
                self.assertEqual(mac.sample().vm_busy, 1)
            finally:
                p.stdin.close()
                p.wait(timeout=5)

    def test_simultaneous_starts_one_slot_then_next(self):
        first, second = [self.spawn("--max-jobs", "1") for _ in range(2)]
        readable = select.select([first.stdout, second.stdout], [], [], 15)[0]
        self.assertEqual(len(readable), 1)
        if second.stdout in readable:
            first, second = second, first
        a = self.ready(first)
        self.assertEqual(select.select([second.stdout], [], [], .65)[0], [])
        self.assertEqual([p.name for p in self.scratch.iterdir()], [a])
        self.finished(first)
        b = self.ready(second)
        self.assertNotEqual(a, b)
        self.finished(second)
        self.assertEqual(list(self.scratch.iterdir()), [])
        self.assertEqual(len(list(self.ledger.glob("release-*.json"))), 2)

    def test_missing_telemetry_and_pressure_never_grant_permission(self):
        missing = self.home / "missing"
        missing.touch()
        _, err = self.finished(self.spawn("--wait-seconds", "0",
            code="open('should-not-start', 'w').close()"), 75)
        self.assertIn("missing observation", err)
        self.assertFalse((self.home / "should-not-start").exists())
        self.assertFalse(self.scratch.exists())
        missing.unlink()
        pressure = self.home / "pressure"
        pressure.touch()
        p = self.spawn("--wait-seconds", "10")
        self.assertTrue(select.select([p.stderr], [], [], 10)[0])
        self.assertIn("queued: pressure", p.stderr.readline())
        self.assertFalse(self.scratch.exists())
        pressure.unlink()
        self.ready(p)
        self.finished(p)
        self.assertEqual(list(self.scratch.iterdir()), [])

    def test_parallel_isolation_and_queue_timeout(self):
        a, b = self.spawn(), self.spawn()
        names = {self.ready(a), self.ready(b)}
        self.assertEqual(len(names), 2)
        third = self.spawn("--wait-seconds", "0", code="open('bad', 'w').close()")
        self.finished(third, 75)
        self.assertFalse((self.home / "bad").exists())
        self.finished(a)
        self.finished(b)
        self.assertEqual(list(self.scratch.iterdir()), [])

    def test_new_vm_holds_overlap_even_before_pressure_rises(self):
        active = self.spawn()
        self.ready(active)
        vm = self.home / "vm"
        vm.touch()
        _, err = self.finished(self.spawn("--wait-seconds", "0"), 75)
        self.assertIn("slots", err)
        self.assertIsNone(active.poll())
        vm.unlink()
        partner = self.spawn()
        self.ready(partner)
        self.finished(partner)
        self.finished(active)

    def test_live_writer_invalidates_sample_without_retiring_job(self):
        worker = self.spawn()
        name = self.ready(worker)
        with lease.admission_lock(self.layout) as bound:
            live, _ = jobs.snapshot(self.layout, bound)
            for error in (FileNotFoundError(), ValueError("scratch file changed")):
                with patch.object(jobs, "inventory", side_effect=error):
                    with self.assertRaisesRegex(mac.Unavailable, "observation incomplete"):
                        jobs.measure(bound, live[0], jobs.Budget())
            self.assertTrue((self.scratch / name / "work/tmp/opencode/build.tmp").exists())
        self.finished(worker)
        self.assertEqual(list(self.scratch.iterdir()), [])

    def test_queued_cancellation_never_executes(self):
        first = self.spawn("--max-jobs", "1")
        name = self.ready(first)
        queued = self.spawn(code="open('should-not-start', 'w').close()")
        self.assertTrue(select.select([queued.stderr], [], [], 10)[0])
        self.assertIn("queued", queued.stderr.readline())
        queued.terminate()
        self.finished(queued, 143)
        self.assertFalse((self.home / "should-not-start").exists())
        self.assertTrue((self.scratch / name).is_dir())
        self.finished(first)

    def test_cancellation_reaps_only_its_session(self):
        a, b = self.spawn(), self.spawn()
        one, two = self.ready(a), self.ready(b)
        a.send_signal(signal.SIGTERM)
        # Keep stdin open: EOF would let the fixture exit before relay.
        a.wait(timeout=10)
        self.finished(a, 143)
        self.assertFalse((self.scratch / one).exists())
        self.assertTrue((self.scratch / two).exists())
        self.finished(b)

    def test_supervisor_crash_does_not_free_live_group(self):
        p = self.spawn("--max-jobs", "1")
        name = self.ready(p)
        p.kill()  # test supervisor only
        p.wait(timeout=5)
        live, _ = build.drain(self.layout)
        self.assertEqual([j.name for j in live], [name])
        self.finished(self.spawn("--wait-seconds", "0"), 75)
        p.stdin.close()
        self.assertEqual(p.stdout.read().strip(), "done")
        self.assertEqual(build.drain(self.layout), ([], 0))
        self.assertEqual(list(self.scratch.iterdir()), [])

    def test_leader_exit_held_while_child_in_group_survives(self):
        p = self.spawn("--max-jobs", "1", code="""
import os, sys, time
print(os.environ['WORKSPACE_LEASE'], flush=True)
if os.fork():
    os._exit(0)
# The remaining group member deliberately closes the inherited lock.
os.closerange(3, 1024)
sys.stdin.readline()
print('survivor done', flush=True)
""")
        name = self.ready(p)
        self.assertEqual(p.wait(timeout=10), 0)
        live, _ = build.drain(self.layout)
        self.assertEqual([j.name for j in live], [name])
        self.finished(self.spawn("--wait-seconds", "0"), 75)
        p.stdin.close()
        self.assertEqual(p.stdout.read().strip(), "survivor done")
        self.assertEqual(build.drain(self.layout), ([], 0))
        self.assertFalse((self.scratch / name).exists())

    def test_child_crash_and_nonzero_status(self):
        self.finished(self.spawn(code=WAIT.split("sys.stdin")[0] +
                                   "os.kill(os.getpid(), 9)"), 137)
        self.finished(self.spawn(code="raise SystemExit(11)"), 11)
        self.assertEqual(list(self.scratch.iterdir()), [])

    def test_reused_process_identity_does_not_prove_death(self):
        p = self.spawn()
        name = self.ready(p)
        r = json.loads((self.scratch / name / lease.RECEIPT).read_bytes())
        with self.assertRaises(mac.Unavailable):
            mac.group(r["pgid"], r["start"] + 1)
        self.assertEqual(mac.group(r["pgid"], r["start"]).count, 1)
        self.finished(p)

    def test_memory_overrun_holds_next_job_without_killing_first(self):
        p = self.spawn("--memory-mib", "64", code="buf = b'x' * (96 << 20)\n" + WAIT)
        name = self.ready(p)
        _, err = self.finished(self.spawn("--wait-seconds", "0",
            code="open('should-not-start', 'w').close()"), 75)
        self.assertIn("overrun", err)
        self.assertFalse((self.home / "should-not-start").exists())
        self.assertTrue((self.scratch / name).exists())
        self.assertIsNone(p.poll())
        # Keep the fixture live through a supervisor sampling interval.
        self.assertFalse(select.select([p.stdout], [], [], .5)[0])
        out, err = self.finished(p, 75)
        self.assertIn("done", out)
        self.assertIn("overrun", err)
        self.assertEqual(list(self.scratch.iterdir()), [])

    def test_private_synthetic_home_and_test_logs(self):
        code = """
import os
from pathlib import Path
tmp = Path(os.environ['TMPDIR'])
assert tmp == Path(os.environ['TEMP']) == Path(os.environ['TMP'])
assert tmp.parent == Path.home().parent
assert os.environ['BLOOD_JOBS'] == '3'
assert os.environ['BLOOD_JOBSERVER'] == 'auto'
assert os.environ['BLOOD_JOBSERVER_SLOTS'] == '6'
assert os.environ['MAKEFLAGS'] == '-j1'
assert Path(os.environ['BLOOD_CACHE_DIR']).parent == Path(os.environ['XDG_CACHE_HOME'])
assert tmp.stat().st_mode & 0o777 == 0o700
reports = Path(os.environ['BLOOD_DB']) / 'test-runs'
reports.mkdir()
(reports/'run-000001.json').write_text('report')
Path('output').write_text('deliverable')
"""
        self.finished(self.spawn("--isolated-home", code=code))
        self.assertEqual(list(self.scratch.iterdir()), [])
        self.assertEqual((self.home / "output").read_text(), "deliverable")
        self.assertEqual(next(self.home.glob(".local/state/workstation/build-reports/*/*.json")).read_text(),
                         "report")

    def test_run_locks_with_data_hold_the_whole_job(self):
        code = """
import os
from pathlib import Path
run = Path(os.environ['BLOOD_DB']) / 'run'
run.mkdir()
(run / ('a'*64 + '.lock')).touch()
(run / 'cursor-build.lock').write_bytes(DATA)
"""
        self.finished(self.spawn(code=code.replace("DATA", "b''")))
        self.assertEqual(list(self.scratch.iterdir()), [])
        self.finished(self.spawn(code=code.replace("DATA", "b'keep'")))
        work = next(self.scratch.iterdir()) / "work/db/run"
        self.assertEqual((work / "cursor-build.lock").read_bytes(), b"keep")
        self.assertTrue((work / ("a"*64 + ".lock")).is_file())

    def test_standalone_job_retires_generated_data_and_preserves_history(self):
        code = """
import os
from pathlib import Path
db = Path(os.environ['BLOOD_DB'])
for name in ('k2-staged-checkout', 'k2-cache/staged-checkout.pack',
             'k2-cache/build/cursor/journal', 'k2-tests/bundle/cohort/memo.a',
             'k2-cache/build/selection.index', 'test-runs/run-000001.json'):
    f = db / name
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_bytes(b'{}')
"""
        self.finished(self.spawn(code=code))
        self.assertEqual(list(self.scratch.iterdir()), [])
        reports = self.home / ".local/state/workstation/build-reports"
        self.assertEqual(next(reports.glob("*/run-000001.json")).read_bytes(), b"{}")

    def test_opencode_client_library_is_temporary_and_log_survives(self):
        for i in range(2):
            self.finished(self.spawn("--isolated-home", code="""
import os
from pathlib import Path
tmp = Path(os.environ['TMPDIR'])
(tmp / f'.bun-{os.geteuid()}-abcdef0123456789.dylib').write_bytes(b'generated')
log = Path(os.environ['XDG_DATA_HOME']) / 'opencode/log'
log.mkdir(parents=True)
(log/'opencode.log').write_bytes(b'preserve')
"""))
            self.assertEqual(list(self.scratch.iterdir()), [])
            reports = self.home.glob(".local/state/workstation/build-reports/*/opencode.log")
            self.assertEqual([p.read_bytes() for p in reports], [b"preserve"] * (i+1))

    def test_unique_material_and_links_are_retained(self):
        source = self.home / "outside"
        source.write_text("protected")
        self.finished(self.spawn(code="""
import os
from pathlib import Path
p = Path(os.environ["TMPDIR"])
(p/"result.log").write_text("unique")
(p/"source.blood").write_text("code")
(p/"link.tmp").symlink_to(Path.cwd()/"outside")
os.link("outside", p/"hard.tmp")
"""))
        live, size = build.drain(self.layout)
        self.assertEqual(live, [])
        self.assertGreater(size, 0)
        self.assertEqual(source.read_text(), "protected")
        self.assertEqual(next(self.scratch.glob("*/work/tmp/source.blood")).read_text(), "code")
        self.assertEqual(next(self.scratch.glob("*/work/tmp/result.log")).read_text(), "unique")

    def test_postcheck_denial_and_failed_spawn_release(self):
        args = build.options(["--", sys.executable, "-c", "raise RuntimeError()"])
        lease.initialize(self.layout)
        with patch.object(build, "gate", side_effect=[None, mac.Unavailable("pressure")]):
            with self.assertRaisesRegex(mac.Unavailable, "pressure"):
                build.launch(self.layout, args, REQUEST, normal(), [])
        with patch.object(build, "gate"), patch.object(build.subprocess, "Popen", side_effect=OSError()):
            with self.assertRaises(OSError):
                build.launch(self.layout, args, REQUEST, normal(), [])
        self.assertEqual(list(self.scratch.iterdir()), [])

    def test_reap_only_retries_safe_retained_jobs_on_explicit_request(self):
        self.finished(self.spawn(code="""
from pathlib import Path
import os
p = Path(os.environ['TMPDIR'])
(p/'one.tmp').write_text('temporary')
(p/'source.py').write_text('unique data')
"""))
        folder = next(self.scratch.glob("*/work/tmp"))
        self.assertGreater(build.drain(self.layout, review=True)[1], 0)
        self.assertEqual((folder / "source.py").read_text(), "unique data")
        (folder / "source.py").rename(self.home / "saved.py")
        self.assertGreater(build.drain(self.layout)[1], 0)
        self.assertTrue((folder / "one.tmp").exists())
        self.assertEqual(build.drain(self.layout, review=True), ([], 0))
        self.assertEqual(list(self.scratch.iterdir()), [])
        self.assertEqual((self.home / "saved.py").read_text(), "unique data")

    def test_boot_change_reaps_only_bound_stage(self):
        lease.initialize(self.layout)
        with lease.admission_lock(self.layout) as bound, jobs.create(self.layout, bound) as stage:
            jobs.register(self.layout, bound, stage, os.getpid(), REQUEST)
        fresh = "00000000-0000-0000-0000-000000000001"
        with patch.object(mac, "current_boot", return_value=fresh), \
                patch.object(mac, "group", side_effect=AssertionError("stale group reused")):
            self.assertEqual(build.drain(self.layout), ([], 0))
        self.assertEqual(list(self.scratch.iterdir()), [])

    def registered(self):
        lease.initialize(self.layout)
        with lease.admission_lock(self.layout) as bound, jobs.create(self.layout, bound) as stage:
            jobs.register(self.layout, bound, stage, os.getpid(), REQUEST)
            path = self.scratch / stage.name
            (path / "work/tmp/known.tmp").write_bytes(b"test")
        return path

    def test_interrupted_cleanup_revalidates_then_resumes(self):
        path = self.registered()
        report = path / "work/db/test-runs/run-000001.json"
        report.parent.mkdir()
        report.write_text("save before pruning")
        other_boot = "00000000-0000-0000-0000-000000000001"
        real = os.unlink

        def interrupt(name, **kwargs):
            if name == "known.tmp":
                raise InterruptedError()
            return real(name, **kwargs)

        with patch.object(mac, "current_boot", return_value=other_boot):
            with patch.object(os, "unlink", side_effect=interrupt):
                with self.assertRaises(InterruptedError):
                    build.reap(self.layout)
            terminal = next(self.ledger.glob("release-*.json"))
            original = terminal.read_bytes()
            terminal.write_bytes(b'{"retained":false}')
            with self.assertRaisesRegex(ValueError, "terminal receipt"):
                build.reap(self.layout)
            self.assertTrue((path / "work/tmp/known.tmp").exists())
            terminal.write_bytes(original)
            added = path / "work/tmp/source.c"
            added.write_text("retain")
            with self.assertRaisesRegex(ValueError, "changed scratch"):
                build.reap(self.layout)
            added.rename(self.home / "saved")
            self.assertEqual(build.reap(self.layout), ([], 0))
            self.assertEqual(build.reap(self.layout), ([], 0))
            self.assertFalse(path.exists())
        self.assertEqual((self.home / "saved").read_text(), "retain")
        self.assertEqual(next(self.home.glob(".local/state/workstation/build-reports/*/*.json")).read_text(),
                         "save before pruning")

    def test_unmatched_ledger_corrupt_receipt_and_unknown_stage_hold(self):
        path = self.registered()
        record = path / lease.RECEIPT
        original = record.read_bytes()
        record.write_bytes(b'{"kind":"one","kind":"two"}')
        with self.assertRaisesRegex(ValueError, "duplicate"):
            build.reap(self.layout)
        record.write_bytes(original)
        unknown = self.scratch / "lease-00000000000000000000000000000000"
        unknown.mkdir()
        with self.assertRaisesRegex(ValueError, "unmatched"):
            build.reap(self.layout)
        unknown.rmdir()
        path.rename(self.home / "original")
        with self.assertRaisesRegex(ValueError, "unmatched"):
            build.reap(self.layout)
        self.assertEqual((self.home / "original/work/tmp/known.tmp").read_bytes(), b"test")

    def test_displaced_job_or_replaced_lock_never_adopted(self):
        lease.initialize(self.layout)
        with lease.admission_lock(self.layout) as bound, jobs.create(self.layout, bound) as stage:
            jobs.register(self.layout, bound, stage, os.getpid(), REQUEST)
        original = self.scratch / stage.name
        original.rename(self.home / "displaced")
        original.mkdir()
        with self.assertRaisesRegex(ValueError, "replaced"):
            build.reap(self.layout)
        self.assertTrue((self.home / "displaced" / "work").exists())
        lock = self.ledger.parent / lease.LOCK
        lock.rename(self.home / "original-lock")
        lock.touch(mode=0o600)
        with self.assertRaisesRegex(ValueError, "lock replaced"):
            build.reap(self.layout)

    def test_observed_overrun_reported_without_termination(self):
        _, err = self.finished(self.spawn("--scratch-mib", "1", code="""
from pathlib import Path
import os
(Path(os.environ['TMPDIR'])/'write.tmp').write_bytes(b'a' * (2 << 20))
Path('finished').touch()
"""), 75)
        self.assertIn("overrun", err)
        self.assertTrue((self.home / "finished").exists())
        self.assertEqual(list(self.scratch.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
