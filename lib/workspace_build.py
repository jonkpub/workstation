"""Run a foreground build under the existing workstation scratch authority."""
import argparse
import contextlib
import fcntl
import json
import os
import signal
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(__file__))
import private_files as private
import workspace_darwin as mac
import workspace_jobs as jobs
import workspace_lease as lease
from workspace_resources import MIB, SAMPLE_NS, require
from workspace_storage import Budget

# The session leader cannot exec the requested command before its group,
# boot, reservation and directory identities are durable. Parent death
# before the one-byte commit closes the pipe with no permission to run.
EXEC = """
import os, sys
fd = int(sys.argv[1])
if os.read(fd, 1) != b'+':
    sys.exit(75)
os.close(fd)
try:
    os.execvp(sys.argv[2], sys.argv[2:])
except OSError as e:
    print('workspace: command exec failed (errno %s)' % e.errno, file=sys.stderr)
    sys.exit(127)
"""


def say(message):
    print("workspace: " + message, file=sys.stderr, flush=True)


class CapacityHold(mac.Unavailable):
    """Keep the retry reason stable as the measurements change."""

    def __init__(self, reason, detail):
        self.reason = reason
        super().__init__(f"{reason} ({detail})")


def fresh(first, last):
    now = time.monotonic_ns()
    if not (all(isinstance(s, mac.Sample) and
                all(type(v) is int and 0 <= v < 2**64 for v in vars(s).values()) and
                s.free <= s.available <= s.physical and s.compressor <= s.physical
                and s.cores > 0 and s.vm_busy in (0, 1)
                for s in (first, last))
            and 0 <= now - last.time_ns <= now - first.time_ns <= SAMPLE_NS
            and first.physical == last.physical and first.cores == last.cores
            and first.swapouts <= last.swapouts and first.physical > 0):
        raise mac.Unavailable("stale or invalid memory observation")


def policy(frame):
    """Only the versioned Blood planner can authorize a managed launch."""
    try:
        answer = subprocess.run([mac.PLANNER, "build-admission", *map(str, frame)],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            timeout=2, env={"PATH": "/usr/bin:/bin"})
    except (OSError, subprocess.TimeoutExpired):
        raise ValueError("native admission planner unavailable; build the reviewed kit first") from None
    require(answer.returncode == 0 and answer.stdout in (
        b"admit\n", b"memory\n", b"slots\n", b"pressure\n", b"disk\n", b"scratch\n", b"overrun\n"),
        "invalid admission planner response")
    return answer.stdout.decode("ascii").strip()


def gate(request, live, retained, bound, disk_fd, first):
    """Bracket host free space with per-group observations under the lock."""
    # A full pool needs no traversal of a moving build tree. This shortcut
    # can only hold work; admission always requires the native policy.
    if len(live) >= min([request["max_jobs"]] + [j.receipt["max_jobs"] for j in live]):
        raise mac.Unavailable("slots")
    budget = Budget()
    before = [(jobs.group(j.receipt), jobs.measure(bound, j, budget)) for j in live]
    disk = lease.free_bytes(disk_fd)
    host = mac.sample()
    rows = []
    ceiling = request["min_free"]
    for job, (group, usage) in zip(live, before):
        r = job.receipt
        again = jobs.group(r)
        other = jobs.measure(bound, job, budget)
        if not group.count or not again.count:
            raise mac.Unavailable("build finishing")
        rows.extend((r["memory_reserved_bytes"], max(group.footprint, again.footprint),
                     min(group.credit, again.credit), r["reserved_bytes"],
                     max(usage.charged, other.charged), min(usage.exclusive, other.exclusive),
                     r["max_jobs"]))
        ceiling = max(ceiling, r["min_free"])
    disk = min(disk, lease.free_bytes(disk_fd))
    if disk >= 100 * 10**9:
        ceiling = max(ceiling, 100 * 10**9)
    last = mac.sample()
    fresh(first, host)
    fresh(host, last)
    growth = int(last.swapouts > first.swapouts or last.swap > first.swap or host.swap > first.swap)
    samples = (first, host, last)
    pressure = int(all(s.pressure == 1 for s in samples))
    reason = policy([min(host.available, last.available), pressure, growth, disk, ceiling,
                     request["memory_reserved_bytes"], request["reserved_bytes"],
                     request["max_jobs"], last.cores, jobs.LIMIT, retained, last.physical,
                     max(s.compressor for s in samples), max(s.vm_busy for s in samples), *rows])
    fresh(first, last)
    if reason == "disk":
        raise CapacityHold(reason, f"{disk / 10**9:.2f} GB free, {ceiling // 10**9} GB floor, "
                           f"{request['reserved_bytes'] // MIB} MiB requested scratch")
    if reason == "memory":
        raise CapacityHold(reason, f"{min(host.available, last.available) // MIB} MiB available, "
                           f"{request['memory_reserved_bytes'] // MIB} MiB requested before headroom")
    if reason != "admit":
        raise mac.Unavailable(reason)


