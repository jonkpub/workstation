#!/usr/bin/env python3
"""Shared scratch authority. The stage CLI still reserves empty Linux stages only."""
import argparse
import contextlib
from dataclasses import dataclass
import fcntl
import json
import os
from pathlib import Path
import re
import secrets
import sys
import time

# The public launcher holds Darwin before path resolution. Direct invocation
# on a non-Linux host must also fail before resolving HOME or the checkout.
DARWIN = sys.platform == "darwin"
if not sys.platform.startswith("linux") and __name__ == "__main__":
    print("Scratch admission held: empty stages require Linux.", file=sys.stderr)
    raise SystemExit(2)
if sys.platform.startswith("linux") or DARWIN:
    sys.path.insert(0, os.path.dirname(__file__))
    import private_files as private
    import workspace_resources as resources
    if DARWIN:
        import workspace_darwin as storage
    else:
        import workspace_storage as storage

MIB = 1024**2
MIN_RESERVATION = MIB
ROOT_ALLOWANCE = 64 * 1024
FREE_FLOOR = 512 * MIB
OWNER = "storage-owner.json"
AUTHORITY = "workstation-scratch-admission-v1"
BINDING = "binding.json"
LOCK = "admission.lock"
LEDGER = "leases"
RECEIPT = "lease.json"
IDENT = re.compile(r"[0-9a-f]{32}\Z")


class AdmissionError(ValueError):
    """A measured refusal carries the local, non-reclaimability plan."""
    def __init__(self, reason, report):
        super().__init__(reason)
        self.report = {**report, "admitted": False, "reason": reason}


class Busy(ValueError):
    """Another cooperating launcher owns the short admission transaction."""


def admit(condition, reason, report):
    if not condition:
        raise AdmissionError(reason, report)


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def ident(value):
    return isinstance(value, str) and IDENT.fullmatch(value) is not None


def exact_fields(value, fields):
    require(type(value) is dict and set(value) == set(fields), "unknown receipt fields")


def object_bytes(value):
    return (json.dumps(value, sort_keys=True, separators=(",", ":")) + "\n").encode("ascii")


def unique_fields(pairs):
    value = {}
    for key, item in pairs:
        require(key not in value, "duplicate reservation metadata field")
        value[key] = item
    return value


def read_receipt(fd, name):
    """Read only named, bounded, owner-only managed metadata."""
    with private.regular(fd, name) as file:
        opened = os.fstat(file)
        require(not opened.st_mode & 0o077 and opened.st_size <= 8192
                and storage.mount_id(file) == storage.mount_id(fd),
                "unsafe or oversized reservation metadata")
        data = bytearray()
        while len(data) <= 8192:
            chunk = os.read(file, 8193 - len(data))
            if not chunk:
                break
            data.extend(chunk)
        require(len(data) <= 8192 and storage.signature(os.fstat(file)) == storage.signature(opened),
                "reservation metadata changed or oversized")
        private.unchanged(file, fd, name)
    return json.loads(data, object_pairs_hook=unique_fields)


def owner_receipt(fd):
    value = read_receipt(fd, OWNER)
    exact_fields(value, ("schema", "kind", "owner_uid", "cache_id"))
    require(type(value["schema"]) is int and value["schema"] == 1
            and value["kind"] == "workstation-scratch-admission"
            and type(value["owner_uid"]) is int and value["owner_uid"] == private.UID
            and ident(value["cache_id"]), "unrecognized managed cache ownership")
    return value


