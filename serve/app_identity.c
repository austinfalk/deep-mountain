// Inspect an inherited listener without sending a credential to a socket to identify it.
// Build for the controller only. No code is injected into the signed worker.
#include <arpa/inet.h>
#include <libproc.h>
#include <netinet/in.h>
#include <stdint.h>
#include <string.h>
#include <sys/proc_info.h>
#include <sys/socket.h>
#include <unistd.h>

static int socket_info(pid_t pid, int fd, struct socket_fdinfo *info) {
    return proc_pidfdinfo(pid, fd, PROC_PIDFDSOCKETINFO, info, sizeof *info) == sizeof *info
        && info->psi.soi_type == SOCK_STREAM;
}

// Zero is never accepted as evidence, including when the kernel cannot report a generation.
uint64_t dm_listener(pid_t pid, int fd, int port) {
    struct socket_fdinfo info = {0};
    if (!socket_info(pid, fd, &info) || info.psi.soi_family != AF_INET ||
        info.psi.soi_kind != SOCKINFO_TCP) return 0;
    const struct tcp_sockinfo *tcp = &info.psi.soi_proto.pri_tcp;
    const struct in_sockinfo *ip = &tcp->tcpsi_ini;
    if (tcp->tcpsi_state != TSI_S_LISTEN || ntohs(ip->insi_lport) != port ||
        ip->insi_laddr.ina_46.i46a_addr4.s_addr != htonl(INADDR_LOOPBACK)) return 0;
    return ip->insi_gencnt;
}

// The controller runs as the unprivileged worker account and starts its own direct child.
int dm_worker(pid_t pid, int control, const char *executable) {
    struct socket_fdinfo info = {0};
    struct proc_bsdinfo b = {0};
    char path[PROC_PIDPATHINFO_MAXSIZE] = {0};
    if (geteuid() == 0 || geteuid() != getuid() || getegid() != getgid()) return 0;
    if (proc_pidinfo(pid, PROC_PIDTBSDINFO, 0, &b, sizeof b) != sizeof b) return 0;
    if (b.pbi_uid != getuid() || b.pbi_ruid != getuid() || b.pbi_gid != getgid() ||
        b.pbi_rgid != getgid() || b.pbi_ppid != (uint32_t)getpid()) return 0;
    return proc_pidpath(pid, path, sizeof path) > 0 && strcmp(path, executable) == 0
        && socket_info(pid, control, &info) && info.psi.soi_family == AF_UNIX;
}
