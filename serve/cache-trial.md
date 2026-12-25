# Rehearse cache reuse under a restricted account

Use this optional test to check that an unpublished service can skip
first-load work after a restart. The login installer stays unchanged.
The [regular trial](README.md#prepare-a-restricted-trial) remains the
default. Its engine cannot write either cache.

The [pinned engine](https://github.com/ddalcu/mlx-serve/blob/513700ca3f578a6a2d286e13109abe123c199a60/src/engines/mlx/warm_requests.zig#L121-L213)
looks for completion files beside Metal's shader cache. It checks whether
it can open a file. It can also record completion after a warm request
failed. Check the engine log and the actual responses on both starts.
The completion files depend on the build, executable and model paths,
OS build and model settings. Changing `HOME` does not redirect these caches.

## Prepare one reviewed pair

Use the [full installed selection](README.md#prepare-a-restricted-trial)
and a release with `--warmup-full`. Obtain the output of
`/usr/bin/getconf DARWIN_USER_CACHE_DIR` under the **service identity**
and pass that value privately as `SERVICE_CACHE`. The verifier resolves it
again as that account. From the machine checkout, run as the ordinary login.

```sh
python3 deep-mountain/serve/trial.py prepare --installed-selection \
  --account "$TRIAL_ACCOUNT" --manifest "$scratch/all-reviewed.json" \
  --cache-dir "$SERVICE_CACHE" --tag cache-test \
  --launcher "$scratch/trial-exec" --out "$scratch/cache-test"
```

Review and stage the [protected trial tree](README.md#separate-administrator-preparation)
under `trials/cache-test/`. Keep one release, key, settings file and
launcher at the same paths throughout. Stage both plists and profiles.
Create empty, single-link `warmup.log` and `reuse.log` files owned by the
service user and group, mode 0600. The jobs direct stderr there. Protect
their parent and treat the logs as private, untrusted diagnostic input.

| Start | Plist | Profile | Enable file | Writable cache paths |
| --- | --- | --- | --- | --- |
| First | `warmup.plist` | `warmup.sb` | `warmup-enabled` | Metal and new completion files |
| Restart | `job.plist` | `trial.sb` | `enabled` | Metal only |

Under the service account's local APFS cache directory, the administrator
must reserve **two fresh directories** owned by the service user and
group, mode 0700, with no extended ACLs. Verify every physical ancestor.
Use exclusive, descriptor-relative creation or publish from protected
staging with a no-replace rename. Record identities before use. Stop if
either name already exists.

- `com.dalcu.mlx-core.mlx-serve` holds disposable Metal data on both starts.
- `mlx-serve-warm` holds one empty completion file per selected model.
  The first profile permits creating regular files with 16 lowercase
  hexadecimal digits and a `.full` suffix. An initial open can also write
  data. Keep all traffic synthetic and verify emptiness after shutdown.

## Check each transition

Follow the [maintenance boundary](README.md#maintenance-boundary) throughout.
These four checks replace the ordinary unphased `trial.py verify` command.
These commands verify a stopped job. An administrator handles registration,
startup, shutdown, ownership changes and removal separately. Never run
this checkout as root. Both jobs share a label and the same exclusive gate.
Allow only one enable file at a time, with the regular trial contents and
permissions. Change it under the gate. Unload each job and remove its
enable file before verification. Each check locks the gate only for that
call. Keep other processes under the service account stopped.

Use the trusted verifier as the service user with the independently
reviewed digest of `trial.json`. Keep every printed checkpoint outside
the service account's control. After each successful exit, set `PREVIOUS`
to just the 64 hexadecimal digits following `Next checkpoint`. The first
three checks each print a different digest. The last prints none. A
missing or mismatched digest stops the next check.

1. **Check the empty directories.** Both logs must be empty.

   ```sh
   python3 -B trial.py verify --sha256 "$REVIEW_SHA256" --phase warmup < "$REVIEW"
   ```

2. **Warm the selection.** Start only the first job. Verify the listener
   and authentication. Request each model by ID and verify the answer,
   served model and readiness. Return to the default last. Drain, stop,
   unload and disarm the job. Check the log and cache contents. Supply
   one `--passed-model` per successful model probe. These flags are
   operator attestations. The example assumes two selected models.

   ```sh
   python3 -B trial.py verify --sha256 "$REVIEW_SHA256" --phase populated \
     --previous "$PREVIOUS" --passed-model "$OTHER" --passed-model "$DEFAULT" < "$REVIEW"
   ```

3. **Make completion files read-only.** With the job stopped and the gate
   held, have the administrator move the verified marker directory into
   protected staging on the same volume, without replacing any destination.
   Recheck identity, file types, link counts, ACLs and empty contents using
   open descriptors. Set the directory to root and the service group,
   mode 0750, and each file to the same ownership, mode 0640. Return the
   same directory to its original name without overwriting anything.
   Never recursively change ownership through a service-writable path.
   Leave Metal untouched. Release the gate and use the checkpoint from
   the populated check.

   ```sh
   python3 -B trial.py verify --sha256 "$REVIEW_SHA256" --phase reuse \
     --previous "$PREVIOUS" < "$REVIEW"
   ```

4. **Check reuse.** Start only the restart job. Confirm a new process,
   repeat the probes, then drain, stop, unload and disarm it. Use the
   checkpoint from step 3. The verifier expects zero repeated full
   warm-up batches. Metal can change during use. The completion files
   must retain their identity, names, sizes and modification times.

   ```sh
   python3 -B trial.py verify --sha256 "$REVIEW_SHA256" --phase complete \
     --previous "$PREVIOUS" --passed-model "$OTHER" --passed-model "$DEFAULT" < "$REVIEW"
   ```

   After a successful check, continue to cleanup and recovery below.

## Cleanup and recovery

On success or failure, confirm the trial is drained, unloaded and
disarmed. Stop early if the release changes, a cache disappears or any
check fails. Preserve the failure evidence. Under exclusive maintenance, retire
only the two identified test directories, key and staging you created.
Leave unexpected entries isolated for inspection. Restore and verify the
original service using the [maintenance procedure](README.md#maintenance-boundary).
Rebuild the pair from empty directories for a new test. Never copy or
fabricate completion files. The sandbox restricts the engine, but another
unsandboxed process of the same user could replace entries in the parent.
