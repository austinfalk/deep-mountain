/* Unprivileged, non-setuid launchd entry point for a reviewed temporary job.
 * Replace this process so the launchd PID remains the listener PID. */
#include <fcntl.h>
#include <stdio.h>
#include <string.h>
#include <sys/file.h>
#include <sys/stat.h>
#include <unistd.h>
#ifdef __APPLE__
#include <errno.h>
#include <sys/acl.h>
#endif

static int control(const char *path, uid_t owner) {
    int fd = open(path, O_RDONLY | O_NONBLOCK | O_NOFOLLOW);
    struct stat st;
    if (fd < 0) return -1;
    if (fd <= STDERR_FILENO || fstat(fd, &st) || !S_ISREG(st.st_mode) ||
        st.st_uid != owner || st.st_gid != getgid() || st.st_nlink != 1 || (st.st_mode & 07027)) {
        close(fd);
        return -1;
    }
#ifdef __APPLE__
    /* On an open file macOS reports ENOENT when there is no extended ACL. */
    acl_t acl = acl_get_fd_np(fd, ACL_TYPE_EXTENDED);
    if (acl || errno != ENOENT) {
        if (acl) acl_free(acl);
        close(fd);
        return -1;
    }
#endif
    return fd;
}

static int launch(char **args, uid_t owner) {
    int gate = control(args[1], owner);
    if (gate < 0 || flock(gate, LOCK_EX | LOCK_NB) || fcntl(gate, F_SETFD, 0))
        return 73;
    /* The operator changes this marker only while holding the same gate. */
    int enabled = control(args[2], owner);
    char mode[7];
    if (enabled < 0 || read(enabled, mode, sizeof mode) != 6 ||
        memcmp(mode, "trial\n", 6) != 0)
        return 74;
    close(enabled);
    char home[1024], tmp[1024];
    if (strlen(args[3]) > sizeof tmp - 10) return 75;
    snprintf(home, sizeof home, "HOME=%s", args[3]);
    snprintf(tmp, sizeof tmp, "TMPDIR=%s/", args[3]);
    char *env[] = {"PATH=/usr/bin:/bin", home, tmp, NULL};
    umask(077);
    execve(args[4], args + 4, env);
    return 76;
}

int main(int argc, char **argv) {
    if (!getuid() || getuid() != geteuid() || getgid() != getegid() ||
        argc < 8 || strcmp(argv[4], "/usr/bin/sandbox-exec") || strcmp(argv[5], "-f"))
        return 72;
    return launch(argv, 0);
}