def lease_receipt(fd, name, owner):
    value = read_receipt(fd, RECEIPT)
    fields = ("schema", "kind", "owner_uid", "cache_id", "lease_id",
              "profile", "reserved_bytes", "created_at_unix", "state")
    require(type(value) is dict and type(value.get("schema")) is int
            and value["schema"] in (1, 2), "unknown lease schema")
    if value["schema"] == 2:
        exact_fields(value, (*fields, "memory_reserved_bytes", "memory_scope"))
        require(type(value["memory_reserved_bytes"]) is int
                and resources.MIN_MEMORY <= value["memory_reserved_bytes"] <= resources.MAX_MEMORY,
                "invalid memory reservation")
        valid_identity(value["memory_scope"])
    else:
        exact_fields(value, fields)
    require(type(value["schema"]) is int and value["schema"] in (1, 2)
            and value["kind"] == "workstation-build-scratch"
            and type(value["owner_uid"]) is int and value["owner_uid"] == private.UID
            and value["cache_id"] == owner["cache_id"]
            and ident(value["lease_id"]) and name == "lease-" + value["lease_id"]
            and type(value["profile"]) is str and value["profile"] in storage.CAPS
            and type(value["reserved_bytes"]) is int
            and MIN_RESERVATION <= value["reserved_bytes"] <= storage.CAPS[value["profile"]]["scratch"]
            and type(value["created_at_unix"]) is int and value["created_at_unix"] >= 0
            and value["state"] == "reserved", "unknown or invalid scratch reservation")
    return value


def private_dir(fd, mount):
    private.verify_dir(fd, destination=True)
    require(not os.fstat(fd).st_mode & 0o077 and storage.mount_id(fd) == mount,
            "managed scratch directory is not private on admitted mount")


def names(fd, budget):
    with os.scandir(fd) as entries:
        for entry in entries:
            budget.take()
            yield entry.name


def require_names(fd, expected, reason, budget=None):
    """Stop at the first unknown entry, never enumerate an arbitrary tree."""
    found = set()
    for name in names(fd, budget or storage.Budget()):
        require(name in expected, reason)
        found.add(name)
    require(found == expected, reason)


def allocated(fd):
    return os.fstat(fd).st_blocks * 512


def free_bytes(fd):
    data = os.fstatvfs(fd)
    return data.f_bavail * data.f_frsize


def stage_layout(source, home, xdg_cache=None):
    """Stage 2 has one fixed cache scope per canonical HOME.

    Reject incompatible XDG values lexically before resolving/accessing the
    alternate location. Stage-one diagnostics retain their existing contract.
    """
    home = Path(home)
    expected = str(home / ".cache")
    require(not xdg_cache or xdg_cache == expected,
            "alternate XDG cache held; scratch admission uses one canonical root")
    return storage.resolve(source, home, "Linux", expected)


def fixed_scope(layout):
    cache = storage.CACHE if DARWIN else ".cache/workstation"
    require(layout.cache == layout.home / cache
            and layout.scratch == layout.cache / "scratch",
            "alternate scratch root held")
    return layout.home / ".local/state" / AUTHORITY


def identity(fd):
    st = os.fstat(fd)
    # APFS bindings use the persistent volume UUID, not transient st_dev.
    return {"device": 0 if DARWIN else st.st_dev, "inode": st.st_ino, "mount": storage.mount_id(fd)}


def valid_identity(value):
    exact_fields(value, ("device", "inode", "mount"))
    require(all(type(v) is int and v >= 0 for v in value.values())
            and value["inode"] > 0 and value["mount"] > 0, "invalid bound identity")


def binding_receipt(authority):
    value = read_receipt(authority, BINDING)
    exact_fields(value, ("schema", "kind", "owner_uid", "cache_id", "boot_id",
                         "authority", "lock", "cache", "scratch", "ledger"))
    require(type(value["schema"]) is int and value["schema"] == (3 if DARWIN else 2)
            and isinstance(value["boot_id"], str) and resources.BOOT.fullmatch(value["boot_id"]) is not None
            and value["kind"] == "workstation-scratch-binding"
            and type(value["owner_uid"]) is int and value["owner_uid"] == private.UID
            and ident(value["cache_id"]), "invalid scratch authority binding")
    for name in ("authority", "lock", "cache", "scratch", "ledger"):
        valid_identity(value[name])
    return value


@dataclass(frozen=True)
class Bound:
    authority: int
    lock: int
    cache: int
    scratch: int
    binding: dict
    ledger: int


