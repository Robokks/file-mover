import tempfile, unittest
from pathlib import Path
from unittest.mock import patch
from engine import Engine, validate

class WatcherTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.root=Path(self.tmp.name)
        self.src=self.root/"local"; self.dst=self.root/"server"
        self.src.mkdir(); self.dst.mkdir()
        self.engine=Engine(self.root/"state")
        self.job=dict(name="Rig 1",source=str(self.src),destination=str(self.dst),quiet=1)
        self.engine.save([self.job]); self.job=self.engine.jobs[0]
        self.clock=100
    def tearDown(self):
        self.engine.close(); self.tmp.cleanup()
    def scan(self):
        self.clock+=2
        with patch("engine.time.monotonic",return_value=self.clock): self.engine.scan(self.job)
    def sync(self): self.scan(); self.scan()
    def test_previous_and_new_and_extensions(self):
        (self.src/"older.tdms").write_bytes(b"old"); (self.src/"noise.txt").write_text("skip")
        self.sync()
        (self.src/"new.xlsx").write_bytes(b"new"); self.sync()
        self.assertEqual((self.dst/"older.tdms").read_bytes(),b"old")
        self.assertEqual((self.dst/"new.xlsx").read_bytes(),b"new")
        self.assertFalse((self.dst/"noise.txt").exists())
        self.assertTrue((self.src/"older.tdms").exists())
    def test_updated_file_and_no_duplicate(self):
        f=self.src/"current.mdp"; f.write_bytes(b"one"); self.sync()
        self.sync(); self.assertEqual(self.engine.snapshot()["counts"]["Copied"],1)
        f.write_bytes(b"two updated"); self.sync()
        self.assertEqual((self.dst/f.name).read_bytes(),b"two updated")
    def test_quiet_window_resets(self):
        f=self.src/"current.tdms"; f.write_bytes(b"a"); self.scan()
        f.write_bytes(b"bb"); self.scan()
        self.assertFalse((self.dst/f.name).exists())
        self.scan(); self.assertEqual((self.dst/f.name).read_bytes(),b"bb")
    def test_conflict_preserves_server_file(self):
        f=self.src/"report.xlsx"; f.write_bytes(b"source")
        target=self.dst/f.name; target.write_bytes(b"other"); self.sync()
        self.assertEqual(target.read_bytes(),b"other")
        self.assertEqual(self.engine.snapshot()["counts"]["Retry"],1)
        self.assertFalse(list(self.dst.glob("*.part")))
    def test_same_content_adopted(self):
        f=self.src/"report.xlsx"; f.write_bytes(b"same"); (self.dst/f.name).write_bytes(b"same"); self.sync()
        self.assertEqual(self.engine.snapshot()["counts"]["Verified"],1)
    def test_network_recovery(self):
        self.dst.rmdir(); (self.src/"new.tdms").write_bytes(b"a")
        with self.assertRaises(OSError): self.scan()
        self.dst.mkdir(); self.sync()
        self.assertTrue((self.dst/"new.tdms").exists())
    def test_persisted_history(self):
        (self.src/"a.tdms").write_bytes(b"a"); self.sync()
        self.engine.close(); self.engine=Engine(self.root/"state")
        self.job=self.engine.jobs[0]; self.sync()
        self.assertEqual(self.engine.snapshot()["counts"]["Copied"],1)
    def test_new_only(self):
        self.job["existing"]=False; self.engine.save([self.job]); self.job=self.engine.jobs[0]
        f=self.src/"old.xls"; f.write_bytes(b"a"); self.sync()
        self.assertFalse((self.dst/f.name).exists())
        f.write_bytes(b"change"); self.sync(); self.assertTrue((self.dst/f.name).exists())
    def test_subfolders_and_multiple_mappings(self):
        src2=self.root/"second"; dst2=self.root/"second-server"; src2.mkdir(); dst2.mkdir()
        self.engine.save([self.job,dict(name="Rig 2",source=str(src2),destination=str(dst2),quiet=1)])
        (self.src/"nested").mkdir(); (self.src/"nested"/"x.MDP").write_bytes(b"x")
        (src2/"x.tdms").write_bytes(b"y")
        self.job=self.engine.jobs[0]; self.sync()
        self.job=self.engine.jobs[1]; self.sync()
        self.assertEqual((self.dst/"nested"/"x.MDP").read_bytes(),b"x")
        self.assertEqual((dst2/"x.tdms").read_bytes(),b"y")
        self.assertIsNotNone(self.engine.snapshot()["storage"][self.job["id"]]["server"])
    def test_reject_overlap(self):
        with self.assertRaises(ValueError): validate([dict(source=str(self.src),destination=str(self.src/"backup"))])
    def test_failed_verification_leaves_no_partial(self):
        f=self.src/"a.tdms"; f.write_bytes(b"x"); self.scan()
        with patch("engine.shutil.copyfileobj",side_effect=OSError("Network write failed")),patch("engine.NATIVE",self.root/"missing"):
            self.scan()
        self.assertFalse((self.dst/f.name).exists())
        self.assertFalse(list(self.dst.iterdir()))
        self.clock+=10; self.scan()
        self.assertEqual((self.dst/f.name).read_bytes(),b"x")
    def test_missing_destination_recopied(self):
        f=self.src/"x.xlsx"; f.write_bytes(b"x"); self.sync(); (self.dst/f.name).unlink(); self.sync()
        self.assertTrue((self.dst/f.name).exists())

if __name__=="__main__": unittest.main()
