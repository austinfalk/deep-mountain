# Start the signed worker after login

The [signed app](app-sandbox.md) loads Qwen4 Spellbreaker first. This
controller is an opt-in integration for a Mac that serves after its usual
FileVault unlock and desktop login. Keep the serving account signed in.
Locking the screen should leave the service available. Signing out ends
the login side of the authorization.

The [login installer](README.md#steps-on-a-new-mac) still starts regular
Qwen4. These modules do not install jobs or change startup, keys, model
selection or network access. A deployment also needs protected entry
points, an independent supervisor and a tested way back to the login
service.

## Check a release without starting it

Run these commands in a trusted checkout. Keep the private build, signing
identity, inspection receipt and digests on the serving Mac.

```sh
python3 scripts/check-controller.py docs/controller.json
```

The [manifest](../docs/controller.json) records the seven controller
modules and the checker. The checker also verifies the exact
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

| Component | Responsibility |
|---|---|
| Independent supervisor | Check the current boot, enrollment, release, accounts, registered jobs, owner of the listener and retirement of the previous worker. Issue one new decision to both sides for each permitted start. |
| Login issuer | Own the existing client key. Verify the peer and the actual waiting worker before delivering a credential. Recheck the worker on every renewal and verify HTTP readiness before exposing the endpoint. |
| Background holder | Run in the service account's user domain. Keep the launchd listener and the exclusive gate through worker replacement. Verify the protected app, container settings, child identity and sandbox. |
| Worker | Run the signed engine inside Apple App Sandbox. Use the inherited listener and stop serving when the control lease expires. |

[Render and compare both jobs](controller_launch.py) against independently
verified inputs. A desktop login does not establish the service account's
background domain. If that domain is unavailable, stop. A connection can
cause launchd to start the holder. Only a fresh supervisor decision can
start a worker.

During rehearsal run the issuer interactively from a verified private
location. Its rendered plist is for comparison only. Leave
[login ownership](README.md#login-ownership) unchanged. Creating the
production control directory alone enrolls a legacy installation. Check
the background jobs separately from the login tools' system-job checks.

The site supervisor must reject competing jobs and stale decisions across
crashes. Bind each decision to the live processes and listener generation.
Check the actual child independently before releasing any credential.
The holder's [child inspector](app_worker.py) checks its own child.
The issuer cannot use it across accounts. Do not trust a PID reported by
the peer or an HTTP response as evidence of ownership.

## Credential and worker lifetime

1. Use [one session](controller_session.py) per role and [one direct local
   stream](controller_peer.py) per attempt. Authenticate both peers with
   kernel credentials. Do not relay or transfer that stream. Reject changed
   identities, a busy session, a reused decision or a stale boot.
2. The holder creates an [empty service-owned file](controller_credential.py)
   in a private directory and unlinks it. The
   [engine checks the file owner](https://github.com/ddalcu/mlx-serve/blob/513700ca3f578a6a2d286e13109abe123c199a60/src/host/keyfile.zig#L42-L51).
   Sending a login-owned file descriptor would preserve the wrong owner.
   Transfer only the empty write-only descriptor to the issuer. Share
   the issuer's `spawn_lock` with all its process creators. Release it
   once the descriptor is non-inheritable so monitoring continues during
   a slow launch. The holder gives the read-only
   descriptor to its [child](controller_worker.py) and closes its own copies.
3. Wait for the engine's challenge. Check the worker, gate and listener.
   The issuer must independently match the waiting child's open reader
   to the writer by device and inode before looking up the credential.
   Write once and close before allowing the engine to read. The original
   key file stays in the login account. A
   missing, replaced or malformed key stops the attempt. Rehearsals use a
   disposable key on a separate listener.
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

## What the protected rehearsal established

On 26 December 2026 an interactive issuer and a temporary Background job
ran while the Mac was locked after desktop login. A separate observer verified
the child and matched the empty reader before each handoff.
Qwen4 Spellbreaker loaded first. All four models answered a short request
on the first worker. After orderly retirement, a new decision started a
second worker on the same reserved listener. It loaded Spellbreaker and
answered again. Missing and incorrect credentials were rejected on both
starts.

The rehearsal used a disposable credential, a separate loopback port and
a private supervisor. It ended with removal of the temporary job and
staged copy, then verification of the original login service and its
dedicated HTTPS mapping. Live credential delivery and startup after
restart still need separate testing. For performance, see the earlier
[signed candidate measurements](../docs/app-candidate.md).

## Before changing production

- Keep the maintenance lock through protected staging, worker exit and
  cleanup. Exclude competing starts independently. Keep the dedicated
  HTTPS mapping absent through an owner change or a restart rehearsal.
  [Background Serve settings persist across restarts](https://tailscale.com/docs/reference/tailscale-cli/serve#effects-of-rebooting-and-restarting).
- Verify what happens on an unexpected restart, logout or holder failure.
  The route must never forward to a port another process could claim.
  A planned restart with the route withdrawn cannot prove this property.
- Verify normal FileVault unlock and login after a real restart, then
  lock the screen and verify authenticated service and recovery again.
  Check the service account's domain and the active job definitions.
  Verify a fresh default request and each explicit model on the intended
  clients. Preserve existing access rules.
- Rehearse returning to the previous jobs and credential. Treat worker
  retirement, protected-file cleanup, login-service health and routing
  as separate results. On uncertain ownership, keep traffic withdrawn
  and investigate. Never remove another operator's lock.
