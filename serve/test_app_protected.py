"""Offline protected-copy checks on synthetic files, with no signing tools or privileged setup."""

from contextlib import ExitStack
import hashlib
import os
from pathlib import Path
import plistlib
import stat
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import app_protected as protected


INFO = "Contents/Info.plist"
SEAL = "Contents/_CodeSignature/CodeResources"
PACK = "models/pack/config.json"
ROUTE = "served/demo"
IDENTITY, TEAM = "A" * 40, "B" * 10


class Protected(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.app = Path(stack.enter_context(tempfile.TemporaryDirectory())).resolve() / "Fixture.app"
        self.libs = ["Contents/Frameworks/" + name for name in protected.app_bundle.LIBS]
        code = {name: self.write(name, name.encode()) for name in
                (protected.MAIN, *self.libs, "Contents/Resources/mlx.metallib", "Contents/Resources/NOTICE",
                 "Contents/Resources/LICENSE", "Contents/Resources/LICENSE-APACHE-2.0")}
        code[INFO] = self.write(INFO, plistlib.dumps({"CFBundleIdentifier": protected.app_bundle.APP_ID,
                                                     "CFBundleExecutable": protected.app_bundle.ENGINE}))
        digest = self.write(protected.ASSETS + PACK, b"{}")
        target = "../models/pack"
        self.route = self.app / protected.ASSETS / ROUTE
        self.route.parent.mkdir()
        self.route.symlink_to(target)
        (self.app / protected.SHADER).symlink_to("../Resources/mlx.metallib")
        seal = {"Resources/Assets/" + PACK: {"hash2": bytes.fromhex(digest)},
                "Resources/Assets/" + ROUTE: {"symlink": target}}
        code[SEAL] = self.write(SEAL, plistlib.dumps({"files2": seal}))
        plan = {"models": {"demo": {"settings": {}}}, "default": "demo",
                "build": str(Path("builds") / protected.app_build.VERSION / protected.app_bundle.ENGINE),
                "ctx": 262144, "args": {"--ctx-size": "262144"}, "env": {}}
        self.record = {"schema": "deep-mountain/local-app/v1", "code": code, "sha256": {PACK: digest},
                       "links": {ROUTE: target}, "plan": plan,
                       "inputs": {"recipe_engine": protected.app_build.BASE_SHA256,
                                  "additional_patch": dict(protected.app_build.PATCH)}}
        # Simulate protected ownership and permissions, retaining real types,
        # link counts, paths, directory contents and hashes.
        self.overrides = {}
        original = Path.lstat

        def metadata(path):
            st = original(path)
            access = 0o550 if stat.S_ISDIR(st.st_mode) or path == self.app / protected.MAIN else 0o440
            fields = dict(st_uid=0, st_gid=23, st_mode=stat.S_IFMT(st.st_mode) | access, st_nlink=st.st_nlink)
            fields.update(self.overrides.get(path, {}))
            return SimpleNamespace(**fields)

        use = stack.enter_context
        use(patch.object(Path, "lstat", metadata))
        use(patch.object(os, "getegid", return_value=23))
        self.user = use(patch.object(protected.app_worker, "unprivileged"))
        self.acl = use(patch.object(protected.asset_copy, "_no_acl"))
        self.attrs = use(patch.object(protected.app_assets, "_check_xattrs"))
        self.paths = use(patch.object(protected.app_bundle, "check_paths"))
        self.signature = use(patch.object(protected.app_bundle, "verify_signature"))

    def write(self, name, raw):
        path = self.app / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)
        return hashlib.sha256(raw).hexdigest()

    def verify(self):
        protected.verify(self.app, self.record, IDENTITY, TEAM)

    def test_requires_complete_pinned_inputs_and_safe_asset_paths(self):
        bad = ({"schema": "unknown"}, {"code": {}}, {"inputs": dict(self.record["inputs"], additional_patch={})},
               {"plan": dict(self.record["plan"], models=["demo"])}, {"plan": dict(self.record["plan"], build="bad")},
               {"links": {"served/extra": "../models/pack"}},
               {"links": {ROUTE: "../../outside"}}, {"sha256": {PACK: "bad"}},
               {"sha256": {**self.record["sha256"], "models/../other": "a" * 64}},
               {"sha256": {**self.record["sha256"], "extra/file": "a" * 64}})
        for change in bad:
            with self.subTest(change=change), self.assertRaises(ValueError):
                protected.inventory({**self.record, **change})

    def test_rejects_missing_default_or_unreviewed_launch_flags(self):
        plan = self.record["plan"]
        for change in ({"default": "missing"}, {"args": {**plan["args"], "--api-key-env": "other"}}):
            with self.subTest(change=change), self.assertRaises(protected.service.Problems):
                protected.inventory({**self.record, "plan": {**plan, **change}})

    def test_checks_every_library_the_app_and_ancestor_acls(self):
        self.verify()
        self.user.assert_called_once()
        for name in self.libs:
            self.paths.assert_any_call(self.app / name, False)
            self.signature.assert_any_call(self.app / name, IDENTITY, TEAM, app=False)
        self.paths.assert_any_call(self.app / protected.MAIN, True)
        self.signature.assert_any_call(self.app, IDENTITY, TEAM, app=True)
        nodes = {self.app, *self.app.rglob("*")}
        self.assertEqual(set(self.acl.call_args.args[0]), {*self.app.parents, *nodes})
        self.assertEqual({entry.args[0] for entry in self.attrs.call_args_list}, nodes)
        self.attrs.reset_mock()
        with patch.object(protected, "_installed_root") as root:
            protected.verify(self.app, self.record, IDENTITY, TEAM, root_macl_sha256="a" * 64)
            self.assertEqual([c.args[0] for c in root.call_args_list], [self.app, self.app])
            self.assertEqual({c.args[0] for c in self.attrs.call_args_list}, nodes - {self.app})

    def test_refuses_incorrect_ownership_or_mode(self):
        for node, change in ((self.app.parent, {"st_mode": stat.S_IFDIR | 0o775}), (self.app, {"st_uid": 23}),
                             (self.route, {"st_gid": 0}), (self.app / INFO, {"st_mode": stat.S_IFREG | 0o640}),
                             (self.app / protected.MAIN, {"st_mode": stat.S_IFREG | 0o440})):
            self.overrides = {node: change}
            with self.subTest(node=node), self.assertRaises(ValueError):
                self.verify()
        self.signature.assert_not_called()

    def test_acl_and_extended_attribute_failures_stop_before_signing_checks(self):
        for check in (self.acl, self.attrs):
            check.side_effect = ValueError("unsafe metadata")
            with self.assertRaisesRegex(ValueError, "unsafe metadata"):
                self.verify()
            check.side_effect = None
        self.signature.assert_not_called()

    def test_rejects_linked_root_or_privileged_group(self):
        alias = self.app.parent / "Alias.app"
        alias.symlink_to(self.app)
        with self.assertRaises(ValueError):
            protected.verify(alias, self.record, IDENTITY, TEAM)
        with patch.object(os, "getegid", return_value=0), self.assertRaises(ValueError):
            self.verify()
        self.signature.assert_not_called()

    def test_rejects_hard_links_and_redirected_aliases(self):
        alias = self.app.parent / "alias"
        os.link(self.app / INFO, alias)
        with self.assertRaisesRegex(ValueError, "hard link"):
            self.verify()
        alias.unlink()
        self.route.unlink()
        self.route.symlink_to("../models")
        with self.assertRaisesRegex(ValueError, "link"):
            self.verify()

    def test_changed_pack_fails_before_signature_verification(self):
        self.write(protected.ASSETS + PACK, b"[]")
        with self.assertRaisesRegex(ValueError, "receipt"):
            self.verify()
        self.signature.assert_not_called()

    def test_rejects_unexpected_bundle_identifier_even_if_the_hash_matches(self):
        info = {"CFBundleIdentifier": "other", "CFBundleExecutable": protected.app_bundle.ENGINE}
        self.record["code"][INFO] = self.write(INFO, plistlib.dumps(info))
        with self.assertRaisesRegex(ValueError, "identity"):
            self.verify()
        self.signature.assert_not_called()

    def test_rejects_incomplete_resource_seal_even_if_the_hash_matches(self):
        self.record["code"][SEAL] = self.write(SEAL, plistlib.dumps({"files2": {}}))
        with self.assertRaisesRegex(ValueError, "sealed assets"):
            self.verify()

    def test_rejects_invalid_signing_inputs_and_signature_failure(self):
        for identity, team in (("bad", TEAM), (IDENTITY, "")):
            with self.assertRaises(ValueError):
                protected.verify(self.app, self.record, identity, team)
        self.signature.assert_not_called()
        self.signature.side_effect = ValueError("invalid signature")
        with self.assertRaisesRegex(ValueError, "invalid signature"):
            self.verify()

    def test_rechecks_tree_after_verifying_signatures(self):
        def inject(path, identity, team, *, app):
            if app:
                (path / "extra").touch()

        self.signature.side_effect = inject
        with self.assertRaisesRegex(ValueError, "directory contents"):
            self.verify()


if __name__ == "__main__":
    unittest.main()
