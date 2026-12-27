"""Fixed programs for the system, Background and Aqua jobs.

The site installs these entry points in protected slots. It supplies
verified account and release inputs, live job and domain observations,
authenticated direct streams, a private gate and the local Serve watcher.
The checkout alone cannot authorize a start. See controller.md.
"""
from dataclasses import dataclass, field
import os
import threading
import time

import app_reservation
import controller_launch
from controller_link import Login
from controller_protocol import require
import controller_roles
import controller_session
import controller_supervisor


@dataclass(frozen=True)
class Installation:
    """Fixed at enrollment. Use a separately pinned copy for each role."""
    account: object
    login_uid: int
    login_gid: int
    tag: str
    enrollment: str
    release: str
    rehearsal: bool
    definitions: tuple = field(repr=False)

    def verify(self, login, jobs, *, boot, audit_session):
        # The serving login can remain active with the screen locked.
        # Require the specific authenticated Aqua session, not console focus.
        require(type(login) is Login and type(boot) is str and type(audit_session) is int)
        require(type(self.login_gid) is int and type(self.enrollment) is str and type(self.release) is str)
        require((login.boot, login.audit_session, login.enrollment, login.release)
                == (boot, audit_session, self.enrollment, self.release))
        require(login.rehearsal is self.rehearsal)
        require(login.issuer[1:3] == (self.login_uid, self.login_gid))
        require(login.holder[1:3] == (self.account.pw_uid, self.account.pw_gid))
        # Render only from an independent account. The holder cannot
        # independently certify its own identity. Its protected copy
        # contains the exact job definitions pinned by the administrator.
        require(type(self.definitions) is tuple and len(self.definitions) == 6)
        if os.getuid() != self.account.pw_uid:
            controller_launch.verify_supervised(self.definitions, self.account, self.login_uid,
                                                self.tag, rehearsal=self.rehearsal)
        controller_launch._match(jobs, self.definitions)


def _authorized(site, role):
    """Refuse demand starts, stale boots, other logins and ambiguous job evidence."""
    plan = site.installation
    require(type(plan) is Installation and os.getppid() == 1)
    # The jobs are one-shot. They can reach this point in either order.
    # The host waits on their local connections, never on a TCP request.
    end = time.monotonic() + 60
    login = site.rendezvous(role, end)
    require(type(login) is Login and time.monotonic() < end)
    job = {"supervisor": login.owner, "holder": login.holder, "issuer": login.issuer}[role]
    require((os.getpid(), os.getuid(), os.getgid()) == job[:3])
    require(os.geteuid() == job.uid and os.getegid() == job.gid)
    # These facts must be read independently of the proposed Login.
    plan.verify(login, site.jobs(), boot=site.boot(), audit_session=site.aqua_session())
    result = site.current()
    require(type(result) is Login and result == login and time.monotonic() < end)
    return login


def supervisor(site):
    """One system job owns the listener before login and through retirement.

    wait_login blocks on a fresh verified login or an attended request.
    The job remains registered on failure. The host must preserve the
    reservation even if this process is lost.
    """
    plan = site.installation
    require(type(plan) is Installation)
    with controller_launch.activate_system(site.inspector, rehearsal=plan.rehearsal) as listener:
        require(site.wait_login(listener) is None)
        login = _authorized(site, "supervisor")
        with site.endpoint(login) as endpoint, site.owner_channels(login) as (loan, holder, issuer):
            return controller_supervisor.serve(
                site, login, site.state, endpoint, listener=listener, inspector=site.inspector,
                loan=loan, holder=holder, issuer=issuer, spawn_lock=site.spawn_lock)


def holder(site):
    """Only a restricted Background job can acquire the independent GPU gate."""
    with app_reservation.open_gate(app_reservation.GATE) as gate:
        login = _authorized(site, "holder")
        with site.container(login) as (home, settings), site.holder_channels(login) as (owner, direct, loan):
            require(site.current() == login)
            return controller_roles.hold(
                login, controller_session.Decisions(), owner=owner, direct=direct, loan=loan,
                inspector=site.inspector, gate=gate, settings=settings, app=site.app, plan=site.plan,
                home=home, directory=site.private, opened=site.opened, spawn_lock=site.spawn_lock)


def issuer(site):
    """Verify readiness before reporting it. Stay signed in during service."""
    login = _authorized(site, "issuer")
    source = (controller_session.Rehearsal() if login.rehearsal
              else controller_session.LoginKey(site.expected_key_metadata))
    stop = site.stop
    require(isinstance(stop, threading.Event))
    with site.issuer_channels(login) as (owner, direct):
        require(not stop.is_set() and site.current() == login)
        with controller_roles.issue(login, controller_session.Decisions(), owner=owner, direct=direct,
                                    plan=site.plan, source=source, drain=site.drain,
                                    spawn_lock=site.spawn_lock) as (pid, check):
            check()
            require(not stop.is_set() and site.ready(pid) is None)
            while not stop.wait(1):
                check()
        return pid
