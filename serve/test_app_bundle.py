"""Local bundle staging is independent of the installed service and signing keychain."""
import os
from pathlib import Path
import plistlib
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import app_bundle as bundle


class Packaging(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.build = self.root / "build"
        self.build.mkdir(mode=0o700)
        self.dest = self.root / "Candidate.app"
        self.fingerprint = "F" * 40
        self.team = "A" * 10
        self.sums = {}
        for name in bundle.layout.BUILD_FILES:
            p = self.build / name
            p.parent.mkdir(exist_ok=True)
            p.write_text(name)
            self.sums[name] = bundle.asset_copy.digest(self.build, name)
        uid = patch.object(os, "geteuid", return_value=os.getuid() or 501)
        uid.start()
        self.addCleanup(uid.stop)

    def test_rehearsal_discards_app_and_never_uses_keychain(self):
        (self.build / "extra").write_text("unreviewed")
        with patch.object(bundle, "check_paths"), patch.object(bundle, "tool") as tool, \
                patch.object(bundle, "sign") as sign:
            bundle.prepare(self.build, self.sums)
        self.assertEqual([x.args[0] for x in tool.call_args_list], ["install_name_tool"])
        self.assertEqual([x.args[0].name for x in sign.call_args_list], [*bundle.LIBS, "DeepMountain.app"])
        self.assertTrue(all(x.args[1:3] == ("-", None) for x in sign.call_args_list))
        self.assertFalse(sign.call_args.args[0].exists())
        self.assertEqual((self.build / "mlx-serve").read_text(), "mlx-serve")

    def test_manifest_is_an_exact_allowlist_and_copies_are_verified_before_tools(self):
        with patch.object(bundle, "tool") as tool:
            for sums in ({}, dict(self.sums, extra="a" * 64), dict(self.sums, NOTICE="z" * 64)):
                with self.assertRaises(ValueError):
                    bundle.prepare(self.build, sums)
            (self.build / "NOTICE").write_text("changed")
            with self.assertRaisesRegex(ValueError, "digest mismatch"):
                bundle.prepare(self.build, self.sums)
            (self.build / "NOTICE").unlink()
            (self.build / "NOTICE").symlink_to("LICENSE")
            with self.assertRaises(ValueError):
                bundle.prepare(self.build, self.sums)
            tool.assert_not_called()

    def test_never_publish_with_missing_or_ad_hoc_identity(self):
        with patch.object(bundle, "assemble") as assemble:
            for identity, team in [(None, None), ("-", self.team), (self.fingerprint, ""), ("abc", self.team)]:
                with self.assertRaises(ValueError):
                    bundle.prepare(self.build, self.sums, self.dest, identity, team)
            with self.assertRaises(ValueError):
                bundle.prepare(self.build, self.sums, None, self.fingerprint, self.team)
            assemble.assert_not_called()

    def test_model_options_require_reviewed_assets(self):
        with patch.object(bundle, "assemble") as assemble:
            for kwargs in ({"home": self.root}, {"models": ["trial"]}):
                with self.assertRaises(ValueError):
                    bundle.prepare(self.build, self.sums, **kwargs)
            assemble.assert_not_called()

    def test_destination_must_be_new_and_separate_from_source(self):
        self.dest.mkdir()
        for out in (self.dest, self.build / "Unsafe.app", self.root / "wrong"):
            with self.assertRaises(ValueError):
                bundle.prepare(self.build, self.sums, out, self.fingerprint, self.team)
        alias = self.root / "BUILD"
        if alias.exists() and alias.samefile(self.build):
            with self.assertRaisesRegex(ValueError, "source build"):
                bundle.prepare(self.build, self.sums, alias / "Unsafe.app", self.fingerprint, self.team)

    @unittest.skipIf(os.geteuid() == 0, "requires unprivileged directory ownership")
    def test_publish_only_after_identity_and_verification(self):
        def build():
            bundle.prepare(self.build, self.sums, self.dest, self.fingerprint, self.team)

        with patch.object(bundle, "tool", return_value=b"0 valid identities found"):
            with self.assertRaisesRegex(ValueError, "unavailable"):
                build()
        listing = f'  1) {self.fingerprint} "Apple Development"\n'.encode()
        with patch.object(bundle, "tool", return_value=listing), patch.object(bundle, "check_paths"):
            with patch.object(bundle, "sign", side_effect=ValueError("unverified")):
                with self.assertRaisesRegex(ValueError, "unverified"):
                    build()
            self.assertEqual(list(self.root.iterdir()), [self.build])
            with patch.object(bundle, "sign"):
                build()
        c = self.dest / "Contents"
        self.assertEqual((c / "Frameworks/mlx.metallib").resolve(), c / "Resources/mlx.metallib")
        self.assertEqual((c / "MacOS/mlx-serve").read_text(), "mlx-serve")
        self.assertEqual({p.name for p in (c / "Frameworks").iterdir()}, {*bundle.LIBS, "mlx.metallib"})
        self.assertFalse((c / "Resources/sandbox.plist").exists())

    def test_signature_requires_pinned_team_runtime_and_only_sandbox(self):
        self_path = Path("Candidate.app")
        meta = (f"Identifier={bundle.APP_ID}\nTeamIdentifier={self.team}\n"
                "CodeDirectory v=20400 flags=0x10000(runtime)\n").encode()

        def sign(details, rights):
            display = subprocess.CompletedProcess([], 0, stdout=plistlib.dumps(rights), stderr=details)
            with patch.object(bundle, "tool") as tool, patch.object(subprocess, "run", return_value=display):
                bundle.sign(self_path, self.fingerprint, self.team, Path("rights.plist"))
            return tool.call_args_list

        calls = sign(meta, bundle.RIGHTS)
        self.assertTrue(all(c.kwargs["timeout"] > 120 for c in calls))
        self.assertNotIn("--deep", calls[0].args)
        self.assertIn("--deep", calls[1].args)
        self.assertIn(self.fingerprint, calls[1].args[-2])
        self.assertIn(self.team, calls[1].args[-2])
        for details, rights in ((meta.replace(b"runtime", b"adhoc"), bundle.RIGHTS),
                                (meta.replace(self.team.encode(), b"other"), bundle.RIGHTS),
                                (meta, {}), (meta, {**bundle.RIGHTS, "com.apple.security.network.client": True})):
            with self.assertRaises(ValueError):
                sign(details, rights)

    def test_no_external_dependencies_or_unexpected_search_paths(self):
        def check(paths, dep):
            commands = "".join(f"cmd LC_RPATH\n path {p} (offset 12)\n" for p in paths)
            with patch.object(bundle, "tool", side_effect=[b"arm64", commands.encode(),
                                                         f"exe:\n  {dep} (compatibility version 1)\n".encode()]):
                bundle.check_paths(Path("exe"), True)

        check([bundle.RPATH], "@rpath/libmlx.dylib")
        for paths, dep in (([], "@rpath/libmlx.dylib"), ([bundle.RPATH, "/tmp"], "@rpath/libmlx.dylib"),
                           ([bundle.RPATH], "@rpath/extra.dylib"), ([bundle.RPATH], "/usr/lib/../extra"),
                           ([bundle.RPATH], "@executable_path/lib/libmlx.dylib")):
            with self.assertRaises(ValueError):
                check(paths, dep)


if __name__ == "__main__":
    unittest.main()
