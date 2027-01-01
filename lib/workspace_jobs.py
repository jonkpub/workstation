"""Descriptor-only accounting and recovery for managed build scratch.

The existing authority serializes registration, admission and retirement.
Only completed, still-identical managed scratch can be removed. Terminal
receipts stay in the append-only ledger even after the directory is gone.
"""
import contextlib
from dataclasses import dataclass
import fcntl
import hashlib
import os
import re
import secrets
import stat
import time

import private_files as private
import workspace_darwin as mac
import workspace_lease as lease
from workspace_storage import Budget, CAPS, MAX_DEPTH, require, signature

ROOTS = ("tmp", "cache", "db", "home")
LIMIT = CAPS["agent"]["scratch"]


@dataclass
class Usage:
    charged: int = 0
    exclusive: int = 0
    keep: bool = False


# Recognize generated files by their complete relative name. A directory
# called "k2-cache" or "opencode" is never sufficient permission to prune.
HEX = r"[0-9a-f]{64}"
COHORT = r"db/(?:k2-cache(?:/selected-build|/build)?|k2-tests/(?:bundle/)?cohort)"
STORE = r"(?:HEAD|journal|owner|owner\.info|objects|backing\.seal)"
RUN_LOCK = re.compile(rf"db/run/(?:cursor-build|{HEX})\.lock")
GENERATED = re.compile("|".join([
    rf"tmp/blood-publish-{private.UID}/lock\.[0-9a-f]{{16}}",
    rf"tmp/\.bun-{private.UID}-[0-9a-f]{{16}}\.dylib",
    r"tmp/(?:opencode/)?[A-Za-z0-9_-][A-Za-z0-9._-]*\.tmp",
    r"db/test-runs/(?:run|timings)\.lock",
    r"db/(?:k2\.init|k2-test|k2-staged-checkout|\.prune)\.lock",
    rf"db/k2/{STORE}",
    # Standalone check, test and build commands can end before the next
    # invocation compacts the staged checkout into the main cache.
    r"db/k2-staged-checkout",
    r"db/k2-cache/staged-(?:catalog|sites|checkout\.(?:index|pack))",
    r"db/k2-cache/evidence(?:-base|-pin)?",
    r"db/k2-cache/build/(?:selection\.index|checkout\.(?:index|pack)|sites|sources\.stat|cursor\.init\.lock)",
    rf"db/k2-cache/build/cursor/{STORE}",
    rf"db/(?:ffi-symbols|k2-lint-cache|k2-runs|run)/{HEX}",
    rf"db/k2-verdicts/(?:[0-9a-f]{{2}}|native-memo)/{HEX}",
    r"db/k2-runs/revocation(?:\.lock)?",
    rf"{COHORT}/(?:HEAD|cache\.lock|intern\.a|memo\.a)",
    rf"{COHORT}/close-cache/(?:close-cache\.lock|[bckmntu]-{HEX}(?:-[0-9]+)?(?:-{HEX})?\.bin)",
    r"db/k2-tests/cohort/spare/(?:intern|memo)\.a",
    rf"db/k2-cache/(?:build/)?presentations-v2/{HEX}",
    r"db/k2-cache/(?:accepted-catalog|build\.lock|checkout-(?:root|store)\.main|"
    r"checkout\.(?:index|pack)|sites|sources\.stat)",
    rf"db/k2-objects/(?:c{HEX}\.(?:d|o|o\.d|o\.rcpt)|finished/{HEX}|plan-stamps-{HEX}\.v5)",
    rf"db/k2-objects/entry-unit-{HEX}\.v3",
    # Release compilation on the older supported checkout pin uses
    # scan-table v22 and shard history v2. Keep other formats for review.
    r"db/k2-objects/(?:buf-facts-[0-9a-f]{16}\.v1|scan-table\.v24(?:\.release)?|"
    r"scan-table\.v22\.release|shard-history-[0-9a-f]{16}-[0-9a-f]{16}\.v[23])",
    rf"db/k2-objects/dev-provider/(?:objects/{HEX}\.o(?:\.digest)?|{HEX}(?:\.jobs)?\.lock|"
    rf"{HEX}/(?:receipt|libblood_rt_dev\.dylib))",
    rf"db/k2-objects/dev-arm64/streams/{HEX}\.(?:bin|lock|k2\.(?:hot|index|receipt))",
    rf"(?:db/k2-objects|cache/blood/objs)/object_receipt/{HEX}\.(?:k2r|k2g|glueset)",
    rf"cache/blood/(?:\.prune\.lock|plan\.key|v1/bin-id/{HEX}\.cache)",
    rf"cache/blood/v1/run/{HEX}/bin",
    r"cache/blood/k2-std/[0-9a-f]{74}/proofs/[0-9a-f]{76}/(?:behavior-[0-9]+|"
    r"proof\.lock|std\.proof|std\.front|intern\.pack|memo\.pack)",
    r"cache/blood/toolchain/k2-tables/k2-tables-[0-9a-f]{74}\.v1\.memo",
    rf"cache/blood/toolchain/derived/clang-wasm32\.v1-{HEX}\.cache",
    rf"cache/blood/objs/(?:\.(?:gate|lease)\.lock|[oc]{HEX}\.o(?:\.rcpt)?)",
    rf"cache/blood/toolchain/(?:k2-cc/{HEX}|std-archive/libblood_std-{HEX}\.a)",
    rf"cache/blood/toolchain/std-archive/std-archive-{HEX}\.v2\.memo",
    r"cache/blood/toolchain/derived/(?:cc-identity\.v[56]\.cache|darwin-ld-(?:path|shim-0)\.blake3|"
    r"darwin-ld\.v3-aarch64-apple-darwin\.cache)",
]))


