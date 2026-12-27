import hashlib
import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import model_source as source

REPO = "owner/model"
REV = "a" * 40
SPEC = {"ref": f"{REPO}@{REV}"}


def row(name, data):
    return f"{hashlib.sha256(data).hexdigest()} {len(data)} {name}\n".encode()


class Response(io.BytesIO):
    def __init__(self, data, status=200, **headers):
        super().__init__(data)
        self.status = status
        self.getheader = headers.get


class DownloadTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.dest = Path(scratch.name).resolve() / "staging"
        mocked = patch.object(source.http.client, "HTTPSConnection")
        self.connect = mocked.start()
        self.addCleanup(mocked.stop)
        self.connection = self.connect.return_value

    def test_anonymous_pinned_redirect_and_exact_range(self):
        self.connection.getresponse.side_effect = [
            Response(b"", 302, Location="https://cdn.hf.co/object?query=1"),
            Response(b"abc", 206, **{"Content-Range": "bytes 8-10/15"}),
        ]
        self.assertEqual(source.fetch(REPO, REV, "weights", 8, 3), b"abc")
        requests = self.connection.request.call_args_list
        self.assertEqual([r.args[1] for r in requests], [f"/{REPO}/resolve/{REV}/weights", "/object?query=1"])
        self.assertEqual([r.kwargs["headers"] for r in requests], [{"Range": "bytes=8-10"}] * 2)

    def test_bounded_file_and_rejected_responses(self):
        self.connection.getresponse.return_value = Response(b"ok")
        self.assertEqual(source.fetch(REPO, REV, "config.json", None, 4), b"ok")
        for start, response in [
            (None, Response(b"toolong")),
            (None, Response(b"ab", **{"Content-Length": "3"})),
            (0, Response(b"abc")),
            (0, Response(b"abc", 206)),
            (0, Response(b"abc", 206, **{"Content-Range": "bytes 0-2/2"})),
            (0, Response(b"abc", 206, **{"Content-Range": "bytes 1-3/8"})),
            (0, Response(b"ab", 206, **{"Content-Range": "bytes 0-2/8"})),
            (0, Response(b"abcd", 206, **{"Content-Range": "bytes 0-2/8"})),
            (0, Response(b"", 302, Location="http://cdn.hf.co/file")),
            (0, Response(b"", 302, Location="https://huggingface.co.invalid/file")),
        ]:
            self.connection.getresponse.return_value = response
            with self.subTest(response=response), self.assertRaises(ValueError):
                source.fetch(REPO, REV, "weights", start, 3)

    def test_redirect_diagnostics_omit_query(self):
        self.connection.getresponse.side_effect = [
            item for _ in range(3) for item in
            (Response(b"", 302, Location="https://cdn.hf.co/object?query=private"), OSError("query=private"))]
        with self.assertRaises(OSError) as failure, patch.object(source.time, "sleep"):
            source.fetch(REPO, REV, "config", None, 4)
        self.assertNotIn("private", str(failure.exception))

    def test_resume_then_reuse_and_refuse_clobber(self):
        manifest = b"# pins\n" + row("config", b"ok") + row("weights", b"abcdef")
        self.connection.getresponse.side_effect = [
            Response(b"ok"), Response(b"abc"), Response(b"def", 206, **{"Content-Range": "bytes 3-5/6"}),
        ]
        with self.assertRaises(ValueError):
            source.download(SPEC, manifest, self.dest)
        target = self.dest / "weights"
        self.assertFalse(target.exists())
        source.download(SPEC, manifest, self.dest)
        self.assertEqual(self.connection.request.call_args.kwargs["headers"], {"Range": "bytes=3-5"})
        self.assertEqual(target.read_bytes(), b"abcdef")
        source.download(SPEC, manifest, self.dest)
        target.write_bytes(b"changed")
        with self.assertRaises(ValueError):
            source.download(SPEC, manifest, self.dest)
        self.assertEqual(target.read_bytes(), b"changed")

    def test_restart_partial_file_if_range_is_ignored(self):
        self.dest.mkdir(mode=0o700)
        (self.dest / ".weights.part").write_bytes(b"ab")
        (self.dest / ".weights.part").chmod(0o600)
        self.connection.getresponse.side_effect = [Response(b"abc"), Response(b"abc")]
        source.download(SPEC, row("weights", b"abc"), self.dest)
        self.assertEqual((self.dest / "weights").read_bytes(), b"abc")

    def test_reject_bad_digest_unsafe_paths_and_links(self):
        manifest = row("weights", b"abc")
        with self.assertRaises(ValueError):
            source.download(SPEC, row("../escape", b"abc"), self.dest)
        with self.assertRaises(ValueError):
            source.download({"ref": REPO + "@main"}, manifest, self.dest)
        self.connect.assert_not_called()
        self.connection.getresponse.return_value = Response(b"bad")
        with self.assertRaises(ValueError):
            source.download(SPEC, manifest, self.dest)
        self.assertEqual(list(self.dest.iterdir()), [])
        outside = self.dest.parent / "other"
        outside.write_bytes(b"a")
        (self.dest / ".weights.part").symlink_to(outside)
        with self.assertRaises((OSError, ValueError)):
            source.download(SPEC, manifest, self.dest)
        self.assertEqual(outside.read_bytes(), b"a")


if __name__ == "__main__":
    unittest.main()
