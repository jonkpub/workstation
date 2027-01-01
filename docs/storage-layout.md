# Thin workstation storage

The stage-one commands inspect disk use and potential migration paths. They are read-only and leave installed tools, configuration, scheduled jobs and service state unchanged. The separate stage-two/three admission command below can explicitly reserve an empty private Linux scratch stage; no runtime or job is activated.

```sh
workspace storage plan
workspace storage status --profile headless --json
workspace cache status
workspace cache gc --plan --json
```

The last command deliberately has no apply mode. It reports usage and holds;
it does not approve deleting anything.

**macOS:** until a dedicated native worker has proven the no-materialization
policy, these commands are lexical-only shell reports. The launcher dispatches
before resolving its own symlink, importing Python, probing HOME or calling
Git or filesystem tools. The workspace launcher uses the trusted
`#!/bin/zsh -f` shebang to skip user startup files such as .zshenv; the
system /etc/zshenv is still run by zsh and must be trusted. Existing commands
retain the shell's inherited environment. Paths are intended strings, not verified identities;
the source checkout is unknown, every inventory and over-budget value is
held/unknown, and candidates remain empty. Apple [TN3150](https://developer.apple.com/documentation/technotes/tn3150-getting-ready-for-data-less-files)
warns that even metadata calls on intermediate dataless directories can
materialize data. Do not substitute du, bdu, stat, or a traversal. A future
dedicated native process must set and read back the public
`IOPOL_TYPE_VFS_MATERIALIZE_DATALESS_FILES` /
`IOPOL_MATERIALIZE_DATALESS_FILES_OFF` process policy (see the public XNU [resource.h](https://raw.githubusercontent.com/apple-oss-distributions/xnu/main/bsd/sys/resource.h)
and [stat.h](https://raw.githubusercontent.com/apple-oss-distributions/xnu/main/bsd/sys/stat.h) headers)
and validate dataless handling in an explicit, separately authorized fixture before enabling scan.

**Linux:** reports actual allocated and logical bytes for named managed and
legacy trees using descriptor-relative no-follow metadata only (regular files
use O_PATH). A shared five-second deadline, 200,000-entry limit and depth
limit apply to the complete diagnostic. Unknown filesystem types and nested
mount IDs, including same-device bind mounts, are held; entries known as
mountpoints from kernel metadata are skipped before probing. Identity changes,
untrusted ownership, symlinks, hardlinks, special files and incomplete scans
are held. Mount metadata is a snapshot, not a filesystem-level guarantee
against concurrent same-user mount/path changes. Partial totals are lower
bounds, not reclaimable bytes, and blocked root totals are unknown. No
machine-private file contents, unrelated projects, user-managed language
stores, or network lookup. Git size is admitted only for an exact ordinary
local .git directory; linked/alternate/promisor/include arrangements are
held. Only local config key names are requested from Git, with includes
disabled; no config values are read into the diagnostic. Lazy fetch, redirects through Git configuration, prompts,
protocols and replacements are disabled. Git subprocess stdout is streamed
with a 4 MiB tree or 64 KiB metadata limit, stderr is limited to 64 KiB,
and a shared scan deadline kills and reaps aborted children (bounded cleanup;
a kernel-stalled child is held). No parent-repo fallback. APFS
snapshots/clones, compression, sparse files and cross-tree hardlinks make
aggregate footprint totals unsuitable as reclaim estimates.

## Future path contract

The optional dotfiles profile owns configuration only. The standalone workstation and toolchain builds currently use separate ignored `.build` directories. The layout below is a proposal for a future migration. Preserve existing installations and Git history.

| Role | Proposed location |
| --- | --- |
| Installed code and tools | `~/.local/opt/workstation/` |
| Shared managed compiler | `toolchains/TOOL/VERSION/OS-ARCH-ABI/ARCHIVE_SHA256/` under install |
| Immutable runtime generation | `generations/GENERATION_SHA256/` under install |
| Activation/rollback records | `active.json`, `previous.json` under install |
| Stable launcher | `launcher` under install, managed `~/.local/bin/workspace` entry |
| Managed rebuildable cache, Linux | `${XDG_CACHE_HOME:-~/.cache}/workstation` (below canonical HOME) |
| Managed rebuildable cache, macOS | `~/Library/Caches/org.jonkpub.workstation` |
| Isolated build stages | `scratch/LEASE_ID/` under managed cache, separately budgeted |
| Future managed receipts/log state | `~/.local/state/workstation/`, separate from cache |
| Existing private data, unchanged | `~/.local/share/workstation/`, `~/.local/share/dev-stack/` |

The first installed generation will package the stable planner/CLI scripts,
native planner and required locked Node runtime dependencies, not depend on
mutable checkout builds. Keep source root and runtime root distinct: an
explicit checked source-root reference is for source management, scans or
sync, not executing mutable checkout code on service startup. Existing
regular user files/links are not overwritten. A later activation uses an
atomic ownership-checked record and validates the launcher and generation.

Reuse compatible **user-managed** tools when the exact required version,
platform/ABI and executable identity are verified. Otherwise install one
verified workstation-owned version per tool/version/platform/archive hash,
shared across worktrees. Keep Cargo's existing user store, Rustup, Homebrew,
system packages and other project caches out of the controlled store;
never move or garbage-collect them to make a size report look smaller.
For an owned fallback, installed Rustup toolchains are separate from
rebuildable Cargo registries/downloads, and per-project target directories
use managed scratch or cache with a distinct build-input key.

Use Blood's supported `BLOOD_CACHE_DIR` for the shared public package cache
and an explicit mutable `--db` (BLOOD_DB) per workspace outside its checkout.
Never share a mutable compiler database across independent workspaces or
concurrent builds; key isolated stores by canonical workspace identity and
build input/toolchain identity, not merely compiler version. Package objects
can be shared when verified. Cache package objects separately from compiler
databases.
The managed namespace plan includes downloads, blood/pkg, blood/db,
thorn, cargo, npm, bpack and scratch. Confirm actual supported Thorn/Casket
cache configuration before relocating it; do not invent environment
variables or redirect paths with symlinks. Pin build keys to source/lock,
platform, compiler, recipe and flags. An installed generation references
shared toolchains instead of copying them. Existing optional Bleed and
Transfuse paths and opt-ins are unchanged; later separate verified build
stages may reuse compatible pinned compiler versions without enabling either
app or any MCP automatically.

## Generation receipt v1

[`storage-receipt.schema.json`](../config/workstation/storage-receipt.schema.json)
defines a source commit and tree, supported platform tuple, input digests,
managed archive or verified external executable identities, and installed
relative output paths, SHA-256, sizes and modes. No private path, key,
credential or log contents belong in a receipt. The generation identifier
is SHA-256 of ASCII, sorted, compact JSON of all fields except `generation`
(`json.dumps(..., sort_keys=True, separators=(",", ":"), ensure_ascii=True)`).
The Python validator also checks exact fields, case-fold aliases and
ancestor/descendant collisions within each input or output namespace, unique
tool identities, component restrictions, and the identifier. Source commit/tree hashes are syntax checks only. A valid receipt is **not**
proof that files or a third-party executable were authenticated: later setup must
verify actual bytes, permissions, platform and expected source before
publication. Machine-local external path resolution and leases will use
separate private receipts.

## Stage two: explicit scratch admission, Linux only

```sh
workspace storage stage --bytes 1048576 --plan --json
workspace storage stage --bytes 1048576 --apply --json
```

The default is preview. The explicit apply creates a new **empty private
build stage** under the managed cache's scratch root, not the checkout.
It never runs a compiler, starts a service, migrates an installed runtime,
releases a reservation or deletes any file. Existing setup/build commands
are unchanged. The new stage is an admission/reservation mechanism,
**not an OS-level quota or a sandbox for arbitrary compiler writes**.
A future reviewed build adapter must enforce a process lease and monitor
its writes; a kernel/filesystem quota would be a separate platform decision.

The reservation price is an explicit integer byte amount (minimum 1 MiB,
maximum profile scratch budget minus overhead). **Stage two has exactly one
canonical Linux scratch root per HOME**, `~/.cache/workstation/scratch`.
Other `XDG_CACHE_HOME` values are held before accessing the alternative;
the stage-one diagnostics' configurable paths are unchanged. This
reservation worker admits only glibc Linux x86-64. The standalone
workstation's Linux ARM64 setup/build support does not admit the scratch
worker on ARM64; its plan and apply remain held without creating files.

Initial apply creates an owner-only admission authority at
`~/.local/state/workstation-scratch-admission-v1/`, separate from the cache,
private service state and generation records. One persistent lock lives
there, not inside the cache. An immutable `binding.json` records the UID,
random cache ID, and device/inode/mount identities of the authority, lock,
cache, scratch and private append-only `leases/` ledger directory. Initialization creates these owned roots only
when authority and cache are both absent; a preexisting unbound cache,
partial initialization, unknown authority entries or missing/replaced
binding/lock/roots are held, never adopted or repaired. Preview creates
nothing; it takes a nonblocking shared lock if the authority is complete.
Apply holds the exclusive lock and the original cache/scratch descriptors,
checks current path identities before/after accounting and before creating
a lease, and creates only via the bound scratch descriptor.

Each random lease directory contains a bounded `lease.json` ownership record
(cache ID, UID, lease ID, profile, reserved bytes, creation time, reserved
state) and a private empty `work/` directory. The separate bound ledger
records every admitted lease ID, exact receipt fields and the lease/work
device, inode and mount identities in an exclusive owner-only record.
Every preview and apply matches the complete ledger and scratch entries;
a missing, displaced, replaced, shrunk or unknown lease is held, not
treated as released capacity. Apply durably creates the stage followed by
its exclusive ledger record and rechecks both before returning. Unknown paths, malformed or
duplicate receipts, different owner/cache ID, link/mount/identity changes,
incomplete scans and overdrawn reservations refuse admission. A partial
creation is retained and held for inspection, never auto-cleaned. Ordinary
cache/scratch/ledger/authority or individual lease relocation, and mount-ID changes (including after
a reboot) may hold future admission; restore the original bound paths or
wait for a separately reviewed, explicit recovery/rebind protocol. There is
no automatic rekey, migration or release. This coordinates cooperating
same-user callers and catches ordinary path replacement; deliberate
same-UID tampering with both authority and cache is not a security boundary.

For capacity, sum `max(actual allocated, reserved)` once per lease, plus
scratch-root allocation and a conservative 64 KiB admission overhead.
Actual bytes already consume disk space; free-space checks subtract only
**unspent** reservation bytes, the requested amount and overhead, preserving
a 512 MiB free floor plus the stage-three unmanaged capacity allowance. The mutable-cache cap is checked separately. All
outstanding reservations are protected until a future reviewed explicit
release protocol; even an old or empty stage is not automatically reclaimed.
The status diagnostics still report allocated footprint, not reclaimable
space. The stage plan reports both allocated and committed totals.
Active/previous generation records, the complete installed root, legacy
checkout builds, machine-private state, and other package managers are
outside its write scope. There are no GC candidates.

## Stage three: resource governor preflight (Linux reservation only)

```sh
workspace storage stage --bytes 104857600 --memory-bytes 536870912 --plan --json
workspace storage stage --bytes 104857600 --memory-bytes 536870912 --apply --json
```

The resource governor adds a **separate** memory commitment to the existing
scratch admission authority. Neither form launches a job or installs any
tool. A disk-only stage (no `--memory-bytes`) is for an empty scratch
reservation and is not a job admission. A memory-enabled reservation holds
if any disk-only reservation has unknown memory commitment, if its existing
memory scope changes, or if pressure information is absent or stale. The
full memory commitment is retained until a future reviewed release/usage
protocol; there is no reliable per-job consumption attribution yet.
Do not start a workload solely on an admission receipt.

**Filesystem:** assess the actual bound scratch filesystem with
`fstatvfs` using its held cache descriptor. Bracket the first free-space
sample and a final sample with repeated bounded per-lease allocated
inventories; an observed allocation or commitment change holds, and
admission uses the lower of both free-space samples. This rejects detected
inconsistent measurements instead of crediting freed blocks against a
stale remaining commitment or ignoring detected growth.
Require its available bytes to cover all outstanding
**remaining** commitments (`reserved - actual allocated` per lease), the
new request, 64 KiB reservation overhead, a 512 MiB free floor and a separate
128 MiB unmanaged-write allowance. Actual allocated bytes already consume
space and are not subtracted again. Overdrawn, incomplete or uncertain
allocation measures hold; no logical-length, sparse-file or reclaimable
bytes claim. The fixed allowances are conservative prototype policy, not
a universal safe operating margin for large builds. A future startup
adapter must prove all output, temporary, cache and compiler-database
paths are on the admitted filesystem(s), or separately reserve them.
The standalone compiler archive cache
`${XDG_CACHE_HOME:-$HOME/.cache}/jonkpub/blood`, private compiler extraction
under the checkout's `.build/compiler.*`, and native helper build outputs
are intentionally outside this scratch authority. The verified archive
cache and native prebuilt installation workflow remain unchanged; this
admission command neither authorizes nor bounds those existing writes.
A separate reviewed startup adapter must reserve and account for them
before using a managed job receipt.
These per-lease allocated byte totals are observations, not an atomic
filesystem snapshot. Allocation can change and return to the same measured
value between scans, or change after the final sample. The admission lock
coordinates cooperating admission callers, not arbitrary job writes. This
is not a kernel filesystem quota or a workload launch authorization.

**Memory:** sample bounded kernel `MemAvailable` and the minimum visible
cgroup-v2 headroom under `memory.max` and `memory.high` across the current
membership's visible hierarchy. A finite visible limit, same membership
and mount identities, host PSI and complete PSI at every visible cgroup
ancestor (including the root and leaf) are required. The cgroup sample uses
the maximum some/full stall rate across that hierarchy, so sibling-induced
ancestor pressure cannot be hidden by a quiet leaf. Samples are valid for
at most two seconds on the same boot, with ten-second PSI
averages at or below 10% some-stall and 1% full-stall. The admission charge
is the separately held 512 MiB memory floor, 256 MiB unmanaged headroom,
all existing memory commitments and the new commitment. Swap is reported
but never treated as RAM capacity. These conservative thresholds are
prototype policy, not performance guarantees. Hidden cgroup ancestors and
changing external loads remain outside observation. Missing kernel files,
unsupported cgroup scope, unknown/legacy commitments or changed pressure
hold admission. See the Linux kernel
[cgroup v2 documentation](https://docs.kernel.org/admin-guide/cgroup-v2.html)
and [PSI documentation](https://docs.kernel.org/accounting/psi.html).

The private authority binding now includes a kernel boot identity in
addition to device/inode/mount identities. A preexisting older binding or
new boot is held, never silently adopted or rekeyed. Memory scope and
requested bytes are immutable in the corresponding ledger and lease
receipts; exclusive admission re-samples pressure before publication and
afterward. An interrupted or postcheck-failed reservation is retained for
inspection. The existing stage-two cooperative same-UID threat boundary
still applies; deliberate tampering with both copies is not a security
boundary. No automatic deletion, process termination, release or recovery.

The Linux policy in `core/resource_governor.blood` has native test
vectors for the same arithmetic. The bootstrapping host Python
adapter is necessary before a Blood compiler/runtime exists; it validates
kernel observations and holds the private ledger lock. No compiler is
executed by the admission command. A future reviewed startup adapter must
use the exact admitted identity, keep `TMPDIR`, generated targets and
per-project `BLOOD_DB` outside tracked source, cap native build jobs, and
monitor actual resource consumption. Shared immutable package/compiler
payloads may be reused with verified identities, never a shared mutable
Blood DB. A kernel-level cgroup limit and supported filesystem quota or
sandbox would be separate enforcement mechanisms; this patch configures
neither and does not remove existing build/cache/swap data.

On macOS `workspace storage stage` remains **held**, including apply,
before resolving the launcher or probing any paths. The separate
`workspace run` entrypoint below uses a native adapter and the Blood
planner for foreground jobs only.

## Managed foreground builds on Apple Silicon

`workspace run` is the opt-in launch path. Bootstrap a reviewed kit once
with `bin/build-core` or use a matching prebuilt package. Keep the planner,
native library and launcher from the same revision. Use a trusted checkout,
tool PATH and physical home on local writable APFS.

```sh
bin/build-core --managed --isolated-home --verbose
bin/workspace run --memory-mib 1024 --scratch-mib 768 --wait-seconds 120 -- make check
bin/workspace run --reap
```

In an agent's shell, wrap the **build command** with `workspace run`. A
running OpenCode service, an existing VM, or a compiler outside that call
remains unmanaged. Start all cooperating launchers from the same real HOME.
For benchmark homes use `--isolated-home` on the launcher; setting HOME
before the launcher creates a separate authority and defeats coordination.
Nested launches fail. Use a foreground command that stays in its process
group. Detached processes, unrelated writers and deliberate same-user
tampering are outside this protocol.

### What admission enforces

* A single exclusive admission lock serializes the check, reservation and
  permission to exec. A new session waits on a pipe until the parent has
  published and re-read its registration and passed a second check.
  A closed pipe without permission leaves the command unexecuted.
* The native adapter sets and verifies the Darwin no-materialization
  policy, reads kernel pressure, swap usage and swapout counters, and
  measures process groups. The Blood `build-admission` planner holds on
  pressure, swap growth, insufficient capacity, overspent reservations or
  occupied slots. Missing or stale observations cannot authorize execution.
  The launcher retries transient holds for up to 120 seconds by default;
  use `--wait-seconds 0` for one attempt. The delay starts at 0.4 s and
  doubles on consecutive disk holds up to 5 s, or up to 2 s on repeated
  memory, pressure, scratch or overrun holds. It resets when the reason
  changes. Queues for a busy slot retain the short delay. Waiting holds
  no ledger lock; the next attempt takes fresh samples before admission.
  Disk and memory holds include the sampled free or available amount and
  requested budget. Existing commitments and host headroom also apply.
* At most two managed jobs run per authority. `--max-jobs 1` requests
  exclusive admission. A running job's stricter limit or disk floor applies
  to new requests. Host memory headroom is 1 GiB. Recognized same-user VM
  helpers (Apple Virtualization, vfkit, QEMU, VMware, Parallels or VirtualBox)
  or an unreadable live process name reduce the pool to one job and reserve
  another 512 MiB for possible growth. The probe returns only a flag. The
  VM's current footprint already affects available memory. Builds also
  serialize when the compressor occupies at least a quarter of physical RAM
  and available RAM is below a quarter. These conservative heuristics
  cannot prevent an external VM starting after admission.
  Available RAM is estimated
  from free pages (including speculative pages) and file-backed pages
  bounded by inactive pages, excluding wired and compressor occupancy.
  An active group's outstanding charge is its reservation less the lower
  bracketed estimate of resident footprint, capped per process by RSS.
  Full footprint is checked for overrun. Swap adds no capacity.
* The defaults are 1,024 MiB RAM and 768 MiB scratch per job, 2 GiB
  aggregate scratch including retained jobs, and a 100 GB free-space floor.
  `--min-free-gb` permits an explicitly smaller floor (minimum 40) only
  while already below 100 GB. Admission also reserves 128 MiB for other
  disk writers and 64 KiB overhead. Charge live reservations in full
  against the scratch cap. Against filesystem free space subtract only
  outstanding bytes: give credit for APFS-private allocation already
  consumed, never the apparent size of a shared clone. Scratch usage
  charges the greater of file length and allocated bytes per file.
* These are **launch gates**. The supervisor samples the process group and
  scratch while it runs. `--verbose` reports sampled peaks, the maximum
  live write counter and observation gaps. Short spikes can be missed.
  Each child requests one to three Blood workers based on physical cores
  and up to six shared jobserver slots, plus conservative Make, CMake,
  Cargo, Go and OpenMP settings. Tools may ignore them or
  launch additional helpers. There is no kernel RAM cap, filesystem quota,
  sandbox or eviction of running work. External outputs and writes that
  bypass the designated paths still need their own budgets.

A timeout or observed budget overrun of an otherwise successful command
returns 75. Check diagnostics before retrying: an overrun can leave usable
outputs. A launched command's failure status takes precedence over a
sampled overrun. Explicit cancellation is forwarded to that child group.
A permanent safety check failure stops the launcher for review.

### Ownership, cleanup and rollback

The existing private authority under `~/.local/state/workstation-scratch-admission-v1`
binds the lock, ledger and cache to their APFS volume UUIDs and inodes.
Each job owns one `lease-…/work` under
`~/Library/Caches/org.jonkpub.workstation/scratch/`. `TMPDIR`, `TMP`, `TEMP`,
`XDG_CACHE_HOME`, `BLOOD_CACHE_DIR` and `BLOOD_DB` point into it.
`--isolated-home` also redirects HOME and XDG config, state and data.
Keep sources and intended outputs in the checkout or another durable
location. Use the separate Blood provider's `with-blood --verified` inside
the gate for a compatible shared compiler. Never share a writable Blood DB.

Normal exit, another launch or `--reap` checks boot, group identity and
the inherited directory lock. After supervisor death a surviving group
keeps its reservation. A prior boot's process IDs cannot prove liveness
on this boot. Only an inactive, bound job can receive an append-only
terminal record. A later reap can resume interrupted cleanup. Partial
publication, unexpected entries, broken identity or unverified state hold
for inspection; never reset the authority to bypass them.

Cleanup recognizes specific generated compiler files, job-local temporary
files and Bun's extracted library. It saves matching Blood test reports
and the isolated OpenCode log (up to 1 MiB each) under
`~/.local/state/workstation/build-reports/LEASE_ID/` and verifies the
bytes. Unknown material, Git metadata and links prevent automatic pruning.
Review retained bytes privately. After saving any unique files elsewhere,
an explicit `--reap` can retry retained stages. All identity and content
checks still apply; an ordinary launch leaves those stages in place.
Receipts and preserved reports grow
separately from scratch; no history is silently rotated. `--reap` prints
the live job count and retained scratch charge. It never scans global temp,
personal caches, old installs or swap.

For rollback, stop submitting managed jobs, let active work finish, and
use the same kit to reap and inspect retained material. Resume the previous
ordinary build command. Keep both the matching kit and private authority
for recovery. No installation, service or boot setting changes.

## Proposed quota and cleanup policy

| Profile | Mutable cache | Installed core/toolchain budget | Build scratch lease default |
| --- | ---: | ---: | ---: |
| Desktop | 1 GiB | 2 GiB | 2 GiB |
| Headless / agent | 512 MiB | 1.5 GiB | 2 GiB |

The stage-two/three command uses these limits for empty scratch reservation admission only; other targets and hard enforcement are not implemented. Future setup
must reserve measured/estimated capacity before writes, enforce aggregate
managed-cache admission, evict only verified unreferenced least-recently-used
objects, and remeasure and enforce the budget after each operation. Keep the
active generation and one previous generation; retain other toolchains only
for explicit version pins, generation references or active leases. No
infinite version accumulation or duplicated compressed archives unless an
explicit offline pin fits the budget. Separately budget optional builds
(e.g. full Bleed may request a bounded 6 GiB build lease) and fail before
writing if space cannot be reserved; larger budgets require explicit choice.
Never delete active data or silently exceed limits to satisfy setup.

Owned cache GC uses protected generation references, verified receipts,
boot/process identity leases, a lock, descriptor-relative operations,
canonical paths and no-follow checks. Unknown files, other principals'
files, symlinks/hardlinks, changed entries, active builds, and private app
or service state are not eviction candidates. A managed wrapper must limit
or abort bounded third-party build stages and recheck size before reporting
success; without filesystem quotas there may be a transient write race.
Do not alter the user's disk partitions or claim OS-level hard quota
enforcement that is not present.

## Review and migration sequence

1. **Stage one:** resolver, manifest schema, read-only plan,
   size and ignored-artifact ratchets. No switches, new services,
   automatic cleanup or installation.
2. **Stage two/three:** admit empty owned Linux scratch reservations,
   with a persistent authority and optional separate memory commitment.
   Later migrate the standalone Blood/Thorn and host builds behind the
   contract, reusing exact compatible external tools where appropriate.
   Package installed dependencies and test actual setup without checkout
   build trees. The Apple Silicon foreground launcher exercises monitoring
   and release for its own jobs. Linux launch and general GC remain separate.
3. Publish a new generation beside the active legacy installation with
   explicit plan/apply and rollback. Verify fresh-home integration twice,
   CLI parity, state preservation and independent startup, then explicitly
   cut over the stable launcher. Keep the old build while any process or
   user pin still references it. Only after rollback health passes offer
   scoped removal of proven unused legacy outputs.
4. The separately reviewed Switchblade/resident Blood work is not part of
   the current stable stack or this change. If it merges independently,
   adapt its existing launchd/systemd service to the immutable generation;
   retain authenticated loopback API, paired plugin, service key, private
   state and power/lease journals. Stop/start only after health and journal
   checks and retain the old generation for rollback. Do not fold in an
   unreviewed recovery branch.

Keep provider-neutral .agent and AGENTS policy, existing stable branch names,
feature branches from dev, reviewed squash merges into dev and separate stable
promotion. Cross-platform tests must cover current stable Linux glibc x86-64
headless/agent and Mac ARM64 (native Thorn requires macOS 26+), host desktop
and two-checkout compiler reuse; unsupported platforms fail before writes.
Future ARM64 Linux support requires its own reviewed release and tests.
Test hostile paths/ACLs, concurrent reservations, stale leases, corrupt
archives, interrupted publication, missing dependencies, rollback, unchanged
private state and absence of repo-generated output. The fixtures exercise the read-only contract, Linux metadata bounds and
local Git admission, fake Darwin lexical dispatch with no external tools,
strict schemas, empty reservation/ledger/identity races, and synthetic
resource-pressure observation. The Apple Silicon tests also exercise
real process groups and APFS in disposable homes, with controlled capacity
observations. No service restart, runtime migration or OS quota is exercised.
