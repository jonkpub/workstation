/* Native observations for the managed build worker only. No path inputs,
 * process termination, or admission policy. All errors hold new launches. */
#define _DARWIN_C_SOURCE
#include <errno.h>
#include <libproc.h>
#include <mach/mach.h>
#include <signal.h>
#include <stdint.h>
#include <string.h>
#include <sys/attr.h>
#include <sys/mount.h>
#include <sys/resource.h>
#include <sys/sysctl.h>
#include <unistd.h>
#include "../core/traversal_guard.h"

int ws_protect(void) {
    return workspace_traversal_enable_impl() && workspace_traversal_readback_impl();
}

static int metric(const char *name, void *dst, size_t bytes) {
    size_t n = bytes;
    return !sysctlbyname(name, dst, &n, NULL, 0) && n == bytes;
}

int ws_boot(char out[37]) {
    return workspace_traversal_readback_impl() &&
           metric("kern.bootsessionuuid", out, 37) && out[36] == 0;
}

/* st_dev is not stable across reboot. Bind to the APFS volume UUID and
 * compare inode numbers inside that volume. No reliance on mount names. */
int ws_volume(int fd, unsigned char out[16]) {
    struct statfs fs;
    struct attrlist attrs = {.bitmapcount = ATTR_BIT_MAP_COUNT,
                             .volattr = ATTR_VOL_INFO | ATTR_VOL_UUID};
    struct { uint32_t length; unsigned char uuid[16]; } result;
    if (!workspace_traversal_readback_impl() || fstatfs(fd, &fs) ||
        !(fs.f_flags & MNT_LOCAL) || (fs.f_flags & MNT_RDONLY) ||
        strcmp(fs.f_fstypename, "apfs") ||
        fgetattrlist(fd, &attrs, &result, sizeof(result), 0) ||
        result.length != sizeof(result)) return 0;
    memcpy(out, result.uuid, 16);
    return 1;
}

/* Only APFS-private allocation may reduce an outstanding disk commitment.
 * Unsupported attributes give no credit. This is not a reclaim estimate. */
uint64_t ws_private(int fd) {
    struct attrlist attrs = {.bitmapcount = ATTR_BIT_MAP_COUNT,
                             .commonattr = ATTR_CMN_RETURNED_ATTRS,
                             .forkattr = ATTR_CMNEXT_PRIVATESIZE};
    struct { uint32_t length; attribute_set_t returned; off_t bytes; } result;
    if (!workspace_traversal_readback_impl() ||
        fgetattrlist(fd, &attrs, &result, sizeof(result), FSOPT_ATTR_CMN_EXTENDED) ||
        result.length != sizeof(result) ||
        !(result.returned.forkattr & ATTR_CMNEXT_PRIVATESIZE) ||
        result.bytes < 0) return 0;
    return (uint64_t)result.bytes;
}

int ws_host(uint64_t out[8]) {
    uint64_t total = 0;
    uint32_t pressure = 0, cores = 0;
    struct xsw_usage swap;
    vm_statistics64_data_t v = {0};
    mach_msg_type_number_t n = HOST_VM_INFO64_COUNT;
    if (!workspace_traversal_readback_impl() ||
        !metric("hw.memsize", &total, sizeof(total)) ||
        !metric("hw.physicalcpu", &cores, sizeof(cores)) ||
        !metric("kern.memorystatus_vm_pressure_level", &pressure, sizeof(pressure)) ||
        !metric("vm.swapusage", &swap, sizeof(swap)) ||
        !total || !cores || !pressure || swap.xsu_used > swap.xsu_total) return 0;
    host_t host = mach_host_self();
    kern_return_t rc = host_statistics64(host, HOST_VM_INFO64, (host_info64_t)&v, &n);
    mach_port_deallocate(mach_task_self(), host);
    if (rc != KERN_SUCCESS || n < HOST_VM_INFO64_REV1_COUNT ||
        !vm_page_size || v.free_count < v.speculative_count) return 0;
    /* free_count already includes speculative pages. Bound the file-backed
     * estimate by inactive pages; never add swap or compressor contents. */
    uint64_t page = vm_page_size;
    uint64_t idle = v.external_page_count > v.speculative_count ?
        v.external_page_count - v.speculative_count : 0;
    if (idle > v.inactive_count) idle = v.inactive_count;
    uint64_t available = ((uint64_t)v.free_count + idle) * page;
    uint64_t fixed = ((uint64_t)v.wire_count + v.compressor_page_count) * page;
    if (fixed > total || available > total) return 0;
    out[0] = total;
    out[1] = available < total - fixed ? available : total - fixed;
    out[2] = pressure;
    out[3] = swap.xsu_used;
    out[4] = v.swapouts;
    out[5] = v.compressor_page_count * page;
    out[6] = cores;
    out[7] = v.free_count * page;
    return 1;
}

