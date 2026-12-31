"""Bootstrap resource admission policy: bounded Linux observations, no writes.

The same arithmetic is tested in the Blood planner. Bootstrap must work
before a compiler is installed; no compiler is launched by this adapter.
"""
import contextlib
import os
from pathlib import Path
import re
import stat
import time

import workspace_storage as storage

MIB = 1024**2
DISK_UNMANAGED = 128 * MIB
MEMORY_FLOOR = 512 * MIB
MEMORY_UNMANAGED = 256 * MIB
MIN_MEMORY = MIB
MAX_MEMORY = 64 * 1024**3
SAMPLE_NS = 2_000_000_000
BOOT = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\Z")
UINT = re.compile(r"[0-9]{1,20}\Z")
PSI = re.compile(r"[0-9]{1,3}\.[0-9]{2}\Z")


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def number(value):
    require(isinstance(value, str) and UINT.fullmatch(value), "invalid kernel counter")
    n = int(value)
    require(n <= 2**64 - 1, "kernel counter overflow")
    return n


def fits(available, *charges):
    """No double-credit: subtract each nonnegative, measured charge once."""
    require(type(available) is int and 0 <= available <= 2**64 - 1
            and all(type(n) is int and 0 <= n <= 2**64 - 1 for n in charges), "invalid resource accounting")
    for n in charges:
        if n > available:
            return False
        available -= n
    return True


@contextlib.contextmanager
def kernel_root(path, filesystem, mounts):
    # Kernel mounts can be stacked in an isolated execution namespace.
    # Admit only the actual opened descriptor's recorded mount at this fixed
    # path, never a lower or unrelated mount.
    matches = {ident for point, ident, kind in mounts
               if point == Path(path) and kind == filesystem}
    require(bool(matches), "kernel resource mount unknown")
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        mount = storage.mount_id(fd)
        require(mount in matches, "kernel resource mount changed")
        yield fd, mount
    finally:
        os.close(fd)

def read_metric(fd, name, mount, limit=16 * 1024):
    require("/" not in name and name not in ("", ".", ".."), "invalid kernel metric name")
    file = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
    try:
        require(stat.S_ISREG(os.fstat(file).st_mode) and storage.mount_id(file) == mount,
                "kernel resource metric identity unknown")
        data = bytearray()
        while len(data) <= limit:
            chunk = os.read(file, limit + 1 - len(data))
            if not chunk:
                break
            data.extend(chunk)
        require(len(data) <= limit, "kernel resource metric oversized")
        return data.decode("ascii", errors="strict")
    finally:
        os.close(file)


@contextlib.contextmanager
def child_directory(parent, name, mount):
    require(name not in ("", ".", "..") and "/" not in name, "invalid kernel directory")
    fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
    try:
        require(storage.mount_id(fd) == mount, "nested kernel resource mount held")
        yield fd
    finally:
        os.close(fd)


def current_boot():
    mounts = storage.mount_table()
    with kernel_root("/proc", "proc", mounts) as (proc, mount):
        with child_directory(proc, "sys", mount) as sys_fd:
            with child_directory(sys_fd, "kernel", mount) as kernel:
                with child_directory(kernel, "random", mount) as random:
                    value = read_metric(random, "boot_id", mount, 128).strip()
    require(BOOT.fullmatch(value) is not None, "kernel boot identity unavailable")
    return value


def parse_meminfo(text):
    fields = {}
    wanted = {"MemTotal", "MemAvailable", "SwapTotal", "SwapFree"}
    for line in text.splitlines():
        key, separator, value = line.partition(":")
        if key not in wanted:
            continue
        parts = value.split()
        require(separator and key not in fields and len(parts) == 2 and parts[1] == "kB",
                "invalid memory availability")
        fields[key] = number(parts[0]) * 1024
    require(set(fields) == wanted and all(value <= 2**64 - 1 for value in fields.values())
            and 0 < fields["MemTotal"]
            and fields["MemAvailable"] <= fields["MemTotal"]
            and fields["SwapFree"] <= fields["SwapTotal"], "memory availability unknown")
    return fields


def parse_pressure(text):
    values = {}
    for line in text.splitlines():
        fields = line.split()
        require(len(fields) == 5 and fields[0] in ("some", "full")
                and fields[0] not in values, "invalid memory pressure sample")
        pairs = {}
        for field in fields[1:]:
            key, sep, value = field.partition("=")
            require(sep and key not in pairs, "invalid memory pressure sample")
            pairs[key] = value
        require(set(pairs) == {"avg10", "avg60", "avg300", "total"}, "invalid memory pressure sample")
        for key in ("avg10", "avg60", "avg300"):
            value = pairs[key]
            require(PSI.fullmatch(value) is not None, "invalid memory pressure sample")
            # Hundredths of a percent, exact integer arithmetic.
            basis = int(value.replace(".", ""))
            require(basis <= 10_000, "invalid memory pressure sample")
            if key == "avg10":
                values[fields[0]] = basis
        number(pairs["total"])
    require(set(values) == {"some", "full"}, "memory pressure unavailable")
    return values


def cgroup_parts(text):
    lines = text.splitlines()
    require(len(lines) == 1 and lines[0].startswith("0::/"), "cgroup v2 membership unknown")
    raw = lines[0][3:]
    require(len(raw) <= 4096, "cgroup membership oversized")
    if raw == "/":
        return []
    parts = raw[1:].split("/")
    require(len(parts) <= 64 and all(p not in ("", ".", "..") and all(ord(c) >= 32 for c in p)
                                    for p in parts), "unsafe cgroup membership")
    return parts


