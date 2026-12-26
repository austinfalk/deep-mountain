"""Compare an offline Tailscale Serve snapshot to the sole approved HTTPS route.

The v1.106.7 JSON status path serializes the full ServeConfig, including
Foreground. The caller must check command success, freshness and watcher
ownership independently. A matching snapshot cannot prove traffic stopped.
"""
import json
import re

import controller_launch
import service


class Refused(ValueError):
    """Invalid expectations or a missing, ambiguous or unexpected route."""


def _unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError
    return obj


def _number(_):
    # Port keys are strings. No number is allowed, even 1 which compares equal to True.
    raise ValueError


def _expected(host, state, session, rehearsal):
    if (type(state) is not str or state not in ("off", "original", "foreground")
            or type(rehearsal) is not bool or (state == "original" and rehearsal)):
        raise Refused("invalid route request")
    label = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
    if (type(host) is not str or len(host) > 253 or "." not in host
            or host.rsplit(".", 1)[1].isdigit()
            or any(not re.fullmatch(label, part) for part in host.split("."))):
        raise Refused("expected a canonical DNS name")
    if state == "foreground":
        # In v1.106.7 WatchIPNBus assigns rands.HexString(16) to each watcher.
        if type(session) is not str or not re.fullmatch("[0-9a-f]{16}", session):
            raise Refused("expected the watcher session")
    elif session is not None:
        raise Refused("unexpected watcher session")
    if state == "off":
        return None
    try:
        port = controller_launch._port(rehearsal)
    except ValueError:
        raise Refused("invalid controller target") from None
    proxy = f"http://{service.HOST}:{port}"
    expected = {"TCP": {"443": {"HTTPS": True}},
                "Web": {host + ":443": {"Handlers": {"/": {"Proxy": proxy}}}}}
    if state == "foreground":
        expected = {"Foreground": {session: expected}}
    return expected


def foreground(host, session, *, rehearsal):
    """Build only a foreground map with the pinned watcher and loopback target."""
    expected = _expected(host, "foreground", session, rehearsal)
    return json.dumps(expected, separators=(",", ":")).encode("ascii")


def expect(data, host, state, session=None, *, rehearsal=False):
    """Return None on an exact match or raise Refused. Never discover a host or session.

    Supply the pinned DNS name without a trailing dot. Use 'off' for an empty
    snapshot, 'original' for the persistent production baseline, or 'foreground'
    with the independent IPN bus watcher ID for the selected controller port.
    """
    if type(data) is not bytes or not 1 <= len(data) <= 65536:
        raise Refused("invalid Serve snapshot")
    expected = _expected(host, state, session, rehearsal)
    try:
        actual = json.loads(data.decode("utf-8"), object_pairs_hook=_unique,
                            parse_int=_number, parse_float=_number, parse_constant=_number)
    except (ValueError, RecursionError):
        raise Refused("invalid Serve snapshot") from None
    # A nil daemon config is normalized to {} by the CLI's local client.
    if actual != expected and not (expected is None and actual == {}):
        raise Refused("unexpected Serve configuration")