def disposable(parts, *, size=None):
    name = "/".join(parts)
    # A standalone `blood run` leaves two zero-byte locks next to its
    # cached executable. Never infer that a populated lock is disposable.
    return GENERATED.fullmatch(name) is not None or (size == 0 and RUN_LOCK.fullmatch(name) is not None)


def same(parent, name, fd):
    require(private.identity(os.stat(name, dir_fd=parent, follow_symlinks=False))
            == private.identity(os.fstat(fd)), "scratch entry replaced")


@contextlib.contextmanager
def directory(parent, name, expected=None):
    fd = os.open(name, private.DIR, dir_fd=parent)
    try:
        private.verify_dir(fd, destination=True)
        require(os.fstat(fd).st_dev == os.fstat(parent).st_dev, "nested scratch mount")
        if expected is not None:
            require(lease.identity(fd) == expected, "scratch directory replaced")
        same(parent, name, fd)
        yield fd
        same(parent, name, fd)
    finally:
        os.close(fd)


# Preserve generated reports separately, including an isolated OpenCode
# client's own log. Unknown files, links and oversized logs stay in place.
REPORTS = {
    ("db", "test-runs"): re.compile(r"timings\.json|run-[0-9]{6}\.json"),
    ("home", ".local", "share", "opencode", "log"): re.compile(r"opencode\.log"),
}


def preserve_reports(layout, work, receipt):
    saved = {}
    destination = layout.home / ".local/state/workstation/build-reports" / receipt["lease_id"]
    for parts, pattern in REPORTS.items():
        with contextlib.ExitStack() as stack:
            logs = work
            for i, part in enumerate(parts):
                if not private.exists(logs, part) or not stat.S_ISDIR(
                        os.stat(part, dir_fd=logs, follow_symlinks=False).st_mode):
                    break
                expected = receipt["roots"][part] if not i else None
                logs = stack.enter_context(directory(logs, part, expected))
            else:
                for name in lease.names(logs, Budget(128)):
                    if not pattern.fullmatch(name):
                        continue
                    st = os.stat(name, dir_fd=logs, follow_symlinks=False)
                    if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or st.st_size > 1024**2:
                        continue
                    with private.regular(logs, name) as item:
                        data = os.read(item, st.st_size + 1)
                        require(len(data) == st.st_size and signature(st) == signature(os.fstat(item)),
                                "report changed during preservation")
                    mount = lease.identity(work)["mount"]
                    require(mac.admitted_mount(destination, layout.home, None) == mount,
                            "report destination mount changed")
                    with private.directory(str(destination), create=True) as out:
                        lease.private_dir(out, mount)
                        if not private.exists(out, name):
                            private.exclusive(out, name, data)
                            os.fsync(out)
                        with private.regular(out, name) as check:
                            require(os.read(check, len(data) + 1) == data, "report backup differs")
                    saved[parts + (name,)] = hashlib.sha256(data).hexdigest()
    return saved