def check_boot(binding):
    # Darwin's binding is anchored to APFS UUID/inode across boots. The
    # worker checks its own boot each time and each live job carries its
    # own boot ID. Never rekey a Linux binding with ephemeral mount IDs.
    if DARWIN:
        storage.current_boot()
    else:
        require(resources.current_boot() == binding["boot_id"], "admission boot identity changed")


def assert_paths(layout, bound):
    """Check the persistent authority and current paths match held descriptors."""
    authority_path = fixed_scope(layout)
    binding = bound.binding
    check_boot(binding)
    mounts = storage.mount_table()
    require(storage.admitted_mount(authority_path, layout.home, mounts) == binding["authority"]["mount"]
            and storage.admitted_mount(authority_path / LEDGER, layout.home, mounts) == binding["ledger"]["mount"]
            and storage.admitted_mount(layout.cache, layout.home, mounts) == binding["cache"]["mount"]
            and storage.admitted_mount(layout.scratch, layout.home, mounts) == binding["scratch"]["mount"],
            "bound admission mount changed")
    for key in ("authority", "lock", "cache", "scratch", "ledger"):
        require(identity(getattr(bound, key)) == binding[key], "bound descriptor identity changed")
    with private.directory(str(authority_path)) as current:
        private_dir(current, binding["authority"]["mount"])
        require(identity(current) == binding["authority"], "admission authority replaced")
        require_names(current, {BINDING, LOCK, LEDGER}, "unknown admission authority entry held")
        private.unchanged(bound.lock, current, LOCK)
        child = os.open(LEDGER, private.DIR, dir_fd=current)
        try:
            private_dir(child, binding["ledger"]["mount"])
            require(identity(child) == binding["ledger"], "admission ledger replaced")
        finally:
            os.close(child)
        require(binding_receipt(current) == binding, "admission binding changed")
    with private.directory(str(layout.cache)) as current:
        private_dir(current, binding["cache"]["mount"])
        require(identity(current) == binding["cache"], "bound cache replaced")
        require(owner_receipt(current)["cache_id"] == binding["cache_id"], "bound cache ownership changed")
        child = os.open("scratch", private.DIR, dir_fd=current)
        try:
            private_dir(child, binding["scratch"]["mount"])
            require(identity(child) == binding["scratch"], "bound scratch replaced")
        finally:
            os.close(child)


@contextlib.contextmanager
def admission_lock(layout, *, shared=False):
    """One persistent lock outside cache, never replace or recreate it."""
    path = fixed_scope(layout)
    mount = storage.admitted_mount(path, layout.home, storage.mount_table())
    with private.directory(str(path)) as authority:
        private_dir(authority, mount)
        require_names(authority, {BINDING, LOCK, LEDGER}, "partial or unknown admission authority held")
        binding = binding_receipt(authority)
        check_boot(binding)
        require(identity(authority) == binding["authority"], "admission authority replaced")
        with private.regular(authority, LOCK) as lock:
            require(not os.fstat(lock).st_mode & 0o077 and os.fstat(lock).st_size == 0
                    and identity(lock) == binding["lock"], "bound admission lock replaced")
            try:
                fcntl.flock(lock, (fcntl.LOCK_SH if shared else fcntl.LOCK_EX) | fcntl.LOCK_NB)
            except BlockingIOError:
                raise Busy("another scratch admission holds the lock") from None
            # Check path mount before opening any previously bound cache.
            mounts = storage.mount_table()
            require(storage.admitted_mount(layout.cache, layout.home, mounts) == binding["cache"]["mount"]
                    and storage.admitted_mount(layout.scratch, layout.home, mounts) == binding["scratch"]["mount"],
                    "bound cache or scratch mount changed")
            with private.directory(str(layout.cache)) as cache:
                private_dir(cache, binding["cache"]["mount"])
                require(identity(cache) == binding["cache"], "bound cache replaced")
                scratch = os.open("scratch", private.DIR, dir_fd=cache)
                try:
                    private_dir(scratch, binding["scratch"]["mount"])
                    require(identity(scratch) == binding["scratch"], "bound scratch replaced")
                    ledger = os.open(LEDGER, private.DIR, dir_fd=authority)
                    try:
                        private_dir(ledger, binding["ledger"]["mount"])
                        bound = Bound(authority, lock, cache, scratch, binding, ledger)
                        assert_paths(layout, bound)
                        yield bound
                        assert_paths(layout, bound)
                    finally:
                        os.close(ledger)
                finally:
                    os.close(scratch)


