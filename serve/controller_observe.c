// Compile with app_identity.c for the independent supervisor only.
// Inspect metadata for one known process. Never read file or socket contents.
#include <arpa/inet.h>
#include <fcntl.h>
#include <libproc.h>
#include <netinet/in.h>
#include <stdint.h>
#include <string.h>
#include <sys/proc_info.h>
#include <sys/socket.h>
#include <sys/stat.h>

uint64_t dm_started(pid_t pid, pid_t parent, uid_t uid, gid_t gid, const char *executable) {
    struct proc_bsdinfo b = {0};
    char path[PROC_PIDPATHINFO_MAXSIZE] = {0};
    if (pid <= 1 || parent <= 0 || !uid || !gid || !executable ||
        proc_pidinfo(pid, PROC_PIDTBSDINFO, 0, &b, sizeof b) != sizeof b ||
        b.pbi_pid != (uint32_t)pid || b.pbi_ppid != (uint32_t)parent ||
        b.pbi_uid != uid || b.pbi_ruid != uid || b.pbi_svuid != uid ||
        b.pbi_gid != gid || b.pbi_rgid != gid || b.pbi_svgid != gid ||
        !b.pbi_start_tvsec || b.pbi_start_tvusec >= 1000000 ||
        proc_pidpath(pid, path, sizeof path) <= 0 || strcmp(path, executable)) return 0;
    return b.pbi_start_tvsec * 1000000 + b.pbi_start_tvusec;
}

int dm_empty_reader(pid_t pid, int fd, uid_t owner, uint32_t device, uint64_t inode) {
    struct vnode_fdinfo v = {0};
    if (pid <= 1 || fd < 3 || !owner || !device || !inode ||
        proc_pidfdinfo(pid, fd, PROC_PIDFDVNODEINFO, &v, sizeof v) != sizeof v) return 0;
    const struct vinfo_stat *st = &v.pvi.vi_stat;
    // proc_fileinfo reports kernel access bits, unlike fcntl(F_GETFL).
    return (v.pfi.fi_openflags & (FREAD | FWRITE)) == FREAD && !v.pfi.fi_offset &&
        st->vst_dev == device && st->vst_ino == inode && st->vst_uid == owner &&
        st->vst_mode == (S_IFREG | 0600) && !st->vst_nlink && !st->vst_size;
}

// A bounded snapshot must include just one accepted copy of this connection.
int dm_connected(pid_t pid, int port, int client) {
    struct proc_fdinfo fds[4096];
    if (pid <= 1 || port <= 1024 || port > 65535 || client <= 1024 || client > 65535 ||
        port == client) return -1;
    int size = proc_pidinfo(pid, PROC_PIDLISTFDS, 0, fds, sizeof fds);
    if (size <= 0 || size >= (int)sizeof fds || size % sizeof *fds) return -1;
    int matches = 0;
    for (size_t i = 0; i < size / sizeof *fds; ++i) {
        if (fds[i].proc_fdtype != PROX_FDTYPE_SOCKET) continue;
        struct socket_fdinfo s = {0};
        int fd = fds[i].proc_fd;
        if (proc_pidfdinfo(pid, fd, PROC_PIDFDSOCKETINFO, &s, sizeof s) != sizeof s) return -1;
        if (s.psi.soi_type != SOCK_STREAM || s.psi.soi_family != AF_INET ||
            s.psi.soi_kind != SOCKINFO_TCP) continue;
        const struct tcp_sockinfo *tcp = &s.psi.soi_proto.pri_tcp;
        const struct in_sockinfo *ip = &tcp->tcpsi_ini;
        if (tcp->tcpsi_state == TSI_S_ESTABLISHED &&
            ntohs(ip->insi_lport) == port && ntohs(ip->insi_fport) == client &&
            ip->insi_laddr.ina_46.i46a_addr4.s_addr == htonl(INADDR_LOOPBACK) &&
            ip->insi_faddr.ina_46.i46a_addr4.s_addr == htonl(INADDR_LOOPBACK)) ++matches;
    }
    return matches == 1 ? 1 : matches == 0 ? 0 : -1;
}
