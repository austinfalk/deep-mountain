# Automatic startup after login

The [local command](README.md) runs while its terminal stays open.
Automatic startup requires an administrator to install three protected
launchd jobs. This repository provides their definitions, the startup
protocol and verification code. It does **not** provision accounts,
enroll a Mac or install the site-specific programs and network route.

Use `./deep-mountain build` to prepare the signed app for inspection.
Choose the models at build time. A single Qwen4 Spellbreaker pack is
sufficient for the protocol. The [recorded restart](#planned-restart)
used all four models.

## Who owns each decision

| Job | Responsibility |
|---|---|
| System supervisor | Reserve the loopback listener across user sessions, verify the login and worker, authorize one start and control HTTPS publication. |
| Background holder | Take the GPU gate as a separate restricted account, borrow the listener and start the sandboxed worker. |
| Aqua issuer | Verify the serving login, supply the credential to the verified worker, test authenticated readiness and renew permission. |

The system can hold the port before FileVault unlock. A TCP connection
alone cannot authorize inference. The [login coordinator](controller_login.py)
requires a completed Aqua session and the restricted account's existing
Background domain. Locking the screen preserves the login. Signing out
ends authorization.

## Check a release without starting it

```sh
python3 scripts/check-controller.py docs/controller.json
```

This checks the [controller sources](../docs/controller.json) and
[app inputs](../docs/app-candidate.json). The local build also writes
`app.sha256` and `controller.sha256` with its private receipt. The first
binds the exact selected models, build inventory and inspected app to
the public inputs. The second binds that result to the controller.
Neither file proves who installed the app or what is running.

## Installation contract

1. Establish the login and restricted accounts, independent GPU gate,
   private directories and enrollment under administrative control.
   Inspect the signed app against its receipt. Protect the copy and
   [verify the installed tree](app_protected.py) as the restricted user.
   Pin code, permissions, signing identity and any reviewed post-launch
   root metadata. Never run a writable checkout as root.
2. Render and verify the [three job definitions](controller_launch.py)
   with `supervised` and `verify_supervised`. Only the supervisor belongs
   in LaunchDaemons. Keep the other definitions in their protected
   release directories. Pin the site programs that call
   [the three startup functions](controller_startup.py).
3. Supply the native [observer](controller_observe.c) and
   [identity checks](app_identity.c) in a protected library. Verify
   the boot, login audit session, jobs, process identities and peers.
   Use private channels for the [listener](controller_listener.py),
   [supervisor links](controller_link.py) and [issuer stream](controller_session.py).
4. The holder passes the worker an unlinked, read-only file.
   The issuer writes the key once after the supervisor matches the
   waiting worker's reader to the writer. The original key stays with
   the login account. The [credential checks](controller_credential.py)
   refuse a missing, replaced or malformed input.
5. Require [authenticated readiness](controller_health.py) for the
   exact model set in the approved plan, including the loaded default.
   Verify the accepted connection and authorization before publication.
   The [supervisor](controller_supervisor.py) independently checks the
   worker. A warming response cannot open the route.

## Routing and recovery

For private HTTPS, the operator supplies a verified transport to the
local Tailscale API. Use a [foreground session](controller_foreground.py)
on a dedicated node. Verify the complete configuration before and
after each change. Withdraw only that session, then confirm route
removal and drain outstanding requests.

An [active marker](controller_guard.py) records a start before the
supervisor lends the socket. An interrupted attempt can block startup
across a reboot. Keep the listener reserved. Before reconciling the
marker under exclusive administrative control, verify that the route
is absent, the worker has exited and the gate is free. Avoid blind retries.

## Verification scope

The observations below used the [recorded controller inputs](../docs/controller-2026-12-26.json)
and [signed app inputs](../docs/app-candidate-2026-12-26.json). They
cover one protected deployment. They do not establish that a new
installation, a different selection or an uncontrolled restart works.

## Live handoff

On 26 December 2026 the installed system supervisor started both user
jobs in an existing desktop session. The signed worker loaded Qwen4
Spellbreaker first. The original login jobs were inactive.

With the screen locked, a client on the serving Mac used the dedicated
HTTPS route. An anonymous catalog request returned 401. With the existing
credential the client saw all four models and received the expected
answer from Spellbreaker. The worker and route remained active after
the operator exited.

## Planned restart

Pause clients and automatic retries. Ask the verified issuer to stop.
Confirm that the route is gone, requests have drained, the worker and
user jobs have exited cleanly, and the supervisor has recorded retirement.
Keep the supervisor registered. An uncleared active marker blocks service
on the next boot.

On 26 December 2026 the operator followed this procedure, restarted the Mac,
unlocked FileVault and signed in. The supervisor verified the desktop
session and existing Background domain, then started both user jobs
automatically. The loopback listener was present while the model loaded.
HTTPS opened after readiness.

With the screen locked, a client on the same Mac repeated the HTTPS check.
The anonymous request returned 401. The authenticated catalog listed all
four models with Qwen4 Spellbreaker first and loaded. Spellbreaker answered
the request correctly. This check covered one clean restart. Recovery
after a sudden power loss can still require administrative review.