def absent_authority(layout):
    """Only genuinely absent authority AND cache permit first initialization."""
    path = fixed_scope(layout)
    mounts = storage.mount_table()
    storage.admitted_mount(path, layout.home, mounts)
    with private.directory(str(path), missing=True) as authority:
        if authority is not None:
            return False
    storage.admitted_mount(layout.cache, layout.home, mounts)
    with private.directory(str(layout.cache), missing=True) as cache:
        require(cache is None, "cache exists without admission authority; held")
    return True


def initialize(layout):
    """Exclusive first-time authority and root binding; partial state is held."""
    require(absent_authority(layout), "existing admission authority held")
    boot = storage.current_boot() if DARWIN else resources.current_boot()
    path = fixed_scope(layout)
    mounts = storage.mount_table()
    authority_mount = storage.admitted_mount(path, layout.home, mounts)
    cache_mount = storage.admitted_mount(layout.cache, layout.home, mounts)
    with private.directory(str(path.parent), create=True) as parent:
        require(storage.mount_id(parent) == authority_mount, "authority parent mount changed")
        os.mkdir(path.name, 0o700, dir_fd=parent)
        authority_fd = os.open(path.name, private.DIR, dir_fd=parent)
        try:
            private_dir(authority_fd, authority_mount)
            private.exclusive(authority_fd, LOCK, b"")
            os.mkdir(LEDGER, 0o700, dir_fd=authority_fd)
            with private.regular(authority_fd, LOCK) as lock:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                with private.directory(str(layout.cache.parent), create=True) as cache_parent:
                    require(storage.mount_id(cache_parent) == cache_mount, "cache parent mount changed")
                    os.mkdir(layout.cache.name, 0o700, dir_fd=cache_parent)
                    cache = os.open(layout.cache.name, private.DIR, dir_fd=cache_parent)
                    try:
                        private_dir(cache, cache_mount)
                        cache_id = secrets.token_hex(16)
                        private.exclusive(cache, OWNER, object_bytes({
                            "schema": 1, "kind": "workstation-scratch-admission",
                            "owner_uid": private.UID, "cache_id": cache_id}))
                        os.mkdir("scratch", 0o700, dir_fd=cache)
                        scratch = os.open("scratch", private.DIR, dir_fd=cache)
                        try:
                            private_dir(scratch, cache_mount)
                            ledger = os.open(LEDGER, private.DIR, dir_fd=authority_fd)
                            try:
                                private_dir(ledger, authority_mount)
                                binding = {"schema": 3 if DARWIN else 2, "kind": "workstation-scratch-binding",
                                       "owner_uid": private.UID, "cache_id": cache_id, "boot_id": boot,
                                       "authority": identity(authority_fd), "lock": identity(lock),
                                       "cache": identity(cache), "scratch": identity(scratch),
                                       "ledger": identity(ledger)}
                                # Publish immutable binding only after both roots
                                # and the empty ledger exist. Partial state is held.
                                os.fsync(scratch)
                                os.fsync(cache)
                                os.fsync(cache_parent)
                                os.fsync(ledger)
                                private.exclusive(authority_fd, BINDING, object_bytes(binding))
                                os.fsync(authority_fd)
                                os.fsync(parent)
                                assert_paths(layout, Bound(authority_fd, lock, cache, scratch, binding, ledger))
                            finally:
                                os.close(ledger)
                        finally:
                            os.close(scratch)
                    finally:
                        os.close(cache)
        finally:
            os.close(authority_fd)