def inventory(work, roots, budget, *, remove=False, quick=False, saved=None):
    """Never follow a link. Fast samples only count; no deletion or credit."""
    result = Usage()
    device = os.fstat(work).st_dev

    def walk(fd, prefix):
        require(len(prefix) <= MAX_DEPTH, "scratch depth limit")
        result.charged += lease.allocated(fd)
        before = signature(os.fstat(fd))
        for name in lease.names(fd, budget):
            st = os.stat(name, dir_fd=fd, follow_symlinks=False)
            require(st.st_dev == device and st.st_uid == private.UID, "foreign scratch entry")
            parts = prefix + (name,)
            if stat.S_ISDIR(st.st_mode):
                if name.casefold() == ".git":
                    require(not remove, "Git metadata held")
                    result.keep = True
                if not prefix:
                    require(name in roots, "unknown scratch directory")
                with directory(fd, name, roots[name] if not prefix else None) as child:
                    require(private.identity(st) == private.identity(os.fstat(child)),
                            "scratch directory changed")
                    walk(child, parts)
                if remove:
                    os.rmdir(name, dir_fd=fd)
                continue
            result.charged += max(st.st_blocks * 512, st.st_size)
            if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
                require(not remove, "unsafe scratch entry")
                result.keep = True
                continue
            if quick:
                continue
            known = disposable(parts, size=st.st_size)
            with private.regular(fd, name) as item:
                require(signature(st) == signature(os.fstat(item)), "scratch file changed")
                if saved and parts in saved:
                    known = st.st_size <= 1024**2 and hashlib.sha256(
                        os.read(item, st.st_size + 1)).hexdigest() == saved[parts]
                result.keep |= not known
                result.exclusive += min(mac.private_bytes(item), st.st_blocks * 512)
                if remove:
                    require(known, "unexpected scratch content; held")
                    private.unchanged(item, fd, name)
                    os.unlink(name, dir_fd=fd)
        if not remove and not quick:
            if signature(os.fstat(fd)) != before:
                raise mac.Unavailable("scratch changing during observation")

    walk(work, ())
    return result


def validate(receipt, name, owner):
    lease.exact_fields(receipt, ("schema", "kind", "owner_uid", "cache_id", "lease_id", "profile",
        "reserved_bytes", "memory_reserved_bytes", "min_free", "max_jobs", "created_at_unix",
        "boot_id", "pgid", "start", "roots"))
    require(all(type(receipt[key]) is int for key in ("schema", "owner_uid", "reserved_bytes",
        "memory_reserved_bytes", "min_free", "max_jobs", "created_at_unix", "pgid", "start"))
        and receipt["schema"] == 3 and receipt["kind"] == "workstation-build-scratch"
        and receipt["owner_uid"] == private.UID and receipt["cache_id"] == owner["cache_id"]
        and lease.ident(receipt["lease_id"]) and name == "lease-" + receipt["lease_id"]
        and receipt["profile"] == "agent" and receipt["created_at_unix"] >= 0
        and lease.MIN_RESERVATION <= receipt["reserved_bytes"] <= LIMIT
        and 64 * lease.MIB <= receipt["memory_reserved_bytes"] <= 64 * 1024**3
        and 40 * 10**9 <= receipt["min_free"] <= 10000 * 10**9
        and receipt["max_jobs"] in (1, 2) and 1 < receipt["pgid"] < 2**31
        and 0 < receipt["start"] < 2**64 and isinstance(receipt["boot_id"], str)
        and lease.resources.BOOT.fullmatch(receipt["boot_id"]), "invalid managed build receipt")
    lease.exact_fields(receipt["roots"], ROOTS)
    for value in receipt["roots"].values():
        lease.valid_identity(value)


@dataclass
class Stage:
    name: str
    work: int
    roots: dict
    path: str


