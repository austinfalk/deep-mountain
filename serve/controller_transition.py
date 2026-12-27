"""Order an attended handoff under continuous administrative exclusion.

There is deliberately no default site, command runner or automatic retry.
All actions take the expected precondition and return None on verified
success. Probes return fresh evidence. The site must enforce a deadline,
recheck its authority at each effect and raise on any ambiguity. Never
substitute a command exit status for proof.

The attended operator pauses clients and excludes every other starter.
Preflight verifies the protected inputs and accounts, original key by
metadata, site and certificate identity, and recoverability. Stop on
uncertainty. A failed operation can have taken effect. Keep observing
the route and retain its reservation even if this process exits.
"""
from dataclasses import dataclass, replace
import re
import secrets

from controller_link import stamp_ns
import controller_volume


class Refused(RuntimeError):
    """Stop. Reconcile live state under exclusion before any other action."""


class WithdrawalUnconfirmed(Refused):
    """The operator must keep the port reserved and investigate the route."""


def _require(value):
    if not value:
        raise Refused("unconfirmed service handoff")


EMPTY = frozenset()
SERVER = frozenset(("server", "login-listener"))
LOGIN = SERVER | {"monitor"}
RESERVED = frozenset(("supervisor", "reservation", "holder", "gate", "issuer"))
SIGNED = RESERVED | {"worker"}


def _numbers(value, size):
    return type(value) is tuple and len(value) == size and all(type(n) is int and n > 0 for n in value)


@dataclass(frozen=True)
class State:
    """Independent observations, including registered jobs without a PID.

    Pin both (device, inode) pairs with open descriptors. An empty
    window tuple means confirmed absence. Key metadata follows LoginKey.
    The input digest covers the reviewed releases, planned enrollment,
    endpoint identity and client settings.
    Only report a role after checking its exact job, process and generation.
    Count unexpected jobs, sockets, GPU work or an unknown domain as errors.
    'hold' requires the intended enrollment, never an unreadable mode file.
    Check the full route separately with controller_route.expect.
    """
    admin: tuple
    window: tuple
    key: tuple
    inputs: str
    mode: str
    roles: frozenset
    route: str

    def __post_init__(self):
        _require(_numbers(self.admin, 2) and type(self.window) is tuple
                 and (not self.window or _numbers(self.window, 2) and self.window != self.admin))
        _require(type(self.key) is tuple and len(self.key) == 5 and controller_volume.valid_uuid(self.key[0])
                 and _numbers(self.key[1:], 4) and 32 <= self.key[3] < 4096 and self.key[4] == 0o600)
        _require(type(self.inputs) is str and re.fullmatch("[0-9a-f]{64}", self.inputs))
        _require(type(self.mode) is str and (self.mode in ("legacy", "hold")
                                          or re.fullmatch("[0-9a-f]{32}", self.mode)))
        _require(type(self.roles) is frozenset and all(type(role) is str for role in self.roles))
        _require(type(self.route) is str and (self.route in ("off", "original")
                                            or re.fullmatch("[0-9a-f]{16}", self.route)))


@dataclass(frozen=True)
class Baseline:
    """Independent original launch record with this window's verified locks.

    Supply the exact foreground watcher ID independently of route status.
    Reacquire and verify both locks before a separate rollback.
    """
    original: State
    session: str

    def __post_init__(self):
        login = self.original
        _require(type(login) is State and login.window and login.mode != "hold"
                 and login.route == "original" and login.roles == LOGIN)
        _require(type(self.session) is str and re.fullmatch("[0-9a-f]{16}", self.session))


class _Transfer:
    def __init__(self, site, expected):
        self.site = site
        self.expected = expected

    def check(self):
        seen = self.site.observe()
        _require(type(seen) is State and seen == self.expected)

    def step(self, action, *args, **changes):
        target = replace(self.expected, **changes)
        self.check()
        _require(action(self.expected, *args) is None)
        self.expected = target
        self.check()

    def proof(self, probe):
        """A bounded probe must witness the expected service during this call.

        Return (stamp_ns(), worker PID, dm_started stamp, TCP generation).
        Use CLOCK_MONOTONIC in all jobs, including the independent monitor.
        A job exit code or a saved health receipt cannot qualify a monitor.
        """
        self.check()
        start = stamp_ns()
        result = probe(self.expected)
        end = stamp_ns()
        self.check()
        _require(_numbers(result, 4))
        observed, pid, stamp, listener = result
        _require(start <= observed <= end and 1 < pid < 2**31 and stamp < 2**64 and listener < 2**64)
        return pid, stamp, listener

    def finish(self, route):
        # Probe the exact local owner and authenticated catalog, then require
        # a new, successful monitor poll while no benchmark window exists.
        # Publication must recheck this owner before acting. Keep clients
        # paused through verification of the authenticated endpoint.
        site = self.site
        owner = self.proof(site.verify_local)
        _require(self.proof(site.verify_monitor) == owner)
        target = replace(self.expected, route=route)
        try:
            _require(site.publish(self.expected, route, owner) is None)
            self.expected = target
            self.check()
            _require(self.proof(site.verify_endpoint) == owner)
        except BaseException:
            # Publishing can succeed even when its caller sees an error.
            # The site must compare the route and administrator independently,
            # accept verified absence, and never remove a foreign mapping.
            try:
                _require(site.withdraw_exact(target) is None)
                self.expected = replace(target, route="off")
                self.check()
            except BaseException:
                raise WithdrawalUnconfirmed("confirm withdrawal before releasing the listener") from None
            raise
        return self.expected


def adopt(site, baseline):
    """Switch from verified login jobs to an independently reserved listener."""
    _require(type(baseline) is Baseline)
    tx = _Transfer(site, baseline.original)
    tx.step(site.preflight)
    tx.step(site.withdraw_exact, route="off")
    tx.step(site.drain)
    tx.step(site.stop_monitor, roles=SERVER)
    tx.step(site.stop_server, roles=EMPTY)
    tx.step(site.enroll_hold, mode="hold")
    tx.step(site.reserve, roles=RESERVED)
    tx.step(site.admit, roles=SIGNED)
    tx.step(site.release_window, window=())
    return tx.finish(baseline.session)


def rollback(site, baseline):
    """Return an enrolled installation to a new login generation.

    Accept only a known reservation, a running signed worker, or confirmed
    retirement under hold. Mixed ownership, a partially installed login and
    an interruption before enrollment require separate reconciliation.
    """
    _require(type(baseline) is Baseline)
    held = replace(baseline.original, mode="hold", roles=EMPTY, route="off")
    state = site.observe()
    _require(type(state) is State and state in (
        held, replace(held, roles=RESERVED), replace(held, roles=SIGNED),
        replace(held, roles=SIGNED, route=baseline.session)))
    tx = _Transfer(site, state)
    if state.route != "off":
        tx.step(site.withdraw_exact, route="off")
    if state.roles == SIGNED:
        tx.step(site.drain)
        tx.step(site.retire, roles=RESERVED)
    if state.roles:
        tx.step(site.unregister, roles=EMPTY)
    tx.step(site.preflight)
    generation = secrets.token_hex(16)
    _require(re.fullmatch("[0-9a-f]{32}", generation) and generation != baseline.original.mode)
    tx.step(site.restore_mode, generation, mode=generation)
    # Verify the fresh generation from the serving login. Keep all other
    # starters excluded through the pinned login installer's own window
    # acquisition. Its serving user must retain the verified original key.
    tx.step(site.preflight)
    tx.step(site.release_window, window=())
    tx.step(site.install_login, roles=LOGIN)
    return tx.finish("original")