def ledger_entry(bound, name, owner):
    value = read_receipt(bound.ledger, name + ".json")
    exact_fields(value, ("schema", "kind", "receipt", "lease", "work"))
    require(type(value["schema"]) is int and value["schema"] == 1
            and value["kind"] == "workstation-scratch-ledger-entry",
            "invalid authoritative lease receipt")
    for key in ("lease", "work"):
        valid_identity(value[key])
    # Validate the scratch receipt separately before matching these exact
    # fields. The immutable ledger does not take sizes from scratch alone.
    require(type(value["receipt"]) is dict
            and value["receipt"].get("lease_id") == name[6:]
            and value["receipt"].get("cache_id") == owner["cache_id"],
            "invalid authoritative lease receipt")
    return value


def match_lease(bound, name, child, owner, expected, budget):
    mount = bound.binding["scratch"]["mount"]
    private_dir(child, mount)
    require_names(child, {RECEIPT, "work"}, "incomplete or unknown lease held", budget)
    receipt = lease_receipt(child, name, owner)
    work = os.open("work", private.DIR, dir_fd=child)
    try:
        private_dir(work, mount)
        require(object_bytes(expected["receipt"]) == object_bytes(receipt)
                and expected["lease"] == identity(child)
                and expected["work"] == identity(work),
                "authoritative lease metadata or identity mismatch")
    finally:
        os.close(work)
    return receipt


def ledger_snapshot(bound, owner, budget):
    """Match all expected commitments to their original scratch directory identities."""
    before = storage.signature(os.fstat(bound.ledger))
    scratch_before = storage.signature(os.fstat(bound.scratch))
    entries = {}
    for filename in names(bound.ledger, budget):
        require(filename.startswith("lease-") and filename.endswith(".json")
                and ident(filename[6:-5]), "unknown admission ledger entry held")
        name = filename[:-5]
        require(len(entries) < max(cap["scratch"] for cap in storage.CAPS.values()) // MIN_RESERVATION,
                "authoritative ledger count exceeds scratch capacity")
        entries[name] = ledger_entry(bound, name, owner)
    found = set()
    for name in names(bound.scratch, budget):
        require(name in entries, "scratch lease missing authoritative receipt")
        child = os.open(name, private.DIR, dir_fd=bound.scratch)
        try:
            match_lease(bound, name, child, owner, entries[name], budget)
        finally:
            os.close(child)
        found.add(name)
    require(found == set(entries), "authoritative lease missing or displaced from scratch")
    require(storage.signature(os.fstat(bound.ledger)) == before
            and storage.signature(os.fstat(bound.scratch)) == scratch_before,
            "admission ledger or scratch changed during admission")
    return entries


def lease_allocation(layout, bound, name, owner, expected, budget, mounts):
    child = os.open(name, private.DIR, dir_fd=bound.scratch)
    try:
        receipt = match_lease(bound, name, child, owner, expected, budget)
        before = storage.signature(os.fstat(child))
        assert_paths(layout, bound)
        data = storage.inventory(layout.scratch / name, anchor=layout.home,
                                 budget=budget, mounts=mounts)
        assert_paths(layout, bound)
        require(data["complete"] and data["exists"], "lease inventory incomplete")
        require(storage.signature(os.fstat(child)) == before
                and storage.signature(os.stat(name, dir_fd=bound.scratch,
                        follow_symlinks=False)) == before,
                "lease identity changed during admission")
        require(match_lease(bound, name, child, owner, expected, budget) == receipt,
                "lease receipt changed during admission")
        actual = data["allocated"]
        require(actual <= receipt["reserved_bytes"], "existing reservation overdrawn; admission held")
        return receipt, actual
    finally:
        os.close(child)