def prepare(layout, request, first):
    # Serialize first creation as well as subsequent reservations. Never
    # replace a partial or older authority, even on a new boot.
    with private.directory(str(layout.home)) as home:
        try:
            fcntl.flock(home, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise lease.Busy("initialization busy") from None
        if lease.absent_authority(layout):
            gate(request, [], 0, None, home, first)
            lease.initialize(layout)


def environment(stage, isolated, cores):
    root = stage.path
    env = os.environ.copy()
    # Leave two physical cores for the desktop on an eight-core host.
    # Each compiler also has an implicit token; the tool controls helpers.
    workers = min(3, max(1, (cores - 2) // 2))
    env.update(TMPDIR=root + "/tmp", TMP=root + "/tmp", TEMP=root + "/tmp",
               XDG_CACHE_HOME=root + "/cache", BLOOD_CACHE_DIR=root + "/cache/blood",
               BLOOD_DB=root + "/db", WORKSPACE_LEASE=stage.name,
               BLOOD_JOBS=str(workers), BLOOD_JOBSERVER="auto",
               BLOOD_JOBSERVER_SLOTS=str(min(cores, 2 * workers)),
               MAKEFLAGS="-j1", CMAKE_BUILD_PARALLEL_LEVEL="1", CARGO_BUILD_JOBS="1",
               GOMAXPROCS="1", OMP_NUM_THREADS="1")
    if isolated:
        env.update(HOME=root + "/home", XDG_CONFIG_HOME=root + "/home/.config",
                   XDG_STATE_HOME=root + "/home/.local/state", XDG_DATA_HOME=root + "/home/.local/share")
    return env


def launch(layout, args, request, first, cancelled):
    prepare(layout, request, first)
    with lease.admission_lock(layout) as bound:
        live, retained = jobs.snapshot(layout, bound)
        gate(request, live, retained, bound, bound.scratch, first)
        with jobs.create(layout, bound) as stage:
            read, write = os.pipe()
            child = None
            started = False
            try:
                try:
                    child = subprocess.Popen([sys.executable, "-I", "-B", "-S", "-c", EXEC,
                                              str(read), *args.command],
                        env=environment(stage, args.isolated_home, first.cores), start_new_session=True,
                        pass_fds=(read, stage.work))
                finally:
                    os.close(read)
                receipt = jobs.register(layout, bound, stage, child.pid, request)
                # Count this reservation once as the request. No other
                # launcher can observe a gap between preflight and exec.
                gate(request, live, retained, bound, bound.scratch, first)
                lease.assert_paths(layout, bound)
                if cancelled:
                    raise mac.Unavailable("cancelled before launch")
                require(os.write(write, b"+") == 1, "failed to authorize child")
                started = True
                return child, receipt, os.dup(stage.work)
            finally:
                os.close(write)
                if child is not None and not started:
                    child.wait()


def reap(layout, *, review=False):
    if lease.absent_authority(layout):
        return [], 0
    with lease.admission_lock(layout) as bound:
        return jobs.snapshot(layout, bound, review=review)


def drain(layout, *, review=False):
    deadline = time.monotonic() + 10
    while True:
        try:
            return reap(layout, review=review)
        except (lease.Busy, mac.Unavailable):
            if time.monotonic() >= deadline:
                raise ValueError("cleanup pending; retry workspace run --reap") from None
            time.sleep(0.1)


def supervise(child, receipt, work, cancelled, verbose):
    peak = scratch = writes = gaps = 0
    forwarded = False
    while True:
        if cancelled and not forwarded and child.poll() is None:
            # Only relay an explicit cancellation to this unreaped session.
            with contextlib.suppress(ProcessLookupError):
                if os.getpgid(child.pid) == child.pid:
                    os.killpg(child.pid, cancelled[0])
            forwarded = True
        if child.poll() is None:
            try:
                group = jobs.group(receipt)
                peak = max(peak, group.footprint)
                writes = max(writes, group.written)
            except mac.Unavailable:
                gaps += 1
        try:
            used = jobs.inventory(work, receipt["roots"], Budget(), quick=True)
            scratch = max(scratch, used.charged)
        except (OSError, ValueError):
            gaps += 1
        if child.poll() is not None:
            break
        try:
            child.wait(timeout=0.25)
        except subprocess.TimeoutExpired:
            pass
    if verbose:
        say(json.dumps(dict(lease=receipt["lease_id"], peak_footprint=peak,
            peak_scratch=scratch, peak_live_write_counter=writes, observation_gaps=gaps,
            hard_quota=False, status=child.returncode), sort_keys=True))
    if peak > receipt["memory_reserved_bytes"] or scratch > receipt["reserved_bytes"]:
        say("observed budget overrun; no process was terminated by policy")
        if child.returncode == 0:
            return 75
    return child.returncode if child.returncode >= 0 else 128 - child.returncode


def options(argv):
    parser = argparse.ArgumentParser(prog="workspace run", description=__doc__, allow_abbrev=False)
    parser.add_argument("--memory-mib", type=int, default=1024)
    parser.add_argument("--scratch-mib", type=int, default=768)
    parser.add_argument("--min-free-gb", type=int, default=100)
    parser.add_argument("--max-jobs", type=int, choices=(1, 2), default=2)
    parser.add_argument("--wait-seconds", type=int, default=120)
    parser.add_argument("--isolated-home", action="store_true")
    parser.add_argument("--verbose", action="store_true")
    parser.add_argument("--reap", action="store_true")
    i = argv.index("--") if "--" in argv else len(argv)
    args = parser.parse_args(argv[:i])
    args.command = argv[i+1:]
    if args.reap == bool(args.command) or (args.reap and i < len(argv)):
        parser.error("use -- COMMAND [ARGS...] or --reap")
    if not (64 <= args.memory_mib <= 65536 and 1 <= args.scratch_mib < jobs.LIMIT // MIB
            and 40 <= args.min_free_gb <= 10000 and 0 <= args.wait_seconds <= 3600):
        parser.error("budget out of range: memory 64–65536 MiB, scratch 1–2047 MiB, "
                     "floor 40–10000 GB, wait 0–3600 seconds")
    return args


def retry_delay(reason, repeats):
    # A retry takes fresh Mach and APFS samples and may launch the planner.
    # Leave short-lived contention responsive. Only repeated resource holds
    # should reduce the frequency of those checks.
    if reason == "disk":
        cap = 5.0
    elif reason in ("memory", "pressure", "scratch", "overrun"):
        cap = 2.0
    else:
        return 0.4
    return min(cap, 0.4 * 2 ** min(repeats, 4))


def wait_for_retry(delay, deadline, cancelled):
    until = min(deadline, time.monotonic() + delay)
    while not cancelled:
        left = until - time.monotonic()
        if left <= 0:
            return
        # The signal handler records the signal without raising. A long
        # sleep would otherwise be restarted automatically after SIGTERM.
        time.sleep(min(left, 0.2))


def run(args):
    require(not os.getenv("WORKSPACE_LEASE"), "nested builds must use the current lease")
    mac.protect()
    layout = mac.layout(os.environ.get("HOME", ""))
    if args.reap:
        live, retained = drain(layout, review=True)
        print(json.dumps(dict(live=len(live), retained_bytes=retained)))
        return 0
    request = dict(memory_reserved_bytes=args.memory_mib * MIB, reserved_bytes=args.scratch_mib * MIB,
                   min_free=args.min_free_gb * 10**9, max_jobs=args.max_jobs)
    cancelled = []
    for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, lambda number, frame: cancelled.append(number))
    start = time.monotonic()
    deadline = start + args.wait_seconds
    queued = set()
    previous = None
    repeats = 0
    while not cancelled:
        try:
            first = mac.sample()
            time.sleep(0.12)  # detect active swapout, not old swap occupancy
            child, receipt, work = launch(layout, args, request, first, cancelled)
            break
        except (mac.Unavailable, lease.Busy) as exc:
            if cancelled:
                return 128 + cancelled[0]
            reason = exc.reason if isinstance(exc, CapacityHold) else str(exc)
            if time.monotonic() >= deadline:
                say("build held: " + str(exc))
                return 75
            if reason not in queued:
                say("queued: " + str(exc))
                queued.add(reason)
            repeats = repeats + 1 if reason == previous else 0
            previous = reason
            wait_for_retry(retry_delay(reason, repeats), deadline, cancelled)
            if not cancelled and time.monotonic() >= deadline:
                say("build held: " + str(exc))
                return 75
    else:
        return 128 + cancelled[0]
    try:
        if args.verbose:
            say(f"admitted lease-{receipt['lease_id']} after {time.monotonic() - start:.2f}s")
        return supervise(child, receipt, work, cancelled, args.verbose)
    finally:
        os.close(work)
        live, kept = drain(layout)
        if kept:
            say(f"retained scratch: {kept} bytes; review private lease contents")
        if any(j.receipt["lease_id"] == receipt["lease_id"] for j in live):
            say("descendants still active; reservation retained")


def main():
    os.umask(0o077)
    try:
        return run(options(sys.argv[1:]))
    except (OSError, ValueError, KeyError, TypeError, RecursionError) as exc:
        reason = str(exc) if type(exc) is ValueError else type(exc).__name__
        say("managed build held: " + reason)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
