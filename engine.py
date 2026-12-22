"""Polling file watcher; durable state, atomic verified copies, no source deletion."""
from __future__ import annotations
import hashlib, json, os, shutil, sqlite3, subprocess, sys, tempfile, threading, time, uuid, fnmatch
from pathlib import Path
from datetime import datetime

DEFAULT_EXT = ".tdms,.mdp,.xls,.xlsx,.xlsm,.xlsb"
BASE = Path(getattr(sys, "_MEIPASS", Path(__file__).parent))
NATIVE = BASE / "native" / ("filemover-copy.exe" if os.name == "nt" else "filemover-copy")

def signature(p):
    s = p.stat()
    return [s.st_size,s.st_mtime_ns]

def digest(p):
    h=hashlib.sha256()
    with p.open("rb") as f:
        for b in iter(lambda:f.read(1024*1024),b""): h.update(b)
    return h.hexdigest()

def inside(a,b):
    return a == b or b in a.parents

def validate(jobs):
    out=[]; ids=set(); roots=[]
    for job in jobs:
        src=str(job.get("source","")).strip(); dst=str(job.get("destination","")).strip()
        if not src or not dst: raise ValueError("Both folder paths are required.")
        a,b=Path(src),Path(dst)
        if not a.is_absolute() or not b.is_absolute(): raise ValueError("Use absolute local or server paths.")
        a,b=a.resolve(),b.resolve()
        if inside(a,b) or inside(b,a): raise ValueError("Source and destination must not overlap.")
        ext=sorted(set("."+x.strip().lower().lstrip(".") for x in str(job.get("extensions",DEFAULT_EXT)).split(",") if x.strip()))
        if not ext or any(not x[1:].isalnum() for x in ext): raise ValueError("Enter comma-separated file extensions.")
        if set(ext)&{".mdf",".ldf",".ndf"}: raise ValueError("Active SQL database files cannot be copied. Use SQL synchronization or native backups.")
        mode=str(job.get("mode","watch")); period=int(job.get("period",300)); delay=int(job.get("delay",0))
        if mode not in ("watch","interval","trigger","delay"): raise ValueError("Invalid transfer mode.")
        if not 1<=period<=604800 or not 0<=delay<=604800: raise ValueError("Invalid interval or delay in seconds.")
        trigger=str(job.get("trigger","")).strip(); pattern=str(job.get("pattern","Transfer*.txt")).strip()
        if mode in ("trigger","delay"):
            if not job.get("existing",True): raise ValueError("TXT mappings must include previous files to recover pending tests safely.")
            if not trigger or not Path(trigger).is_absolute(): raise ValueError("Specify an absolute, dedicated TXT trigger folder.")
            trigger=str(Path(trigger).resolve())
            if not pattern.lower().endswith(".txt") or any(c in pattern for c in "/\\:") or not pattern: raise ValueError("Enter a TXT filename or wildcard (e.g. Transfer*.txt).")
        quiet=int(job.get("quiet",15))
        if not 1<=quiet<=86400: raise ValueError("Quiet time must be 1–86400 seconds.")
        ident=str(job.get("id") or uuid.uuid4().hex)
        if ident in ids: raise ValueError("Duplicate folder mapping.")
        ids.add(ident)
        roots.append((a,b))
        out.append(dict(id=ident,name=str(job.get("name") or "File transfer"),source=str(a),destination=str(b),
                        extensions=",".join(ext),quiet=quiet,recursive=bool(job.get("recursive",True)),
                        existing=bool(job.get("existing",True)),enabled=bool(job.get("enabled",True)),mode=mode,period=period,delay=delay,trigger=trigger,pattern=pattern))
    for i,(a,b) in enumerate(roots):
        for c,d in roots[i+1:]:
            if inside(b,c) or inside(c,b) or inside(d,a) or inside(a,d) or inside(b,d) or inside(d,b):
                raise ValueError("Server destinations must not overlap other watched or destination folders.")
    groups={}
    for j in out:
        if j["mode"] in ("trigger","delay"):
            t=Path(j["trigger"])
            if any(inside(t,r) or inside(r,t) for pair in roots for r in pair):
                raise ValueError("The trigger folder must be separate from all source and server folders.")
            # One pattern per trigger directory avoids ambiguous acknowledgement.
            prev=groups.setdefault(t,j["pattern"])
            if prev!=j["pattern"]: raise ValueError("Use the same TXT pattern for mappings sharing a trigger folder.")
    return out

