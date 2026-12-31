"""After-login roles for the independently reserved listener.

Each process gets its own protected copy of the approved Login. The direct
holder-issuer conversation, listener transfer and two supervisor streams
must all be distinct. A system job never sees a bearer credential.
"""
from contextlib import contextmanager
import struct
import time

from controller_link import Link, Login, deadline
import controller_listener
from controller_protocol import require
import controller_session as session


def _job(login, owner, direct, peer, spawn_lock, startup):
    require(type(login) is Login and type(startup) in (int, float) and 0 < startup <= 3600)
    control = Link(owner, login.owner, spawn_lock)
    remote = Link(direct, peer, spawn_lock, audit_session=login.audit_session if peer == login.issuer else None)
    return control, remote


def hold(login, decisions, *, owner, direct, loan, inspector, gate, settings, app, plan, home,
         directory, opened, spawn_lock, startup=1500):
    """Restricted Background job. The caller keeps the exclusive gate until return."""
    with owner, direct, loan:
        control, issuer = _job(login, owner, direct, login.issuer, spawn_lock, startup)
        require(type(gate()) is int and settings() is None)
        with controller_listener.borrow(loan, inspector, peer=login.owner, generation=login.listener,
                                        rehearsal=login.rehearsal, spawn_lock=spawn_lock) as listener:
            control.send(struct.pack("!I", listener.fileno()), deadline())
            grant = control.receive_grant(login, deadline())

            def review(value, pid):
                require(grant == value)
                control.verify()
                issuer.verify()

            pid = session.hold(direct, decisions, grant, review, inspector=inspector, gate=gate,
                               listener=listener, settings=settings, app=app, plan=plan, home=home,
                               directory=directory, opened=opened, startup=startup, spawn_lock=spawn_lock)
        control.finish(pid, startup)
        return pid


@contextmanager
def issue(login, decisions, *, owner, direct, plan, source, drain, spawn_lock, startup=1500, restart=None):
    """Aqua job. Yield a live PID and check only after independent approval.

    Keep checking during service. On ordinary stop withdraw before draining
    with renewals active. On loss close both links to stop the worker and
    force the supervisor to retain the interrupted-start marker.
    """
    with owner, direct:
        control, holder = _job(login, owner, direct, login.holder, spawn_lock, startup)
        grant = control.receive_grant(login, time.monotonic() + startup)
        holder.verify()

        def review(value, pid, connected):
            require(grant == value)
            holder.verify()
            control.review(value, pid, connected)

        with session.login(direct, decisions, grant, plan, control.reader, source, review,
                           spawn_lock=spawn_lock, startup=startup) as (pid, check):
            control.request(b"A", pid)
            check()
            yield pid, check
            control.request(b"R" if restart and restart() else b"W", pid)
            require(drain(pid, check) is None)
        control.finish(pid, startup)