def inspect_bound(layout, profile, requested, *, bound=None, postcheck=False, memory_requested=None):
    """Account each commitment once under a bound snapshot, no root adoption."""
    authority = fixed_scope(layout)
    budgets = storage.CAPS[profile]
    require(type(requested) is int and ((postcheck and requested == 0) or
            MIN_RESERVATION <= requested <= budgets["scratch"]),
            "request must be between 1 MiB and profile scratch limit")
    require(memory_requested is None or (type(memory_requested) is int and
            ((postcheck and memory_requested == 0) or
             resources.MIN_MEMORY <= memory_requested <= resources.MAX_MEMORY)),
            "memory request must be 1 MiB to 64 GiB")
    boot = resources.current_boot()
    memory_scope = None
    budget = storage.Budget()
    mounts = storage.mount_table()
    mount = storage.admitted_mount(layout.cache, layout.home, mounts)
    storage.admitted_mount(layout.scratch, layout.home, mounts)
    report = {
        "schema": 1, "phase": "scratch-admission-only", "profile": profile,
        "requested_bytes": requested, "scratch_limit_bytes": budgets["scratch"],
        "mutable_cache_limit_bytes": budgets["cache"], "free_floor_bytes": FREE_FLOOR,
        "stage_root": str(layout.scratch), "admission_authority": str(authority),
        "protected": [str(layout.install), str(layout.active), str(layout.previous),
            str(layout.legacy_service_data), str(layout.legacy_sync_data), str(layout.source)],
        "candidates": [], "launches_build": False, "deletes_files": False,
        "admitted": False, "existing_reservations": 0, "reserved_bytes": 0,
        "scratch_actual_bytes": 0, "scratch_committed_bytes": 0,
        "outstanding_unspent_bytes": 0, "cache_actual_bytes": 0,
        "unmanaged_disk_headroom_bytes": resources.DISK_UNMANAGED,
        "memory_requested_bytes": memory_requested, "memory_reserved_bytes": 0,
        "memory_unknown_reservations": 0, "memory_pressure_checked": False,
        "reservation_only": True, "hard_quota": False,
    }
    if bound is None:
        require(absent_authority(layout), "admission authority appeared")
        with private.directory(str(layout.home)) as home_fd:
            require(storage.mount_id(home_fd) == mount, "cache volume differs")
            free = free_bytes(home_fd)
        committed = ROOT_ALLOWANCE
        cache_charge = ROOT_ALLOWANCE
    else:
        assert_paths(layout, bound)
        cache_fd, scratch_fd = bound.cache, bound.scratch
        owner = owner_receipt(cache_fd)
        require_names(cache_fd, {OWNER, "scratch"}, "unknown managed cache entries held", budget)
        cache = storage.inventory(layout.cache, anchor=layout.home,
                                  skip=("scratch",), budget=budget, mounts=mounts)
        assert_paths(layout, bound)
        require(cache["complete"] and cache["exists"], "managed cache inventory incomplete")
        report["cache_actual_bytes"] = cache["allocated"]
        cache_charge = cache["allocated"] + ROOT_ALLOWANCE
        committed = allocated(scratch_fd)
        report["scratch_actual_bytes"] = committed
        scratch_before = storage.signature(os.fstat(scratch_fd))
        entries = ledger_snapshot(bound, owner, budget)
        measured = {}
        for name, expected in entries.items():
            receipt, actual = lease_allocation(layout, bound, name, owner, expected, budget, mounts)
            reserved = receipt["reserved_bytes"]
            measured[name] = actual
            report["existing_reservations"] += 1
            report["reserved_bytes"] += reserved
            report["scratch_actual_bytes"] += actual
            report["outstanding_unspent_bytes"] += reserved - actual
            if "memory_reserved_bytes" in receipt:
                report["memory_reserved_bytes"] += receipt["memory_reserved_bytes"]
                if memory_scope is None:
                    memory_scope = receipt["memory_scope"]
                require(memory_scope == receipt["memory_scope"],
                        "inconsistent memory reservation cgroup scope")
            else:
                report["memory_unknown_reservations"] += 1
            committed += max(actual, reserved)
        require(storage.signature(os.fstat(scratch_fd)) == scratch_before,
                "scratch changed during admission")
        require(ledger_snapshot(bound, owner, budget) == entries,
                "authoritative commitments changed during admission")
        assert_paths(layout, bound)
        # No atomic allocation/free-space snapshot is available. Bracket
        # both free samples with bounded scans of EACH lease (not just the
        # aggregate), and use the lower sample. Shrinking consumption
        # restores the corresponding remaining commitment; growth consumes
        # free space. Any observed change holds rather than combining
        # measurements from different allocation states.
        def confirm_allocation():
            assert_paths(layout, bound)
            again = storage.inventory(layout.cache, anchor=layout.home,
                                      skip=("scratch",), budget=budget, mounts=mounts)
            require(again["complete"] and again["exists"]
                    and again["allocated"] == cache["allocated"],
                    "managed cache allocation changed during admission")
            require(allocated(scratch_fd) == report["scratch_actual_bytes"] - sum(measured.values()),
                    "scratch root allocation changed during admission")
            require(ledger_snapshot(bound, owner, budget) == entries,
                    "authoritative commitments changed during admission")
            for name, expected in entries.items():
                _, actual = lease_allocation(layout, bound, name, owner, expected, budget, mounts)
                require(actual == measured[name], "lease allocation changed during admission")
            require(storage.signature(os.fstat(scratch_fd)) == scratch_before
                    and ledger_snapshot(bound, owner, budget) == entries,
                    "scratch or authoritative commitments changed during admission")
            assert_paths(layout, bound)

        first_free = free_bytes(cache_fd)
        confirm_allocation()
        second_free = free_bytes(cache_fd)
        confirm_allocation()
        free = min(first_free, second_free)
    report["scratch_committed_bytes"] = committed
    report["free_bytes"] = free
    report["cache_admission_charge_bytes"] = cache_charge
    admit(cache_charge <= budgets["cache"], "mutable cache budget unavailable", report)
    overhead = ROOT_ALLOWANCE if requested else 0
    report["scratch_admission_charge_bytes"] = committed + requested + overhead
    admit(report["scratch_admission_charge_bytes"] <= budgets["scratch"],
          "scratch reservation budget unavailable", report)
    charges = (FREE_FLOOR, resources.DISK_UNMANAGED, report["outstanding_unspent_bytes"],
               requested, ROOT_ALLOWANCE)
    report["required_free_bytes"] = sum(charges)
    admit(resources.fits(free, *charges), "insufficient unreserved filesystem space", report)
    if memory_requested is not None:
        report["memory_floor_bytes"] = resources.MEMORY_FLOOR
        report["unmanaged_memory_headroom_bytes"] = resources.MEMORY_UNMANAGED
        try:
            require(not report["memory_unknown_reservations"],
                    "existing disk-only reservation has unknown memory commitment")
            sample = resources.sample_memory()
            memory_scope = resources.memory_gate(sample, boot, memory_scope,
                report["memory_reserved_bytes"], memory_requested, report["memory_unknown_reservations"])
        except (OSError, ValueError, UnicodeError, KeyError, TypeError) as exc:
            reason = str(exc) if isinstance(exc, ValueError) else "memory pressure sample unavailable"
            raise AdmissionError(reason, report) from None
        report["memory_pressure_checked"] = True
        report["memory_scope"] = memory_scope
        for key in ("host_available_bytes", "cgroup_available_bytes", "host_swap_used_bytes",
                    "host_some", "host_full", "cgroup_some", "cgroup_full"):
            report[key] = sample[key]
        report["memory_required_bytes"] = (resources.MEMORY_FLOOR + resources.MEMORY_UNMANAGED
                                            + report["memory_reserved_bytes"] + memory_requested)
    report["admitted"] = True
    return report