class Engine:
    def __init__(self, folder, interval=2):
        self.folder=Path(folder); self.folder.mkdir(parents=True,exist_ok=True)
        self.lock=threading.RLock(); self.stop_event=threading.Event(); self.thread=None
        self.interval=interval; self.pending={}; self.retry={}; self.jobs=[]; self.faults={}; self.status={}; self.storage={}; self.next_due={}
        self.db=sqlite3.connect(self.folder/"history.sqlite",check_same_thread=False)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS copies(job TEXT, path TEXT, src TEXT, dst TEXT, hash TEXT, PRIMARY KEY(job,path));
        CREATE TABLE IF NOT EXISTS baseline(job TEXT,path TEXT,sig TEXT,PRIMARY KEY(job,path));
        CREATE TABLE IF NOT EXISTS initialized(job TEXT PRIMARY KEY);
        CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY, at TEXT, job TEXT, path TEXT, state TEXT, detail TEXT, bytes INTEGER);
        """)
        cfg=self.folder/"config.json"
        self.auto=False; self.monitor_stop=threading.Event(); self.monitor=None
        if cfg.exists():
            data=json.loads(cfg.read_text(encoding="utf8"))
            self.jobs=validate(data.get("jobs",[])); self.auto=bool(data.get("auto",False))
    def start_monitor(self):
        if self.monitor and self.monitor.is_alive(): return
        def loop():
            while not self.monitor_stop.is_set():
                for job in list(self.jobs):
                    if self.monitor_stop.is_set(): break
                    self.measure(job)
                self.monitor_stop.wait(5)
        self.monitor=threading.Thread(target=loop,daemon=True); self.monitor.start()
    def event(self,job,path,state,detail="",size=0):
        with self.lock,self.db:
            self.db.execute("INSERT INTO events(at,job,path,state,detail,bytes) VALUES(?,?,?,?,?,?)",
                            (datetime.now().astimezone().isoformat(timespec="seconds"),job,path,state,str(detail),size))
    def save(self,jobs,auto=False):
        if self.running: raise ValueError("Pause watching before editing folder mappings.")
        jobs=validate(jobs)
        # A changed mapping is a new synchronization identity.
        old={j["id"]:j for j in self.jobs}
        for j in jobs:
            prior=old.get(j["id"])
            if prior and any(j[k]!=prior[k] for k in ("source","destination","extensions","recursive","existing")):
                j["id"]=uuid.uuid4().hex
        cfg=self.folder/"config.json"; tmp=cfg.with_suffix(".tmp")
        tmp.write_text(json.dumps({"jobs":jobs,"auto":bool(auto)},indent=2),encoding="utf8"); os.replace(tmp,cfg)
        with self.lock:
            self.jobs=jobs; self.auto=bool(auto); self.pending.clear(); self.retry.clear(); self.status.clear(); self.storage.clear(); self.next_due.clear()
    @property
    def running(self): return bool(self.thread and self.thread.is_alive())
    def start(self):
        if self.running: return
        if not any(j["enabled"] for j in self.jobs): raise ValueError("Add and enable a folder mapping first.")
        self.stop_event.clear(); self.pending.clear(); self.next_due.clear(); self.thread=threading.Thread(target=self.loop,daemon=True); self.thread.start()
    def pause(self): self.stop_event.set()
    def attempt_scan(self,j,allow=True,cutoff=None):
        try:
            complete=self.scan(j,allow=allow,cutoff=cutoff)
            if self.faults.pop(j["id"],None): self.event(j["name"],"","Connected","Folder access restored")
            return complete
        except Exception as e:
            msg=str(e); self.status[j["id"]]="Offline / retrying"
            if self.faults.get(j["id"])!=msg:
                self.faults[j["id"]]=msg; self.event(j["name"],"","Error",msg)
            return False
    def tick(self):
        groups={}
        for j in self.jobs:
            if self.stop_event.is_set(): return
            if not j["enabled"]: continue
            mode=j["mode"]
            if mode in ("trigger","delay"):
                groups.setdefault((j["trigger"],j["pattern"]),[]).append(j)
                continue
            now=time.monotonic()
            due=mode=="watch" or now>=self.next_due.get(j["id"],0)
            complete=self.attempt_scan(j,due)
            if due and complete and mode=="interval":
                self.next_due[j["id"]]=time.monotonic()+j["period"]
            if j["id"] not in self.faults:
                self.status[j["id"]]="Watching" if mode=="watch" else ("Waiting for interval" if not due or complete else "Sync in progress")
        for (folder,pattern),jobs in groups.items():
            if self.stop_event.is_set(): return
            try:
                root=Path(folder)
                if not root.is_dir(): raise OSError("Trigger folder unavailable: "+folder)
                markers=[]
                for p in root.iterdir():
                    if p.is_symlink() or not fnmatch.fnmatch(p.name.lower(),pattern.lower()) or not p.is_file(): continue
                    sig=signature(p)
                    if sig[0]==0: markers.append((sig[1],p,sig))
                if not markers:
                    for j in jobs:
                        # Establish new-only baseline and observe stability without publishing.
                        self.attempt_scan(j,False); self.status[j["id"]]="Waiting for TXT"
                    continue
                _,marker,msig=min(markers,key=lambda x:(x[0],x[1].name))
                complete=True
                for j in jobs:
                    if self.stop_event.is_set(): return
                    ready=time.time_ns()>=msig[1]+(j["delay"] if j["mode"]=="delay" else 0)*1_000_000_000
                    ok=self.attempt_scan(j,ready)
                    if j["id"] not in self.faults:
                        self.status[j["id"]]="Waiting for trigger delay" if not ready else ("Trigger verified" if ok else "Trigger pending")
                    complete=complete and ready and bool(ok)
                if complete and not self.stop_event.is_set() and signature(marker)==msig and not marker.is_symlink():
                    # The producer must use a unique immutable marker per completed test.
                    marker.unlink()
                    self.event("TXT handshake",str(marker),"Acknowledged","All enabled trigger mappings verified; empty TXT deleted")
            except Exception as e:
                for j in jobs:
                    self.status[j["id"]]="Trigger error"
                    if self.faults.get(j["id"])!=str(e):
                        self.faults[j["id"]]=str(e); self.event(j["name"],folder,"Error",str(e))
    def loop(self):
        while not self.stop_event.is_set():
            self.tick()
            self.stop_event.wait(self.interval)
    def measure(self,j):
        root=Path(j["source"]); dest=Path(j["destination"])
        usage={}
        for label,folder in (("local",root),("server",dest)):
            try:
                d=shutil.disk_usage(folder); usage[label]={"total":d.total,"used":d.used,"free":d.free}
            except OSError: usage[label]=None
        self.storage[j["id"]]=usage
    def scan(self,j,allow=True,cutoff=None):
        if not self.monitor: self.measure(j)
        root=Path(j["source"]); dest=Path(j["destination"])
        if not root.is_dir(): raise OSError("Source folder unavailable: "+str(root))
        # Never create the configured share root.
        if not dest.is_dir(): raise OSError("Server folder unavailable: "+str(dest))
        jid=j["id"]; ext=set(j["extensions"].split(",")); found=[]
        def fail(e): raise e
        for folder,dirs,files in os.walk(root,onerror=fail,followlinks=False):
            if self.stop_event.is_set(): return
            dirs[:]=[x for x in dirs if j["recursive"] and not (Path(folder)/x).is_symlink()]
            for name in files:
                p=Path(folder)/name
                if name.startswith("~$") or p.suffix.lower() in {".mdf",".ldf",".ndf"} or p.suffix.lower() not in ext or p.is_symlink(): continue
                try:
                    if p.is_file():
                        sig=signature(p)
                        if cutoff is None or sig[1]<=cutoff: found.append((p,p.relative_to(root).as_posix(),sig))
                except FileNotFoundError: continue
        with self.lock,self.db:
            initialized=self.db.execute("SELECT 1 FROM initialized WHERE job=?",(jid,)).fetchone()
            if not initialized:
                if not j["existing"]:
                    self.db.executemany("INSERT OR REPLACE INTO baseline VALUES(?,?,?)",[(jid,r,json.dumps(s)) for _,r,s in found])
                self.db.execute("INSERT INTO initialized VALUES(?)",(jid,))
        now=time.monotonic(); seen={(jid,r) for _,r,_ in found}
        for k in list(self.pending):
            if k[0]==jid and k not in seen: self.pending.pop(k,None); self.retry.pop(k,None)
        for p,r,s in found:
            if self.stop_event.is_set(): return
            key=jid,r; encoded=json.dumps(s); target=dest/r
            with self.lock:
                rec=self.db.execute("SELECT src,dst,hash FROM copies WHERE job=? AND path=?",key).fetchone()
                base=self.db.execute("SELECT sig FROM baseline WHERE job=? AND path=?",key).fetchone()
            if base and base[0]!=encoded:
                with self.lock,self.db: self.db.execute("DELETE FROM baseline WHERE job=? AND path=?",key)
            if base and base[0]==encoded and not rec:
                self.pending.pop(key,None); continue
            try:
                if rec and rec[0]==encoded and target.is_file() and json.loads(rec[1])==signature(target):
                    self.pending.pop(key,None); self.retry.pop(key,None); continue
                prev=self.pending.get(key)
                if not prev or prev[0]!=s:
                    self.pending[key]=(s,now); self.retry.pop(key,None); continue
                if not allow or now-prev[1]<j["quiet"] or now<self.retry.get(key,0): continue
                self.copy(j,p,r,s,target,rec)
                self.pending.pop(key,None); self.retry.pop(key,None)
            except Exception as e:
                self.retry[key]=time.monotonic()+max(5,self.interval)
                self.event(j["name"],r,"Retry",str(e))
        return not any(k[0]==jid for k in self.pending)
    def copy(self,j,source,relative,sig,target,rec):
        self.status[j["id"]]="Copying "+relative
        root=Path(j["destination"])
        if not root.is_dir(): raise OSError("Server folder unavailable")
        if not inside(target.resolve(),root.resolve()) or target.is_symlink(): raise OSError("Unsafe destination path")
        target.parent.mkdir(parents=True,exist_ok=True)
        if source.stat().st_size!=sig[0] or signature(source)!=sig: raise OSError("Source changed; waiting")
        target_sig=signature(target) if target.exists() else None
        source_hash=digest(source)
        if signature(source)!=sig: raise OSError("Source changed while reading")
        if target_sig is not None:
            old_hash=digest(target)
            if old_hash==source_hash:
                if signature(source)!=sig or signature(target)!=target_sig: raise OSError("File changed during verification")
                self.record(j,relative,sig,target_sig,source_hash,"Verified",0); return
            if not rec or rec[2]!=old_hash:
                raise OSError("Destination conflict: different file already exists; no overwrite")
        fd,tmp=tempfile.mkstemp(prefix=".filemover-",suffix=".part",dir=target.parent); os.close(fd)
        temp=Path(tmp)
        try:
            if NATIVE.is_file():
                subprocess.run([str(NATIVE),str(source),str(temp)],check=True,capture_output=True,creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
            else:
                with source.open("rb") as f,temp.open("wb") as g:
                    shutil.copyfileobj(f,g,1024*1024); g.flush(); os.fsync(g.fileno())
            if digest(temp)!=source_hash or signature(source)!=sig or digest(source)!=source_hash or signature(source)!=sig:
                raise OSError("Source changed or copy verification failed")
            if self.stop_event.is_set(): raise OSError("Paused before publishing")
            if (signature(target) if target.exists() else None)!=target_sig: raise OSError("Destination changed during copy")
            os.utime(temp,ns=(source.stat().st_atime_ns,sig[1]))
            if target_sig is None and os.name=="nt": os.rename(temp,target)
            elif target_sig is None:
                os.link(temp,target); temp.unlink()
            else: os.replace(temp,target)
            self.record(j,relative,sig,signature(target),source_hash,"Copied",sig[0])
        finally:
            temp.unlink(missing_ok=True)
    def record(self,j,r,s,d,h,state,size):
        with self.lock,self.db:
            self.db.execute("INSERT OR REPLACE INTO copies VALUES(?,?,?,?,?)",(j["id"],r,json.dumps(s),json.dumps(d),h))
        self.event(j["name"],r,state,"SHA-256 verified",size)
    def snapshot(self):
        with self.lock:
            events=self.db.execute("SELECT at,job,path,state,detail,bytes FROM events ORDER BY id DESC LIMIT 200").fetchall()
            counts=dict(self.db.execute("SELECT state,COUNT(*) FROM events GROUP BY state").fetchall())
            total=self.db.execute("SELECT COALESCE(SUM(bytes),0) FROM events WHERE state='Copied'").fetchone()[0]
            return dict(jobs=self.jobs,auto=self.auto,running=self.running,stopping=self.running and self.stop_event.is_set(),
                        pending=len(self.pending),counts=counts,bytes=total,native=NATIVE.is_file(),
                        status=dict(self.status),storage=dict(self.storage),events=[dict(zip(("at","job","path","state","detail","bytes"),e)) for e in events])
    def close(self):
        self.monitor_stop.set(); self.pause()
        if self.thread: self.thread.join()
        self.db.close()