def finite_limit(text):
    value = text.strip()
    return None if value == "max" else number(value)


def sample_memory():
    """Only a verified visible cgroup-v2 hierarchy, plus fresh host/cgroup PSI.

    A finite visible limit is required; unsupported/masked kernel APIs hold.
    We do not infer hidden ancestor limits or treat swap as spare RAM.
    """
    started = time.monotonic_ns()
    boot = current_boot()
    mounts = storage.mount_table()
    with kernel_root("/proc", "proc", mounts) as (proc, mount):
        host = parse_meminfo(read_metric(proc, "meminfo", mount))
        with child_directory(proc, "pressure", mount) as pressure:
            host_psi = parse_pressure(read_metric(pressure, "memory", mount, 4096))
        with child_directory(proc, str(os.getpid()), mount) as process:
            membership = read_metric(process, "cgroup", mount, 4096)
            parts = cgroup_parts(membership)
        with kernel_root("/sys/fs/cgroup", "cgroup2", mounts) as (cg, cg_mount):
            with contextlib.ExitStack() as stack:
                node = cg
                visible = []
                pressures = []
                for i in range(len(parts) + 1):
                    # A sibling can pressure a shared ancestor without showing
                    # up in the leaf's PSI. Missing ancestor PSI is unknown,
                    # even when the controller files at the real root are absent.
                    pressures.append(parse_pressure(
                        read_metric(node, "memory.pressure", cg_mount, 4096)))
                    # The real hierarchy root may not expose memory controller
                    # files. Only that root may omit them; descendants must not.
                    metrics = {}
                    for name in ("memory.current", "memory.max", "memory.high"):
                        try:
                            metrics[name] = read_metric(node, name, cg_mount, 128)
                        except FileNotFoundError:
                            pass
                    if not metrics:
                        require(i == 0 and bool(parts), "cgroup memory controller unavailable")
                    else:
                        require(len(metrics) == 3, "partial cgroup memory controller")
                        current = number(metrics["memory.current"].strip())
                        limits = [finite_limit(metrics[name]) for name in ("memory.max", "memory.high")]
                        visible.extend(max(0, limit - current) for limit in limits if limit is not None)
                    if i < len(parts):
                        node = stack.enter_context(child_directory(node, parts[i], cg_mount))
                require(bool(visible), "finite visible cgroup memory limit unavailable")
                pressure = {key: max(item[key] for item in pressures) for key in ("some", "full")}
                st = os.fstat(node)
                scope = {"device": st.st_dev, "inode": st.st_ino, "mount": cg_mount}
                with child_directory(proc, str(os.getpid()), mount) as process:
                    require(read_metric(process, "cgroup", mount, 4096) == membership,
                            "cgroup membership changed during sample")
    now = time.monotonic_ns()
    require(now >= started and now - started <= SAMPLE_NS and boot == current_boot(),
            "memory pressure sample stale or boot changed")
    return {"boot_id": boot, "scope": scope, "sample_ns": now,
            "host_available_bytes": host["MemAvailable"], "host_swap_used_bytes": host["SwapTotal"] - host["SwapFree"],
            "cgroup_available_bytes": min(visible),
            "host_some": host_psi["some"], "host_full": host_psi["full"],
            "cgroup_some": pressure["some"], "cgroup_full": pressure["full"]}


def memory_gate(sample, boot, scope, committed, requested, unknown, *, now=None):
    """Full memory commitments are conservative until actual per-job use is known."""
    require(type(sample) is dict and set(sample) == {
        "boot_id", "scope", "sample_ns", "host_available_bytes", "host_swap_used_bytes",
        "cgroup_available_bytes", "host_some", "host_full", "cgroup_some", "cgroup_full"},
        "memory pressure sample unknown")
    require(type(sample["sample_ns"]) is int and all(type(sample[k]) is int and sample[k] >= 0
        for k in ("host_available_bytes", "host_swap_used_bytes", "cgroup_available_bytes",
                  "host_some", "host_full", "cgroup_some", "cgroup_full")),
        "invalid memory pressure sample")
    when = time.monotonic_ns() if now is None else now
    require(0 <= when - sample["sample_ns"] <= SAMPLE_NS and sample["boot_id"] == boot,
            "memory pressure sample stale or boot changed")
    observed_scope = sample["scope"]
    require(type(observed_scope) is dict and set(observed_scope) == {"device", "inode", "mount"}
            and all(type(v) is int and v >= 0 for v in observed_scope.values())
            and observed_scope["inode"] > 0 and observed_scope["mount"] > 0,
            "memory pressure scope unknown")
    require(scope is None or scope == observed_scope, "memory reservation cgroup scope changed")
    require(not unknown, "existing disk-only reservation has unknown memory commitment")
    require(all(sample[k] <= 10_000 for k in ("host_some", "host_full", "cgroup_some", "cgroup_full")),
            "invalid memory pressure sample")
    require(max(sample["host_some"], sample["cgroup_some"]) <= 1000
            and max(sample["host_full"], sample["cgroup_full"]) <= 100,
            "memory pressure too high; admission held")
    available = min(sample["host_available_bytes"], sample["cgroup_available_bytes"])
    require(fits(available, MEMORY_FLOOR, MEMORY_UNMANAGED, committed, requested),
            "insufficient unreserved memory")
    return observed_scope
