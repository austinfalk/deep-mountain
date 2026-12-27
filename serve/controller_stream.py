"""Read a local control stream without silently accepting descriptors.

Darwin can install rights even when a plain recv() discards ancillary
data. Always provide enough space, account for every installed descriptor
and exclude process creation until they are closed or non-inheritable.
Use one reader per stream. Never peek at descriptor-bearing messages.
"""
from array import array
from contextlib import contextmanager, ExitStack
import math
import os
import select
import socket
import sys
import time


class Refused(ValueError):
    """Discard this channel."""


def remaining(deadline):
    left = deadline - time.monotonic()
    if not math.isfinite(left) or left <= 0:
        raise TimeoutError("local exchange expired")
    return left


@contextmanager
def receive(channel, size, deadline, spawn_lock, *, descriptor=False):
    """Yield (up to size bytes, borrowed fd or None) for one recvmsg.

    The caller owns framing, peer checks and an absolute monotonic deadline.
    Pass the same lock as every process creator. Do not close the borrowed
    descriptor or keep it beyond this context. Duplicate it for longer use.
    """
    if (type(channel) is not socket.socket or channel.family != socket.AF_UNIX
            or channel.type != socket.SOCK_STREAM or type(size) is not int or size <= 0
            or type(descriptor) is not bool):
        raise Refused("expected a local control read")
    width = array("i").itemsize
    limit = os.sysconf("SC_OPEN_MAX") if sys.platform == "darwin" else 253
    if limit < 1:
        raise Refused("unknown descriptor limit")
    cloexec = getattr(socket, "MSG_CMSG_CLOEXEC", 0)
    if not select.select([channel], [], [], remaining(deadline))[0]:
        raise TimeoutError("local stream stalled")
    with ExitStack() as opened:
        if not spawn_lock.acquire(timeout=remaining(deadline)):
            raise TimeoutError("process creation in progress")
        try:
            channel.settimeout(remaining(deadline))
            data, messages, flags, _ = channel.recvmsg(size, limit * socket.CMSG_SPACE(width), cloexec)
            received = []
            for level, kind, payload in messages:
                if (level, kind) == (socket.SOL_SOCKET, socket.SCM_RIGHTS):
                    for fd in array("i", payload[:len(payload) // width * width]):
                        opened.callback(os.close, fd)
                        received.append(fd)
            if (flags & ~int(cloexec) or len(messages) != int(descriptor)
                    or len(received) != int(descriptor)
                    or descriptor and (not data or len(messages[0][2]) != width or received[0] < 3)):
                raise Refused("unexpected ancillary data")
            if descriptor:
                os.set_inheritable(received[0], False)
        except BaseException:
            opened.close()  # Still inside the exclusion window.
            raise
        finally:
            spawn_lock.release()
        remaining(deadline)
        yield data, received[0] if descriptor else None
