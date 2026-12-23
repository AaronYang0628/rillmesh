import gzip
import json
from pathlib import Path
import io
import os
import sys
import tempfile
import unittest
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "ops"))
import drill
import sandbox


class Drill(unittest.TestCase):
    def test_corruption_and_symlinks_fail_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            old, new = {"edge": b"installed"}, {"edge": b"candidate"}
            before, target = {"edge": sandbox.sha(old["edge"])}, {"edge": sandbox.sha(new["edge"])}
            with self.assertRaises(ValueError):
                sandbox.rehearse(root / "bad", old, old, before, target)
            self.assertFalse((root / "bad/drill-current").exists())
            folder = root / "good"
            sandbox.rehearse(folder, old, new, before, target)
            sandbox.verify_restored(folder, before, target)
            self.assertEqual((folder / "drill-current/edge").read_bytes(), old["edge"])
            (folder / "candidate/edge").unlink()
            (folder / "candidate/edge").symlink_to(folder / "previous/edge")
            with self.assertRaises(ValueError):
                sandbox.verify_restored(folder, before, target)

    def test_transfer_and_repeat_verify_in_fixture(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            old = sandbox.sha(Path(sys.executable).read_bytes())
            spec = dict(id=str(uuid.uuid4()), units={"edge":"test"}, sizes={"edge": 3}, verify=False,
                        before={"edge":old}, target={"edge":sandbox.sha(b"new")})
            running = {"edge": os.getpid()}
            def receive(payload):
                return sandbox.receive(spec, root, io.BytesIO(payload), lambda: running)
            with self.assertRaises(ValueError):
                receive(gzip.compress(b"bad"))
            self.assertEqual(receive(gzip.compress(b"new")), running)
            with self.assertRaises(ValueError):
                receive(gzip.compress(b"new"))
            spec["verify"] = True
            self.assertEqual(receive(b""), running)
            (root / spec["id"] / "candidate/edge").unlink()
            with self.assertRaises(ValueError):
                receive(b"")

    def test_snapshot_excludes_private_job_data(self):
        job = dict(fleet="fleet", revision="rev", phase="verified", at=2, results={"47":"verified"},
                   nodes=[dict(id="47", paired=True, different=[], running="private")],
                   requestId="private", processes="private")
        self.assertNotIn("private", json.dumps(drill.project(job)))
