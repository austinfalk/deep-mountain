"""Exercise the release exchange in a disposable directory with no service, credentials or sudo."""
from contextlib import ExitStack
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import controller_upgrade as change
from controller_protocol import Refused


class Upgrade(unittest.TestCase):
    def test_selection_preserves_order_arguments_drafter_and_identity(self):
        plan = dict(models={"default": {}, "other": {}}, build="old", args={"ctx": 3})
        receipt = dict(plan=plan, sha256={"pack": "digest"}, links={"drafter": "shared"})
        old = dict(receipt=receipt, identity="one", key_metadata=[1], signer=["signer", "team"])
        new = dict(old, previous="seal", receipt=dict(receipt, plan=dict(plan, build="new")))
        change._matching(old, new, "seal")
        for edited in (dict(identity="other"), dict(signer=[]), dict(key_metadata=[2]),
                       dict(receipt=dict(receipt, sha256={})), dict(receipt=dict(receipt, links={})),
                       dict(receipt=dict(receipt, plan=dict(plan, args={}))),
                       dict(receipt=dict(receipt, plan=dict(plan, models={"other": {}, "default": {}})))):
            with self.assertRaises(Refused):
                change._matching(old, dict(new, **edited), "seal")
        previous = "a" * 64
        self.assertNotEqual(change.install.upgrade_id(previous, b"one"), change.install.upgrade_id(previous, b"two"))

    def test_parked_owner_cannot_share_the_listener_or_have_started_jobs(self):
        jobs = {role: change.launch._Job(role, Path("/fixture") / role, b"") for role in change.site.ROLES}
        data = "path = /fixture/supervisor\nruns = 2\npid = 77\nlast exit code = 43"
        with tempfile.TemporaryDirectory() as tmp, patch.object(change.site, "CONTROL", Path(tmp)), \
                patch.object(change.launch, "_print") as lookup, patch.object(change.site, "processes") as owners:
            active = {"supervisor": data}
            lookup.side_effect = lambda name, *a: active.get(name)
            for owners.return_value in ({77}, {1, 77}):
                change._parked(jobs, "boot")
            for owners.return_value in (set(), {1}, {1, 77, 99}):
                with self.assertRaises(Refused):
                    change._parked(jobs, "boot")
            owners.return_value = {77}
            active["issuer"] = "running"
            with self.assertRaises(Refused):
                change._parked(jobs, "boot")
            del active["issuer"]
            active["supervisor"] = data.replace("runs = 2", "runs = 1")
            with self.assertRaises(Refused):
                change._parked(jobs, "boot")
            active["supervisor"] = data
            (Path(tmp) / "run" / "boot").mkdir(parents=True)
            with self.assertRaises(RuntimeError):
                change._parked(jobs, "boot")

    def test_listener_refuses_a_pending_connection(self):
        address = change.service.HOST + "." + str(change.service.PORT)
        listing = "Active connections\nProto process:pid\n" + f"tcp4 0 0 {address} *.* LISTEN" + " 0" * 14
        queue = f"0/0/128 {address}"
        with patch.object(change.site, "processes", return_value={1}), patch.object(change.site, "text") as rows:
            rows.side_effect = [listing, queue]
            change._listener()
            active = listing + "\n" + listing.splitlines()[2].replace("LISTEN", "ESTABLISHED")
            for traffic in ([listing, f"1/0/128 {address}"], [active, queue]):
                rows.side_effect = traffic
                with self.assertRaises(Refused):
                    change._listener()

    @unittest.skipUnless(sys.platform == "darwin", "Darwin atomic directory exchange")
    def test_rollback_after_each_possible_interruption(self):
        with ExitStack() as stack:
            root = Path(stack.enter_context(tempfile.TemporaryDirectory())).resolve()
            old, new = (change.install.digest(data) for data in (b"old", b"new"))
            pairs = tuple((root / "live" / name, root / "bank" / name) for name in ("control", "holder", "enabled"))
            for i, (data, seal) in enumerate(((b"old", old), (b"new", new))):
                for pair in pairs[:2]:
                    pair[i].mkdir(parents=True)
                    (pair[i] / "pinned.json").write_bytes(data)
                pairs[2][i].write_text(seal + "\n")
            # Only the fixture ownership differs. Exercise real renames, reads and directory syncs.
            stack.enter_context(patch.object(change.site, "read", Path.read_bytes))
            stack.enter_context(patch.object(change, "_read", lambda p, mode: p.read_bytes()))
            identities = [p.stat().st_ino for pair in pairs for p in pair]
            swap = change._swap
            for cut in range(1, 4):
                def interrupt(live, saved):
                    swap(live, saved)
                    if saved == pairs[cut - 1][1]:
                        raise InterruptedError

                with patch.object(change, "_swap", interrupt), self.assertRaises(InterruptedError):
                    change._switch(pairs, old, new, rollback=False)
                self.assertEqual(change._position(pairs, old, new), cut)
                change._switch(pairs, old, new, rollback=True)
                self.assertEqual([p.stat().st_ino for pair in pairs for p in pair], identities)
            swap(*pairs[1])
            with self.assertRaises(Refused):
                change._switch(pairs, old, new, rollback=True)


if __name__ == "__main__":
    unittest.main()
