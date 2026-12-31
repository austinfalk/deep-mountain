# Automatic startup after login

Use `./deep-mountain install` on a **fresh Mac** if you want the server
to start after you sign in. To try a model without changing accounts or
login jobs, use [`./deep-mountain start`](README.md) instead.

The protected jobs have passed a planned restart on one prepared Mac.
The new installer still needs a complete run on a clean Mac. It handles
first installation only. It won't replace an existing service.

## Install

1. Complete the [Mac prerequisites](README.md#prerequisites). Install
   Apple's Command Line Tools in addition to Xcode. Use a trusted
   checkout on a local APFS volume. The serving login's home and the
   system data directory must support APFS clones between them.
2. Sign in to the desktop as the user who will serve models. Stop any
   foreground server and close its clients. Reserve loopback port 8000
   for Deep Mountain. Check that no proxy already forwards to that port.
3. From the repository root, run this command as your normal user.
   The installer asks for administrator approval in the terminal.

```sh
./deep-mountain install
```

The default is Qwen4 Spellbreaker alone. On the first build, you can
[add models](README.md#choose-models) with `--model ID` or `--all`.
The installer can reuse a verified app built by `build` or `start` from
the same revision. Choose [private HTTPS](#private-https) at installation
time if you need it.

Wait for `Ready`. The terminal can then close. Check the service and
ask the default model a question from the serving login.

```sh
./deep-mountain status
./deep-mountain ask "What is 3 + 3? Reply with one digit."
```

Expect `ready` and `6`. The [client wrapper](clients.md) also works
after login. Locking the screen preserves the login. Signing out ends
authorization.

## Manage the service

Run these commands in a local or remote terminal as the serving login.
Keep the desktop session signed in. Pause clients and automatic retries
before stopping or restarting. Wait for `ready` before sending requests.

| Command | Effect |
|---|---|
| `./deep-mountain status` | Check the current attempt and its worker. |
| `./deep-mountain restart` | Withdraw HTTPS, drain the ready worker and start a fresh one on the same port. |
| `./deep-mountain stop` | Drain requests and keep the service off until an explicit start or a new boot. The older `drain` command also works. |
| `./deep-mountain start` | Resume a stopped installation with administrator approval in the terminal. A ready server stays running. |
| `./deep-mountain upgrade` | Prepare, select and start an approved replacement from a stopped installation. |

The system job keeps its listener registered throughout. A queued
connection cannot cancel a stop. Each [attempt](controller_attempt.py)
has separate records, a fresh login check and a new authorization.
The existing login key and model selection stay in place. If no service
is installed, `start` still opens a [foreground session](README.md).

## Private HTTPS

By default the installer uses loopback only and leaves Tailscale alone.
To publish a dedicated HTTPS route, use this command **in place of** the
install command above.

```sh
./deep-mountain install --tailscale
```

Use a dedicated, signed-in node with a root-owned `tailscaled` daemon,
HTTPS enabled and an empty Serve configuration. The [local transport](controller_transport.py)
checks the v1.106.7 protocol. It requires the daemon's Unix socket at
`/private/var/run/tailscaled.socket`. The installer does not install
Tailscale, change access rules or sign in for you.

Allow only trusted clients in your tailnet policy. The supervisor pins the
local node and publishes its HTTPS root on port 443 after authenticated
readiness. Use `https://<machine>.<tailnet>.ts.net/v1` with the serving
login's API key. Transfer the key through a trusted secret manager. All
clients with that key share access to every installed model.

Each publication belongs to one [foreground session](controller_foreground.py).
Do not change Serve while the service is active. The supervisor closes
only its own session. `ready` confirms local readiness. Check
`tailscale serve status` separately for HTTPS.

If the enrolled node goes offline or loses its network map, the
supervisor withdraws HTTPS. The same local worker can also survive
a clean watcher disconnect or a confirmed daemon exit. The supervisor
checks for an empty route or proves the old process and listener are
gone. It requires two TCP snapshots without an active proxy. An active
remote stream or uncertain ownership can therefore stop the worker.
Removing the route cannot recall a request already accepted.

To restore HTTPS, the supervisor verifies the daemon, profile, node,
network map and empty configuration, then checks worker health and
authorization again and publishes through a fresh session. A changed
identity, malformed notification, unconfirmed write or failed withdrawal
ends the attempt. No outage permits a second worker.

## Manual restarts and software updates

After a restart, sign in to the same desktop account. A controller installed
with this revision checks for an interrupted worker before issuing a new
authorization. Recovery requires the same protected release, matching
startup records, an exclusive worker lock and no remaining worker.
New records identify the exact attempt even if readiness was interrupted.
Older markers require a ready worker from a previous boot. If you use private HTTPS,
it waits for the enrolled node and verifies the route is empty first.
An ordinary restart can still interrupt a request.

The signed worker uses a temporary `model-settings.json` for per-model
buffer limits. A clean shutdown removes it. If shutdown interrupted cleanup,
the restricted account can remove the file on the next verified start.
It must be a private, single-link file in the dedicated sandbox and match
the installed settings byte for byte. A mismatch stops startup and leaves
the file in place. Foreground sessions keep their existing settings checks.

The [worker lock](app_reservation.py) prevents a second worker. Multiple
clients can use the same worker. Benchmark runs use a separate window lock.

Installing this behavior requires an [upgrade](#upgrade). Updating a
checkout alone leaves the installed jobs unchanged.

## Planned restart

1. Pause client requests and automatic retries.
2. Run `./deep-mountain drain` from the serving login. Wait for
   `Automatic server retired.` The supervisor withdraws its HTTPS route
   if present, allows requests to finish and confirms the worker exited.
3. Check `./deep-mountain status` for `retired` before restarting the Mac.
   The system job keeps the port reserved. If you cancel the Mac restart,
   run `./deep-mountain start` to resume service.
4. Restart normally, unlock FileVault and sign in to the same desktop
   account. Check `status` and repeat the question above before resuming
   clients.

## Upgrade

Use a reviewed checkout on the enrolled Mac. Keep the serving desktop
signed in. Pause client requests and retries. The upgrade preserves the
signing identity, model files, settings, login key, service account,
listener and private HTTPS enrollment.

1. Run `./deep-mountain status`. If ready, run `./deep-mountain stop`
   and wait for `retired`. If status reports that the previous controller
   failed before readiness and recommends an upgrade, go to step 2.
2. Run `./deep-mountain upgrade`. Approve the administrator prompt in
   the terminal. For separate preparation and activation, use
   `./deep-mountain upgrade --prepare` followed by
   `./deep-mountain upgrade --activate`.
3. Wait for `Ready`. Check the catalog, anonymous denial and an
   authenticated answer on loopback and any enrolled HTTPS route before
   resuming clients. No Mac restart is required for activation.

Preparation reuses a verified copy of the signed app when its engine,
inspection and model plan still match. Otherwise it builds and signs
the replacement. Activation checks the protected releases, worker lock,
login, empty route and quiet listener. An older failed startup qualifies
only if all three jobs exited once with code 43, the reservation and
identities match, and there is no active marker or readiness record.
A new controller can also upgrade after a verified failed attempt.

The [upgrade command](controller_upgrade.py) retains the previous protected
release. It swaps the controller and holder directories before selecting
the new digest. A mixed installation cannot start. If selection completed
but startup was interrupted, check status and use `./deep-mountain start`
when prompted. To undo selection on a verified inactive installation,
run `./deep-mountain upgrade --rollback`. Rollback leaves the service
offline. A previous controller that allowed one start per boot still
requires a Mac restart.

## If startup stops

- **Waiting**. Confirm the serving desktop login, the restricted account's
  Background domain and the enrolled HTTPS node are available.
- **Verifying**. The holder checks the signed app, model files and sandbox.
  These checks can take several minutes.
- **Retrying**. The supervisor confirmed a worker exit or transient startup
  failure and checked the old jobs, listener, gate and route. It retries
  after 5, 20 and 60 seconds. Five minutes of stable service resets this
  budget. No retry reuses a previous worker authorization.
- **Failed**. Status names the stage. Check the login, app and installed
  jobs before running `./deep-mountain start` to request another attempt.
- **Blocked**. The controller could not prove safe recovery. Check the
  reported stage and inspect the protected state. An uncertain HTTPS
  change or interrupted drain prevents automatic replacement on this boot.
- **Incomplete installation**. Inspect the account, group and protected
  directories before retrying. Setup refuses to overwrite an installation.
- **Stopped before recording this boot**. An older installation may have
  an interrupted ready worker. Follow the recovery procedure below.

Never remove a marker, unload the system listener or replace the key
to force startup. A listening port alone cannot establish readiness.

## Recover an older installation

Pause client retries. Use a reviewed checkout with the recovery command.
Sign in as the serving user and run these commands in a terminal.

```sh
./deep-mountain status
./deep-mountain recover
./deep-mountain status
```

Run recovery only when status reports that startup stopped before recording
this boot. Approve the administrator prompt. The command verifies the prior
ready worker, the protected installation, the stopped jobs, the reserved
listener, and the absence of a worker or published route. It holds the
worker lock while checking for leftover sandbox settings and retiring the
prior marker. It leaves the listener in place
and grants no start on this boot.

If status reports `pending restart`, restart the Mac and sign in. Verify
`ready` and the authenticated answer as in [Install](#install). Follow
[Upgrade](#upgrade) to install automatic recovery for future restarts.
If any check fails, stop and preserve the installation for inspection.

## Installation contract

The [installer](controller_install.py) checks the source manifests and
signed app before requesting administrator approval. The administrator
process receives a digest-checked copy of the required sources, public
signing identifiers, the receipt and key metadata. It compiles the
native observer in a private directory. The [protected copy](controller_stage.py)
uses the receipt to clone and verify the selected files and recreate
approved links. Installed jobs load from protected directories, independent
of the checkout.

| Item | Purpose |
|---|---|
| `_deepmountain` | Hidden non-login service account and dedicated group |
| `/private/var/db/deep-mountain-service` | Service account home and sandbox container |
| `/private/var/db/deep-mountain` | Protected app, holder and exclusive GPU gate |
| `/private/var/db/deep-mountain-control` | Supervisor, issuer, release records and boot state |
| `/Library/LaunchDaemons/com.llmserver.mlx-serve-controller.plist` | System supervisor registration |
| `~/.deep-mountain-app/access/api-key` | Persistent credential owned by the serving login |

Only the supervisor runs as root. The [three jobs](controller_launch.py)
have separate responsibilities.

- The **system supervisor** reserves the loopback listener and verifies
  the login, jobs, app metadata, connections and worker. It owns any HTTPS
  publication.
- The **Background holder** takes the GPU gate and verifies the [protected
  app](app_protected.py) before launching it as the restricted account.
  On first initialization the supervisor records the app directory's
  identity and exact permitted metadata. Subsequent starts reject drift.
- The **Aqua issuer** runs as the serving login. It delivers the key
  through a verified, unlinked file and checks [authenticated readiness](controller_health.py)
  for the exact model selection. It renews authorization while the login
  remains active.

## Verification scope

On 26 December 2026 a separately provisioned installation started in an
existing desktop session and again after a clean drain, restart, FileVault
unlock and login. With the screen locked, a client on that Mac saw an
anonymous HTTPS request denied, all four models with Qwen4 Spellbreaker
loaded first, and a correct authenticated answer.

That test used the [recorded controller](../docs/controller-2026-12-26.json)
and [signed app inputs](../docs/app-candidate-2026-12-26.json). It did not
exercise this fresh installer, a one-model reboot or recovery after a
power loss.

On 29 December 2026, the protected four-model installation completed
an in-place upgrade using `4ac5e08`. After a restart, FileVault unlock
and login, one worker listed the same four models. Loopback and private
HTTPS on that Mac both rejected anonymous requests and returned correct
authenticated answers from Qwen4 Spellbreaker. The rollback checks used
a disposable directory. Recovery from an interrupted upgrade on a live
installation remains unverified.
