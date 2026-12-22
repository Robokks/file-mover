import tempfile, unittest, os, time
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
    def trigger_setup(self,mode="trigger",delay=0):
        self.triggers=self.root/"triggers"; self.triggers.mkdir()
        self.job=dict(self.job,mode=mode,trigger=str(self.triggers),pattern="Transfer*.txt",delay=delay)
        self.engine.save([self.job]); self.job=self.engine.jobs[0]
    def tick(self,advance=2):
        self.clock+=advance
        with patch("engine.time.monotonic",return_value=self.clock): self.engine.tick()
    def test_empty_trigger_and_nonempty_ignored(self):
        self.trigger_setup()
        f=self.src/"a.tdms"; f.write_bytes(b"data")
        nonempty=self.triggers/"Transfer_bad.txt"; nonempty.write_text("not empty")
        self.tick(); self.tick()
        self.assertFalse((self.dst/f.name).exists())
        marker=self.triggers/"Transfer_001.txt"; marker.touch()
        self.tick(); self.tick()
        self.assertFalse(marker.exists())
        self.assertTrue(nonempty.exists())
        self.assertEqual((self.dst/f.name).read_bytes(),b"data")
        self.assertTrue(f.exists())
    def test_trigger_waits_for_all_mappings_and_retry(self):
        self.trigger_setup()
        s2=self.root/"local2"; d2=self.root/"server2"; s2.mkdir(); d2.mkdir()
        self.engine.save([self.job,dict(self.job,id=None,name="Rig2",source=str(s2),destination=str(d2))])
        (self.src/"a.tdms").write_bytes(b"a"); (s2/"b.tdms").write_bytes(b"b")
        marker=self.triggers/"Transfer_002.txt"; marker.touch()
        d2.rmdir(); self.tick(); self.tick()
        self.assertTrue(marker.exists()); self.assertTrue((self.dst/"a.tdms").exists())
        d2.mkdir(); self.tick(); self.tick()
        self.assertFalse(marker.exists()); self.assertTrue((d2/"b.tdms").exists())
    def test_delayed_trigger(self):
        self.trigger_setup("delay",30)
        (self.src/"a.tdms").write_bytes(b"a")
        marker=self.triggers/"Transfer_003.txt"; marker.touch()
        self.tick(); self.tick(); self.assertTrue(marker.exists()); self.assertFalse((self.dst/"a.tdms").exists())
        with patch("engine.time.time_ns",return_value=marker.stat().st_mtime_ns+31_000_000_000):
            self.tick(); self.tick()
        self.assertFalse(marker.exists())
    def test_interval_waits(self):
        self.engine.save([dict(self.job,mode="interval",period=60)])
        (self.src/"a.tdms").write_bytes(b"a"); self.tick(); self.tick()
        self.assertTrue((self.dst/"a.tdms").exists())
        (self.src/"b.tdms").write_bytes(b"b"); self.tick(); self.tick()
        self.assertFalse((self.dst/"b.tdms").exists())
        self.tick(60); self.tick()
        self.assertTrue((self.dst/"b.tdms").exists())
    def test_trigger_restart_recovery(self):
        self.trigger_setup()
        marker=self.triggers/"Transfer_004.txt"; marker.touch()
        (self.src/"a.tdms").write_bytes(b"a")
        self.tick(); self.engine.close()
        self.engine=Engine(self.root/"state")
        self.tick(); self.tick()
        self.assertFalse(marker.exists()); self.assertTrue((self.dst/"a.tdms").exists())
    def test_active_database_extensions_rejected(self):
        with self.assertRaises(ValueError): validate([dict(self.job,extensions=".tdms,.mdf")])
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
