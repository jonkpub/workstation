"""Darwin backend for the single scratch authority. Explicit managed runs only."""
import ctypes as c
from dataclasses import dataclass
import os
from pathlib import Path
import sys
import time

import private_files as private
from workspace_storage import Budget, CAPS, require, signature
from workspace_resources import BOOT

CACHE = "Library/Caches/org.jonkpub.workstation"
ROOT = Path(__file__).absolute().parents[1]
PLANNER = ROOT / ".build/workstation"
LIBRARY = ROOT / ".build/workspace-resources.dylib"
_native = None
_boot = None


class Unavailable(ValueError):
    """A transient observation failure is never permission to start."""


def protect():
    """Set and verify policy in this process before probing any user path."""
    global _native, _boot
    require(sys.platform == "darwin" and os.uname().machine == "arm64",
            "managed builds require Apple Silicon macOS")
    lib = c.CDLL(str(LIBRARY))
    require(hasattr(lib, "ws_vm_busy"), "incompatible native build worker; bootstrap this kit first")
    lib.ws_start.restype = lib.ws_private.restype = c.c_uint64
    lib.ws_group.argtypes = (c.c_int, c.c_uint64, c.POINTER(c.c_uint64))
    require(lib.ws_protect() == 1, "native no-materialization policy unavailable")
    _native = lib
    _boot = current_boot()


def current_boot():
    out = c.create_string_buffer(37)
    require(_native and _native.ws_boot(out) == 1, "boot identity unavailable")
    value = out.value.decode("ascii").lower()
    require(BOOT.fullmatch(value) and (_boot is None or value == _boot),
            "invalid or changed boot identity")
    return value


def mount_id(fd):
    out = c.create_string_buffer(16)
    require(_native and _native.ws_volume(fd, out) == 1 and any(out.raw),
            "scratch requires an identified local writable APFS volume")
    return int.from_bytes(out.raw, "big")


def mount_table():
    # Resolve from descriptors, never from mount-path strings.
    return None


def admitted_mount(path, anchor, mounts):
    del mounts
    require(path.is_relative_to(anchor), "outside admitted home")
    with private.directory(str(anchor)) as home:
        expected = mount_id(home)
        fd = os.dup(home)
        try:
            for name in path.relative_to(anchor).parts:
                try:
                    child = os.open(name, private.DIR, dir_fd=fd)
                except FileNotFoundError:
                    break
                os.close(fd)
                fd = child
                private.verify_dir(fd, destination=True)
                require(mount_id(fd) == expected, "cross-volume scratch path held")
        finally:
            os.close(fd)
    return expected


@dataclass(frozen=True)
class Layout:
    home: Path
    cache: Path
    scratch: Path


def layout(home):
    current_boot()
    private.parts(home)
    home = Path(home)
    cache = home / CACHE
    return Layout(home, cache, cache / "scratch")


def private_bytes(fd):
    return _native.ws_private(fd)


@dataclass(frozen=True)
class Sample:
    time_ns: int
    physical: int
    available: int
    pressure: int
    swap: int
    swapouts: int
    compressor: int
    cores: int
    free: int
    vm_busy: int


def sample():
    started = time.monotonic_ns()
    data = (c.c_uint64 * 8)()
    if not _native or _native.ws_host(data) != 1:
        raise Unavailable("host observation unavailable")
    vm_busy = _native.ws_vm_busy()
    if vm_busy not in (0, 1):
        raise Unavailable("VM observation unavailable")
    return Sample(started, *data, vm_busy)


def start(pid):
    value = _native.ws_start(pid)
    if not value:
        raise Unavailable("process identity unavailable")
    return value


@dataclass(frozen=True)
class Group:
    count: int
    footprint: int
    credit: int
    written: int


def group(pid, started):
    data = (c.c_uint64 * 4)()
    if not _native or _native.ws_group(pid, started, data) != 1:
        raise Unavailable("build process group changed or unavailable")
    return Group(*data)
