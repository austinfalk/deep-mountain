"""Lend a reserved TCP listener once over a dedicated local stream.

Use independently verified job identities (including the Darwin PID version)
and a pinned listener generation on both ends. Keep the owner's original open
through withdrawal and retirement, including on failure. A successful exchange
is neither launch authorization nor evidence that the owner is still running.
"""
from array import array
from contextlib import contextmanager, ExitStack
import os
import select
import socket
import stat
import time

import app_worker
import controller_launch
import controller_peer
from controller_stream import receive, remaining, Refused


_WINDOW = 5


def _verify(channel, peer):
    if (type(peer) is not controller_peer.Peer or type(peer.pidversion) is not int
            or not 0 < peer.pidversion < 2**31 or peer.pid == os.getpid()
            or controller_peer.verify(channel, pid=peer.pid, uid=peer.uid, gid=peer.gid) != peer):
        raise Refused("unexpected socket custodian or holder")


def _check(listener, inspector, port, generation):
    if (type(listener) is not socket.socket or listener.fileno() < 3 or listener.get_inheritable()
            or listener.family != socket.AF_INET
            or listener.getsockopt(socket.SOL_SOCKET, socket.SO_TYPE) != socket.SOCK_STREAM
            or listener.getsockname() != (app_worker.HOST, port) or listener.getblocking()
            or os.get_blocking(listener.fileno()) or listener.getsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT)
            or type(generation) is not int or not 0 < generation < 2**64):
        raise Refused("unexpected listener")
    actual = inspector.generation(listener)  # Includes the kernel TCP listen state.
    if type(actual) is not int or actual != generation:
        raise Refused("listener changed")


def _idle(channel):
    if select.select([channel], [], [], 0)[0]:
        raise Refused("unsolicited data or disconnect")


def _expect(channel, marker, end, lock):
    with receive(channel, 2, end, lock) as (data, _):
        if data != marker:
            raise Refused("invalid handoff sequence")


def send(channel, listener, inspector, *, peer, generation, rehearsal, spawn_lock):
    """Lend the owner's socket and consume only the connected Unix stream.

    Both roles must use a lock shared with all process creators in their job.
    The owner must independently observe the holder's copy before admission.
    """
    if channel is listener:
        raise Refused("expected a separate transfer channel")
    end = time.monotonic() + _WINDOW
    with channel:
        port = controller_launch._port(rehearsal)
        _verify(channel, peer)
        if not peer.uid or not peer.gid:
            raise Refused("expected an unprivileged holder")
        _check(listener, inspector, port, generation)
        _idle(channel)
        rights = [(socket.SOL_SOCKET, socket.SCM_RIGHTS, array("i", [listener.fileno()]))]
        channel.settimeout(remaining(end))
        if channel.sendmsg([b"L"], rights) != 1:
            raise Refused("incomplete listener transfer")
        _expect(channel, b"B", end, spawn_lock)
        _idle(channel)
        _verify(channel, peer)
        _check(listener, inspector, port, generation)
        channel.settimeout(remaining(end))
        channel.sendall(b"C")
        remaining(end)


@contextmanager
def borrow(channel, inspector, *, peer, generation, rehearsal, spawn_lock):
    """Consume a single transfer. Close the stream before yielding the loan."""
    end = time.monotonic() + _WINDOW
    with ExitStack() as loan:
        with channel:
            app_worker.unprivileged()
            port = controller_launch._port(rehearsal)
            _verify(channel, peer)
            with receive(channel, 2, end, spawn_lock, descriptor=True) as (data, fd):
                if data != b"L" or not stat.S_ISSOCK(os.fstat(fd).st_mode) or os.get_blocking(fd):
                    raise Refused("expected one nonblocking socket")
                # Duplicate the borrowed descriptor without changing the shared
                # file description. The socket wrapper must also know its mode.
                copy = os.dup(fd)
                try:
                    listener = socket.socket(fileno=copy)
                except BaseException:
                    os.close(copy)
                    raise
                loan.enter_context(listener)
                listener.setblocking(False)
            _check(listener, inspector, port, generation)
            _idle(channel)
            _verify(channel, peer)
            channel.settimeout(remaining(end))
            channel.sendall(b"B")
            _expect(channel, b"C", end, spawn_lock)
            _expect(channel, b"", end, spawn_lock)
            _check(listener, inspector, port, generation)
            remaining(end)
        yield listener
