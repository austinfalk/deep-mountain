# Start the signed worker after login

The signed worker loads **Qwen4 Spellbreaker** under Apple App Sandbox.
The system supervisor reserves the local port. After a verified desktop
login, it starts two user jobs. The holder runs the worker under a separate
account. The issuer supplies the API key and renews authorization while
the serving user stays signed in. Locking the screen preserves the session.
Signing out ends authorization.

This checkout supplies the [job definitions](controller_launch.py),
[startup logic](controller_startup.py) and verification tools. **You must
supply the protected installation and the programs that run these jobs.**
The [login installer](README.md#steps-on-a-new-mac) starts regular Qwen4
under a different launcher. Never run a writable checkout as root.

The [readiness check](controller_health.py) requires all four model IDs
in the [catalog](serve.json) and Qwen4 Spellbreaker loaded first. A
[private trial](app-sandbox.md#build-from-the-unified-checkout) can use a
smaller selection. A successful one-model trial cannot qualify that build
for automatic startup.

## What to expect on restart

| What you observe | What it means |
|---|---|
| The local port is reserved | The supervisor can hold it before a user signs in. A connection alone cannot start inference. |
| FileVault is unlocked and the desktop session exists | The supervisor must also verify the service account's Background domain, the installation and the previous shutdown. |
| The worker answers locally | The issuer still has to verify credentials and the loaded default. The supervisor checks readiness independently before publishing HTTPS. |
| The screen locks after startup | The signed-in session can continue serving. [The restart check](#planned-restart) covered one clean restart and login. |
| A start was interrupted | Keep clients paused. An [active marker](#routing-and-recovery) can block startup across reboots until an administrator verifies retirement. |

For a private build, start with the [App Sandbox trial](app-sandbox.md).
For a running installation, follow [planned restart](#planned-restart)
before rebooting or [routing and recovery](#routing-and-recovery) to
return to the login service.

## Check a release without starting it

Run these commands in a trusted checkout. Keep the private build, signing
identity, inspection receipt and digests on the serving Mac.

```sh
python3 scripts/check-controller.py docs/controller.json
```

On success the command exits silently with status 0.
The [manifest](../docs/controller.json) records the controller modules,
native observer and checker. The checker also verifies the exact
[app candidate](../docs/app-candidate.json) and its inputs. After verifying
the local bundle and reproducing its private app binding as described in
[Sign and verify](app-sandbox.md#sign-and-verify), use that digest file
to bind the controller to the inspected app.

```sh
(
  umask 077
  set -C
  : "${recheck:?Use the fresh inspection directory}"
  cmp -s "${TRUSTED_BINDING:?Set the reviewed digest path}" "$recheck/binding.sha256" || exit 1
  python3 scripts/check-controller.py docs/controller.json \
    --bind "$recheck/binding.sha256" > "$recheck/controller.sha256"
) || exit 1
```

Use a new output path. Check the exit status before accepting it. The
digest identifies the combination. It cannot establish who installed
the files, what is running or whether a signature is still valid. Pin
the site-specific programs and job definitions independently. Regenerate
the public manifest with `--print` only when intentionally reviewing a
new source set.

## Who owns each decision

| Job | Responsibility |
|---|---|
| System supervisor | Keep the only launchd listening socket outside both user sessions. Check the login, jobs and worker. Authorize one start and control the HTTPS route. |
| Background holder | Run as the service account. Hold the exclusive GPU gate, borrow the listener and start the signed worker. |
| Aqua issuer | Run in the serving login. Deliver the credential to the verified worker, test authenticated readiness and renew the lease. |

Use [`supervised` and `verify_supervised`](controller_launch.py) for all
three jobs. The earlier two-job layout used an interactive issuer during
rehearsal. Never load the two layouts together. A connection may wake
the socket owner. Only a verified login can authorize service.

The protected programs `supervisor.py`, `holder.py` and `issuer.py` call
[the corresponding startup functions](controller_startup.py). Install only
the system definition in LaunchDaemons. Keep the other two definitions in
their protected release directories, outside automatic login discovery.

The [login coordinator](controller_login.py) asks the site to consume a
single boot decision before waiting. It matches a completed Aqua login to
the same audit session in the IORegistry, including under the lock screen.
It waits for the restricted account's existing Background domain. Never
create that domain as part of the check. The site must recheck its release
pin, enrollment, ownership and route before either bootstrap.

Match the issuer's registered Aqua job to that session. Both the supervisor
and holder verify the issuer's audit session from the kernel peer token on
their respective Unix sockets before admission. A launchd PID domain
describes visible XPC services and cannot establish a peer's login.

Start the issuer first, then the holder. Match their registered paths,
processes and actual executable images. At launch the interpreter can
replace its launcher in place. Require an unchanged process birth stamp
across that transition. Later observations require the final image. The
jobs have 60 seconds to establish their local connections once rendezvous
begins. An interrupted start needs an independent recovery decision.

The site also supplies private channels, gate and container checks and
the local Serve transport. Compile
[the native observer](controller_observe.c) with [app_identity.c](app_identity.c)
into one private library. Verify its protected location and digest before
loading it. Pin the physical executable paths reported by the kernel.
The [supervisor's observer](controller_observe.py) checks the holder,
child, sandbox, listener and accepted probe connection independently.
A peer's PID or an HTTP reply alone cannot prove ownership.

## Credential and worker lifetime

1. Keep the [direct issuer and holder stream](controller_session.py)
   separate from both [supervisor links](controller_link.py) and the
   [listener transfer](controller_listener.py). Check kernel peer identities
   on every connection. Use one process-wide lock for receiving file
   descriptors and spawning children.
2. The holder creates an [empty service-owned file](controller_credential.py)
   in a private directory and unlinks it. The
   [engine checks the file owner](https://github.com/ddalcu/mlx-serve/blob/513700ca3f578a6a2d286e13109abe123c199a60/src/host/keyfile.zig#L42-L51).
   Sending a login-owned file descriptor would preserve the wrong owner.
   Transfer only the empty write-only descriptor to the issuer. The holder
   passes the read-only descriptor to its [child](controller_worker.py)
   and closes its own copies.
3. Wait for the engine's challenge. Check the worker, gate and listener.
   The issuer requires the supervisor to match the waiting child's empty
   reader to the writer by device and inode before looking up the credential.
   Write once and close before allowing the engine to read. The original
   key file stays in the login account. A missing, replaced or malformed
   key stops the attempt. Rehearsals use a disposable key on a separate
   listener.
4. Keep [authorization](controller_protocol.py) responsive during model
   loading and HTTP checks. The engine enforces its own
   [reply and expiry limits](app_lease.py). Verify the job and the exact
   accepted connection before sending credentials. Require consecutive
   healthy responses, rejection of missing and wrong credentials, both
   supported headers, the expected catalog and the loaded default.
5. Withdraw traffic and drain requests before ordinary retirement. Wait
   for the actual worker exit. An interrupted exchange, failed readiness
   check or unconfirmed renewal ends the session. Preserve the reservation
   until retirement is independently confirmed. A retry needs a new
   decision even when the listener survives.

An unlinked file limits path access. It does not protect a secret from a
compromised login, holder or worker that can already read it. The
supervisor and both controllers are trusted. Sandbox restrictions on the
worker do not govern tools that a client can invoke.

## Routing and recovery

The [supervisor](controller_supervisor.py) records the boot in a private
[active marker](controller_guard.py) before lending the socket. An
interrupted attempt blocks another start, even across a reboot. Preserve
the reservation if the owner disappears. Reconcile the exact marker under
exclusive administrative control only after independently verifying the
route is absent, the worker is gone and the gate is free. Never retry a
partially completed change on the strength of a command's exit status.

[Background Serve settings persist across restarts](https://tailscale.com/docs/reference/tailscale-cli/serve#effects-of-rebooting-and-restarting).
The controller uses one [foreground session](controller_foreground.py)
on a dedicated node. The site must verify and drain its own watcher against
the reviewed [local API](https://github.com/tailscale/tailscale/blob/v1.106.7/ipn/localapi/serve.go).
Start from an empty configuration. Local readiness alone leaves HTTPS off.
After authenticated readiness and release of the maintenance window,
the supervisor independently [probes the worker](controller_health.py)
without a credential. It verifies the accepted connection before sending
the request. A warming response cannot open HTTPS. During service the
supervisor allows a bounded warming interval for a model switch.
Recheck authorization at the conditional write and verify the entire
route. Close only that watcher on withdrawal. Verify removal and drain
existing requests separately. Retire cleanly before a planned restart.

For an [attended handoff](controller_transition.py), pause clients and
exclude competing starters. Record the original jobs, key metadata, inputs
and route. Withdraw the dedicated mapping and drain before stopping the
login monitor and server. Hold [login ownership](README.md#login-ownership)
while the signed jobs run. Release only the operator's benchmark window
before probing the monitor. Keep administrative exclusion through endpoint
verification.

To roll back, confirm withdrawal and retirement, remove the signed jobs
and restore a fresh login generation. Keep the enrollment directory.
Release the benchmark window before the pinned installer takes its own.
Verify the original local service and monitor before restoring the original
mapping. If ownership or route state is unclear, keep clients paused and
resolve it under exclusion.

## What the protected rehearsals established

On 26 December 2026 an interactive issuer and a temporary Background job
ran while the Mac was locked after desktop login. A separate observer verified
the child and matched the empty reader before each handoff.
Qwen4 Spellbreaker loaded first. All four models answered a short request
on the first worker. After orderly retirement, a new decision started a
second worker on the same reserved listener. It loaded Spellbreaker and
answered again. Missing and incorrect credentials were rejected on both
starts.

Later that day the three launchd jobs ran together under a temporary
operator. While the Mac was locked, a request over the dedicated HTTPS
route explicitly selected Spellbreaker and received the expected answer.
After the request drained, loss of the issuer withdrew the foreground route.
The system retained the socket and the interruption marker remained in
place until retirement was verified. The operator restored and checked
the original service, monitor and route.

Both runs used disposable credentials and a separate loopback port.
The operator supplied startup and monitoring in the three-job run.
For performance, see the earlier
[signed candidate measurements](../docs/app-candidate.md).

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

## Deployment checklist

1. Verify the protected installation on the Mac. Confirm that the system
   supervisor starts both user jobs and monitors the worker independently.
   Check orderly retirement and preserve the return path to the login service.
2. Verify an approved handoff with the original credential, active monitor
   and authenticated clients. Keep access rules unchanged. A route check
   alone cannot prove the previous connections drained.
3. Before claiming restart recovery, observe a real restart, FileVault
   unlock, login and screen lock. Observe the Background domain before
   invoking the service account. Confirm the jobs, listener, loaded default
   and authenticated route again.
