"""Read-only admission check for the macOS login service and its maintenance tools."""
import os, re, stat, subprocess, sys
from contextlib import ExitStack

CONTROL = ("private", "var", "db")
DAEMONS = ("Library", "LaunchDaemons")
DIRECTORY = "deep-mountain-control"
LABELS = tuple("com.llmserver.mlx-serve" + suffix for suffix in ("", "-trial", "-controller"))
ROOT = (0, 0)


class Hold(Exception):
    """Login ownership is absent or cannot be established."""


def directory(stack, parent, name):
    fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
    stack.callback(os.close, fd)
    info = os.fstat(fd)
    if (info.st_uid, info.st_gid) != ROOT or stat.S_IMODE(info.st_mode) != 0o755:
        raise Hold
    return fd


def parent_dir(stack, components):
    fd = None
    for name in ("/", *components):
        fd = directory(stack, fd, name)
    return fd


def snapshot():
    with ExitStack() as stack:
        parent = parent_dir(stack, CONTROL)
        daemons = parent_dir(stack, DAEMONS)
        for label in LABELS:
            try:
                os.stat(label + ".plist", dir_fd=daemons, follow_symlinks=False)
            except FileNotFoundError:
                continue
            raise Hold
        # Only an absent enrollment directory permits legacy behavior. A missing
        # file inside it is an interrupted transition, including on rollback.
        try:
            folder = directory(stack, parent, DIRECTORY)
        except FileNotFoundError:
            return "legacy", None
        fd = os.open("mode", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder)
        stack.callback(os.close, fd)
        info = os.fstat(fd)
        if ((info.st_uid, info.st_gid) != ROOT or info.st_mode != stat.S_IFREG | 0o444
                or info.st_nlink != 1 or info.st_size != 41):
            raise Hold
        match = re.fullmatch(rb"1 login ([0-9a-f]{32})\n", os.read(fd, 42))
        if not match or os.fstat(fd).st_ctime_ns != info.st_ctime_ns:
            raise Hold
        return match[1].decode("ascii"), (info.st_dev, info.st_ino, info.st_ctime_ns)


def require_absent(label):
    # A registered job without a running process is still a competing owner.
    result = subprocess.run(["/bin/launchctl", "print", "system/" + label],
                            capture_output=True, timeout=3, env={"LC_ALL": "C"})
    absent = f'Bad request.\nCould not find service "{label}" in domain for system\n'.encode()
    if (result.returncode, result.stdout, result.stderr) != (113, b"", absent):
        raise Hold


def current(expected=None):
    try:
        if sys.platform == "darwin":
            before = snapshot()
            for label in LABELS:
                require_absent(label)
            if snapshot() != before:
                raise Hold
            generation = before[0]
        else:
            # Portable recipe checks and CPU fixtures have no macOS launchd domain.
            generation = "legacy"
        if (os.environ.get("DM_LOGIN_GENERATION", generation) != generation
                or expected is not None and expected != generation):
            raise Hold
        return generation
    except (OSError, subprocess.SubprocessError) as error:
        raise Hold from error


if __name__ == "__main__":
    try:
        print(current(*sys.argv[1:]))
    except (Hold, TypeError):
        sys.exit("REFUSED: cannot confirm login ownership")
