"""Unprivileged asset staging. All paths and model bytes are disposable."""
import hashlib, json, os, sys, tempfile, unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import asset_copy as ac


class Copy(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.addCleanup(self.unlock, tmp.name)
        self.root = Path(tmp.name) / 'source'
        self.dest = Path(tmp.name) / 'release'
        self.build = 'builds/demo/mlx-serve'
        self.pack = 'models/pack/config.json'
        self.files = {}
        for name in (self.build, self.pack, 'drafters/shared/config.json'):
            p = self.root / name
            p.parent.mkdir(parents=True)
            p.write_bytes(name.encode())
            self.files[name] = hashlib.sha256(name.encode()).hexdigest()
        self.links = {'served/alpha': '../models/pack', 'models/pack/drafter': '../../drafters/shared'}
        self.settings = {str(self.dest / 'served/alpha'): {}}

    def stage(self):
        return ac.stage(self.root, self.dest, self.files, self.links, self.settings)

    @staticmethod
    def unlock(tree):
        for d, _, _ in os.walk(tree):
            os.chmod(d, 0o700)

    def test_read_only_release_and_repeat(self):
        self.assertEqual(ac.digest(self.root, self.pack), self.files[self.pack])
        self.assertEqual(self.stage(), len(self.files))
        for name in self.files:
            path = self.dest / name
            self.assertEqual(path.read_bytes(), name.encode())
            self.assertFalse(path.samefile(self.root / name))
            self.assertEqual(path.stat().st_mode & 0o777, 0o500 if name == self.build else 0o400)
        self.assertEqual((self.dest / 'served/alpha/drafter').resolve(), (self.dest / 'drafters/shared').resolve())
        self.assertEqual(json.loads((self.dest / 'model-settings.json').read_text()), self.settings)
        ino = (self.dest / self.build).stat().st_ino
        self.assertEqual(self.stage(), 0)
        self.assertEqual((self.dest / self.build).stat().st_ino, ino)
        self.settings.clear()
        with self.assertRaises(ValueError):
            self.stage()

    def test_bad_source_never_publishes(self):
        path = self.root / self.pack
        path.unlink()
        for what in ('missing', 'symlink', 'fifo', 'hardlink', 'wrong digest'):
            with self.subTest(what=what):
                if what == 'symlink':
                    path.symlink_to(self.root / self.build)
                elif what == 'fifo':
                    os.mkfifo(path)
                elif what == 'hardlink':
                    os.link(self.root / self.build, path)
                elif what == 'wrong digest':
                    path.write_text('altered')
                if what != 'wrong digest':
                    with self.assertRaises((OSError, ValueError)):
                        ac.digest(self.root, self.pack)
                with self.assertRaises((OSError, ValueError)):
                    self.stage()
                path.unlink(missing_ok=True)
                self.assertEqual(list(self.dest.parent.iterdir()), [self.root])

    def test_symlink_parent_rejected_even_if_content_matches(self):
        p = self.root / 'models'
        p.rename(self.root / 'backup')
        p.symlink_to('backup')
        with self.assertRaises((OSError, ValueError)):
            self.stage()
        self.assertFalse(self.dest.exists())

    def test_replacement_during_copy_fails_even_with_identical_bytes(self):
        source = self.root / self.pack
        fdopen = os.fdopen

        def replace(fd, mode):
            if os.path.samestat(os.fstat(fd), source.stat()):
                replacement = source.with_suffix('.new')
                replacement.write_bytes(source.read_bytes())
                replacement.replace(source)
            return fdopen(fd, mode)

        with mock.patch.object(os, 'fdopen', replace), self.assertRaisesRegex(ValueError, 'changed'):
            self.stage()
        self.assertFalse(self.dest.exists())

    def test_reject_escapes_and_link_chains(self):
        for name in ('../outside', '/absolute', 'part//file', 'models/../file', '.', ''):
            with self.subTest(name=name), self.assertRaises(ValueError):
                ac.digest(self.root, name)
        for target in ('../../escape', '/absolute', '../models/missing', '../models/pack/config.json',
                       '../models/pack/drafter', '../served', '../models/../models/pack'):
            self.links['served/alpha'] = target
            with self.subTest(target=target), self.assertRaises(ValueError):
                self.stage()
            self.assertFalse(self.dest.exists())

    def test_existing_partial_directory_and_symlink_are_preserved(self):
        self.dest.mkdir()
        with self.assertRaises(ValueError):
            self.stage()
        self.dest.rmdir()
        self.dest.symlink_to('absent')
        with self.assertRaises(ValueError):
            self.stage()
        self.assertTrue(self.dest.is_symlink())

    def test_redirected_staged_link_is_not_repaired_or_followed(self):
        self.stage()
        link = self.dest / 'served/alpha'
        link.parent.chmod(0o700)
        link.unlink()
        link.symlink_to(self.root)
        link.parent.chmod(0o500)
        with self.assertRaisesRegex(ValueError, 'wrong link'):
            self.stage()
        self.assertEqual(os.readlink(link), str(self.root))

    def test_changed_file_or_permissions_or_extra_entry(self):
        self.stage()
        path = self.dest / self.pack
        path.chmod(0o600)
        with self.assertRaises(ValueError):
            self.stage()
        path.write_text('changed')
        path.chmod(0o400)
        with self.assertRaises(ValueError):
            self.stage()
        self.dest.chmod(0o700)
        (self.dest / 'extra').touch()
        self.dest.chmod(0o500)
        with self.assertRaisesRegex(ValueError, 'entries'):
            self.stage()

    def test_competing_empty_directory_wins_without_being_replaced(self):
        publish = ac._publish

        def competing(tmp, dest):
            dest.mkdir()
            self.ino = dest.stat().st_ino
            publish(tmp, dest)

        with mock.patch.object(ac, '_publish', competing), self.assertRaises(FileExistsError):
            self.stage()
        self.assertEqual(self.ino, self.dest.stat().st_ino)
        self.assertEqual(list(self.dest.iterdir()), [])
        self.assertEqual(set(self.dest.parent.iterdir()), {self.root, self.dest})

    def test_no_shared_parent_or_root(self):
        self.dest.parent.chmod(0o755)
        with self.assertRaises(ValueError):
            self.stage()
        self.dest.parent.chmod(0o700)
        with mock.patch.object(os, 'geteuid', return_value=0), self.assertRaises(ValueError):
            self.stage()
        self.assertFalse(self.dest.exists())


if __name__ == '__main__':
    unittest.main()
