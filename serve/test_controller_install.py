"""Check installation boundaries with private fixture files. Never invoke sudo or launchd."""
import json
import os
from pathlib import Path
import plistlib
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import controller_install as install
from controller_protocol import Refused


class Install(unittest.TestCase):
    def test_idle_gui_job_prevents_account_setup(self):
        with patch.object(install.ownership, "current", return_value="legacy"), \
                patch.object(install.site, "engines", return_value=set()), \
                patch.object(install.controller_login, "_print", side_effect=[None, "idle"]) as lookup, \
                self.assertRaises(Refused):
            install.vacant(101)
        lookup.assert_called_with("gui/101/" + install.service.HEALTH_LABEL, 113)

    def test_release_loads_all_three_jobs_without_the_checkout_or_key(self):
        sources, _, _ = install.sources(install.service.ROOT)
        account = SimpleNamespace(pw_uid=123, pw_gid=123, pw_shell="/usr/bin/false",
                                  pw_dir=str(install.site.HOME))
        with tempfile.TemporaryDirectory() as tmp, patch.object(os, "getuid", return_value=101), \
                patch.object(os, "geteuid", return_value=101):
            folder = Path(tmp).resolve()
            for name, data in sources.items():
                (folder / name).write_text(data)
            config = dict(login_uid=101, tag="app-" + "a" * 16, identity=None)
            data = install.release(folder, account, config, b"fixture")
            pins = json.loads(data["pinned.json"])
            self.assertEqual(pins["files"], {k: install.digest(v) for k, v in data.items() if k != "pinned.json"})
            self.assertEqual([k for k in data if k.endswith(".plist") and "Sockets" in plistlib.loads(data[k])],
                             ["supervisor.plist"])
            slot = folder / "release"
            slot.mkdir()
            for name, body in data.items():
                (slot / name).write_bytes(body)
            subprocess.run([sys.executable, "-IBS", "-c",
                            "import os, sys; sys.path.append(os.getcwd()); "
                            "import controller_site, controller_transport, supervisor, holder, issuer; "
                            "assert (supervisor.ROLE, holder.ROLE, issuer.ROLE) == controller_site.ROLES"],
                           check=True, cwd=slot, timeout=10)
            self.assertIn("controller_upgrade.py", sources)
            self.assertFalse(set(data) & {"app_setup.py", "controller_install.py", "controller_stage.py",
                                          "controller_upgrade.py"})

    def test_private_key_is_reused_on_cancel_and_never_repaired(self):
        if sys.platform != "darwin":
            volume = patch.object(install.controller_volume, "volume_uuid", return_value="a" * 32)
            volume.start()
            self.addCleanup(volume.stop)
        with tempfile.TemporaryDirectory() as tmp, patch.object(Path, "home", return_value=Path(tmp).resolve()):
            path = install.LoginKey.path()
            path.parent.parent.mkdir(mode=0o700)
            meta = install.key_metadata()
            self.assertEqual(meta, install.key_metadata())
            self.assertEqual(len(meta), 5)
            self.assertTrue(install.controller_volume.valid_uuid(meta[0]))
            self.assertTrue(all(type(n) is int for n in meta[1:]))
            self.assertEqual(meta[-2:], [65, 0o600])
            path.write_bytes(b"broken")
            with self.assertRaises(Refused):
                install.key_metadata()
            self.assertEqual(path.read_bytes(), b"broken")


if __name__ == "__main__":
    unittest.main()