@contextlib.contextmanager
def create(layout, bound):
    """Hold an inherited pin distinct from the short admission lock."""
    lease.assert_paths(layout, bound)
    name = "lease-" + secrets.token_hex(16)
    roots = {}
    os.mkdir(name, 0o700, dir_fd=bound.scratch)
    with directory(bound.scratch, name) as child:
        child_id = lease.identity(child)
        os.mkdir("work", 0o700, dir_fd=child)
        with directory(child, "work") as work:
            work_id = lease.identity(work)
    try:
        with directory(bound.scratch, name, child_id) as child:
            with directory(child, "work", work_id) as work:
                fcntl.flock(work, fcntl.LOCK_EX | fcntl.LOCK_NB)
                for key in ROOTS:
                    os.mkdir(key, 0o700, dir_fd=work)
                    with directory(work, key) as fd:
                        roots[key] = lease.identity(fd)
                yield Stage(name, work, roots, str(layout.scratch / name / "work"))
    except BaseException:
        lease.assert_paths(layout, bound)
        if private.exists(bound.ledger, name + ".json"):
            # The exec gate has closed and the waiting child has exited.
            # Reap through the same pin, identity and process checks.
            owner = lease.owner_receipt(bound.cache)
            entry = lease.ledger_entry(bound, name, owner)
            validate(entry["receipt"], name, owner)
            finish(layout, bound, name, entry, None, Budget())
        else:
            # No command could start. Only unwind original empty directories.
            with directory(bound.scratch, name, child_id) as child:
                lease.require_names(child, {"work"}, "incomplete launch held")
                with directory(child, "work", work_id) as work:
                    for key, expected in roots.items():
                        with directory(work, key, expected):
                            pass
                        os.rmdir(key, dir_fd=work)
                os.rmdir("work", dir_fd=child)
            os.rmdir(name, dir_fd=bound.scratch)
        raise


def register(layout, bound, stage, pid, request):
    lease.assert_paths(layout, bound)
    owner = lease.owner_receipt(bound.cache)
    receipt = dict(schema=3, kind="workstation-build-scratch", owner_uid=private.UID,
                   cache_id=owner["cache_id"], lease_id=stage.name[6:], profile="agent",
                   created_at_unix=int(time.time()), boot_id=mac.current_boot(), pgid=pid,
                   start=mac.start(pid), roots=stage.roots, **request)
    validate(receipt, stage.name, owner)
    with directory(bound.scratch, stage.name) as child:
        same(child, "work", stage.work)
        entry = dict(schema=1, kind="workstation-scratch-ledger-entry", receipt=receipt,
                     lease=lease.identity(child), work=lease.identity(stage.work))
        private.exclusive(child, lease.RECEIPT, lease.object_bytes(receipt))
        os.fsync(stage.work)
        os.fsync(child)
        os.fsync(bound.scratch)
        private.exclusive(bound.ledger, stage.name + ".json", lease.object_bytes(entry))
        os.fsync(bound.ledger)
        require(lease.ledger_entry(bound, stage.name, owner) == entry
                and lease.read_receipt(child, lease.RECEIPT) == receipt, "job publication failed")
    lease.assert_paths(layout, bound)
    return receipt


def terminal(entry, keep):
    return dict(schema=1, kind="workstation-build-release", retained=keep,
                digest=hashlib.sha256(lease.object_bytes(entry)).hexdigest())


def group(receipt):
    return mac.group(receipt["pgid"], receipt["start"])