static int usage(pid_t pid, struct rusage_info_v2 *r) {
    return !proc_pid_rusage(pid, RUSAGE_INFO_V2, (rusage_info_t *)r) &&
           r->ri_proc_start_abstime != 0;
}

/* Reserve room for an independent VM before macOS reports pressure. Only
 * inspect same-user kernel process names, never arguments, files or IPC.
 * No name or PID leaves this probe. Unknown live names restrict the pool. */
int ws_vm_busy(void) {
    pid_t pids[8192];
    if (!workspace_traversal_readback_impl()) return -1;
    int size = proc_listpids(PROC_UID_ONLY, geteuid(), pids, sizeof(pids));
    if (size <= 0 || (size_t)size >= sizeof(pids) || size % sizeof(pid_t)) return -1;
    for (size_t i = 0; i < (size_t)size / sizeof(pid_t); ++i) {
        char name[64] = {0};
        if (pids[i] <= 1) continue;
        if (proc_name(pids[i], name, sizeof(name)) <= 0) {
            if (kill(pids[i], 0) && errno == ESRCH) continue;
            return 1;
        }
        name[sizeof(name)-1] = 0;
        if (!strcmp(name, "vfkit") || !strcmp(name, "vmware-vmx") ||
            !strcmp(name, "prl_vm_app") || !strcmp(name, "VirtualBoxVM") ||
            !strncmp(name, "com.apple.Virtualization.", sizeof("com.apple.Virtualization.")-1) ||
            !strncmp(name, "qemu-system-", sizeof("qemu-system-")-1)) return 1;
    }
    return 0;
}

uint64_t ws_start(int pid) {
    struct rusage_info_v2 r;
    return pid > 1 && usage(pid, &r) ? r.ri_proc_start_abstime : 0;
}

/* The launcher starts a new session. A live group remains charged even
 * after its leader exits. Never infer death from an empty/partial proc list. */
int ws_group(int pgid, uint64_t start, uint64_t out[4]) {
    enum { MAX_PIDS = 1024 };
    int pids[MAX_PIDS];
    if (!workspace_traversal_readback_impl() || pgid <= 1 || !start) return 0;
    memset(out, 0, 4 * sizeof(*out));
    if (killpg(pgid, 0)) return errno == ESRCH;
    int n = proc_listpgrppids(pgid, pids, sizeof(pids));
    if (n <= 0 || n >= MAX_PIDS) return 0;
    for (int i = 0; i < n; ++i) {
        pid_t pid = pids[i];
        struct rusage_info_v2 r;
        struct proc_bsdshortinfo b;
        if (pid <= 1 || !usage(pid, &r) ||
            proc_pidinfo(pid, PROC_PIDT_SHORTBSDINFO, 0, &b, sizeof(b)) != sizeof(b) ||
            b.pbsi_pid != (uint32_t)pid || b.pbsi_pgid != (uint32_t)pgid ||
            b.pbsi_uid != geteuid() || ws_start(pid) != r.ri_proc_start_abstime ||
            (pid == pgid && r.ri_proc_start_abstime != start)) return 0;
        /* Footprint includes compressed memory. Never credit more than
         * resident bytes or footprint, and never sum shared RSS as usage. */
        uint64_t credit = r.ri_phys_footprint < r.ri_resident_size ?
            r.ri_phys_footprint : r.ri_resident_size;
        if (__builtin_add_overflow(out[1], r.ri_phys_footprint, &out[1]) ||
            __builtin_add_overflow(out[2], credit, &out[2]) ||
            __builtin_add_overflow(out[3], r.ri_diskio_byteswritten, &out[3])) return 0;
    }
    out[0] = (uint64_t)n;
    return 1;
}