def inspect(layout, profile, requested, *, memory_requested=None):
    if absent_authority(layout):
        return inspect_bound(layout, profile, requested, memory_requested=memory_requested)
    with admission_lock(layout, shared=True) as bound:
        return inspect_bound(layout, profile, requested, bound=bound, memory_requested=memory_requested)


def reserve(layout, profile, requested, *, memory_requested=None):
    inspect(layout, profile, requested, memory_requested=memory_requested)
    if absent_authority(layout):
        initialize(layout)
    with admission_lock(layout) as bound:
        gate = inspect_bound(layout, profile, requested, bound=bound, memory_requested=memory_requested)
        # Never reopen scratch by its name after the admission check. The
        # original held descriptor is the only creation destination.
        assert_paths(layout, bound)
        ledger_snapshot(bound, owner_receipt(bound.cache), storage.Budget())
        created = None
        try:
            name = "lease-" + secrets.token_hex(16)
            os.mkdir(name, 0o700, dir_fd=bound.scratch)
            created = name
            child = os.open(name, private.DIR, dir_fd=bound.scratch)
            try:
                private_dir(child, bound.binding["scratch"]["mount"])
                os.mkdir("work", 0o700, dir_fd=child)
                receipt = {
                    "schema": 1, "kind": "workstation-build-scratch",
                    "owner_uid": private.UID, "cache_id": bound.binding["cache_id"],
                    "lease_id": name[6:], "profile": profile,
                    "reserved_bytes": requested, "created_at_unix": int(time.time()),
                    "state": "reserved"}
                if memory_requested is not None:
                    receipt.update({"schema": 2, "memory_reserved_bytes": memory_requested,
                                    "memory_scope": gate["memory_scope"]})
                work = os.open("work", private.DIR, dir_fd=child)
                try:
                    private_dir(work, bound.binding["scratch"]["mount"])
                    entry = {"schema": 1, "kind": "workstation-scratch-ledger-entry",
                             "receipt": receipt, "lease": identity(child), "work": identity(work)}
                    private.exclusive(child, RECEIPT, object_bytes(receipt))
                    os.fsync(work)
                    os.fsync(child)
                    os.fsync(bound.scratch)
                    # Commit the authoritative entry exclusively after the
                    # stage is durable. Any unmatched partial stage is held.
                    private.exclusive(bound.ledger, name + ".json", object_bytes(entry))
                    os.fsync(bound.ledger)
                finally:
                    os.close(work)
            finally:
                os.close(child)
            assert_paths(layout, bound)
            report = inspect_bound(layout, profile, 0, bound=bound, postcheck=True,
                                   memory_requested=0 if memory_requested is not None else None)
            report.update({"requested_bytes": requested, "memory_requested_bytes": memory_requested,
                           "lease_memory_reserved_bytes": memory_requested, "lease_id": name[6:],
                           "lease_reserved_bytes": requested,
                           "stage": str(layout.scratch / name / "work"),
                           "state": "reserved",
                           "note": "Empty private stage reserved; no build launched. No automatic release."})
            return report
        except (OSError, ValueError, TypeError, KeyError):
            if created is not None:
                raise ValueError("reservation " + created + " held; inspect retained bound scratch") from None
            raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bytes", required=True, type=int, help="explicit reservation bytes")
    parser.add_argument("--profile", choices=tuple(storage.CAPS), default="desktop")
    parser.add_argument("--memory-bytes", type=int, help="explicit memory commitment (reservation only)")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true", help="reserve an empty private stage")
    mode.add_argument("--plan", action="store_true", help="preview only (default)")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    try:
        require(storage.platform_info()["supported"], "unsupported Linux platform; no scratch admission")
        layout = stage_layout(Path(__file__).resolve().parents[1], Path.home(),
                              os.getenv("XDG_CACHE_HOME"))
        action = reserve if args.apply else inspect
        result = action(layout, args.profile, args.bytes, memory_requested=args.memory_bytes)
        result["preview"] = not args.apply
        print(json.dumps(result, indent=2, sort_keys=True) if args.json else
              ("Reserved empty private stage: " + result["stage"] if args.apply else
               f"Preview: {args.bytes} bytes can be reserved below {result['stage_root']}. No files created."))
        return 0
    except (OSError, ValueError, TypeError, KeyError) as exc:
        reason = str(exc) if isinstance(exc, ValueError) and not isinstance(exc, (json.JSONDecodeError, UnicodeDecodeError)) else "unsafe or unavailable scratch metadata held"
        if args.json:
            refusal = exc.report if isinstance(exc, AdmissionError) else {
                "phase": "scratch-admission-only", "admitted": False, "reason": reason,
                "candidates": [], "deletes_files": False, "launches_build": False}
            print(json.dumps({**refusal, "preview": not args.apply}, sort_keys=True))
        else:
            print("Scratch admission held: " + reason, file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