def inactive(work, receipt):
    """Only kernel-confirmed absence AND an exclusive pin permit cleanup."""
    if receipt["boot_id"] == mac.current_boot() and group(receipt).count:
        return False
    try:
        fcntl.flock(work, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return False
    return True


@dataclass
class Job:
    name: str
    receipt: dict
    work_id: dict
    lease_id: dict


def finish(layout, bound, name, entry, closed, budget, *, review=False):
    """Publish the terminal record before pruning. Resume interrupted cleanup."""
    receipt = entry["receipt"]
    with directory(bound.scratch, name, entry["lease"]) as child:
        lease.private_dir(child, entry["lease"]["mount"])
        names = set(lease.names(child, budget))
        expected = {lease.RECEIPT, "work"}
        require(names == expected or (closed and (review or not closed["retained"]) and
                names in ({lease.RECEIPT}, set())), "incomplete or unknown build stage")
        if lease.RECEIPT in names:
            require(lease.object_bytes(lease.read_receipt(child, lease.RECEIPT))
                    == lease.object_bytes(receipt), "job receipt mismatch")
        if "work" in names:
            with directory(child, "work", entry["work"]) as work:
                lease.private_dir(work, entry["work"]["mount"])
                if not inactive(work, receipt):
                    require(not closed, "live pin on released job")
                    return Job(name, receipt, entry["work"], entry["lease"]), 0
                saved = {}
                if review or not closed or not closed["retained"]:
                    saved = preserve_reports(layout, work, receipt)
                usage = inventory(work, receipt["roots"], budget, saved=saved)
                if not closed:
                    closed = terminal(entry, usage.keep)
                    lease.assert_paths(layout, bound)
                    private.exclusive(bound.ledger, "release-" + name[6:] + ".json",
                                      lease.object_bytes(closed))
                    os.fsync(bound.ledger)
                # The terminal record describes the original release. Only
                # an explicit --reap may retry a previously retained stage,
                # e.g. after the owner has saved and removed unique outputs.
                if closed["retained"] and (not review or usage.keep):
                    return None, usage.charged + lease.allocated(child)
                require(not usage.keep, "changed scratch retained after release")
                lease.assert_paths(layout, bound)
                inventory(work, receipt["roots"], budget, remove=True, saved=saved)
                same(child, "work", work)
            os.rmdir("work", dir_fd=child)
        if lease.RECEIPT in names:
            with private.regular(child, lease.RECEIPT) as fd:
                require(private.read_all(fd) == lease.object_bytes(receipt), "job receipt changed")
                private.unchanged(fd, child, lease.RECEIPT)
                os.unlink(lease.RECEIPT, dir_fd=child)
        same(bound.scratch, name, child)
    os.rmdir(name, dir_fd=bound.scratch)
    os.fsync(bound.scratch)
    return None, 0


def snapshot(layout, bound, *, review=False):
    """Reap dead jobs. Missing authoritative or active state fails closed."""
    lease.assert_paths(layout, bound)
    owner = lease.owner_receipt(bound.cache)
    budget = Budget()
    lease.require_names(bound.cache, {lease.OWNER, "scratch"}, "foreign cache contents", budget)
    registered, released = set(), set()
    for filename in lease.names(bound.ledger, budget):
        kind, sep, suffix = filename.partition("-")
        require(kind in ("lease", "release") and sep and suffix.endswith(".json")
                and lease.ident(suffix[:-5]), "unknown entry in build ledger")
        (registered if kind == "lease" else released).add("lease-" + suffix[:-5])
    present = set(lease.names(bound.scratch, budget))
    require(released <= registered and registered - released <= present <= registered,
            "unmatched job ledger or scratch")
    jobs, retained = [], 0
    for name in sorted(present):
        entry = lease.ledger_entry(bound, name, owner)
        validate(entry["receipt"], name, owner)
        closed = None
        if name in released:
            closed = lease.read_receipt(bound.ledger, "release-" + name[6:] + ".json")
            require(any(lease.object_bytes(closed) == lease.object_bytes(terminal(entry, keep))
                        for keep in [True, False]), "invalid terminal receipt")
        job, kept = finish(layout, bound, name, entry, closed, budget, review=review)
        if job:
            jobs.append(job)
        retained += kept
    lease.assert_paths(layout, bound)
    require(len(jobs) <= 2, "unexpected live job count")
    return jobs, retained


def measure(bound, job, budget):
    with directory(bound.scratch, job.name, job.lease_id) as child:
        with directory(child, "work", job.work_id) as work:
            try:
                return inventory(work, job.receipt["roots"], budget)
            except (OSError, ValueError) as exc:
                # An active writer can grow, replace or unlink files during
                # a scan. Never credit partial data. Retry only this live
                # walk; authority and inactive cleanup errors remain fatal.
                raise mac.Unavailable("live scratch observation incomplete") from exc
