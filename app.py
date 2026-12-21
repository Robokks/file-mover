import os, sys, threading
from pathlib import Path
import webview
from engine import Engine, BASE
DATA=Path(os.environ.get("LOCALAPPDATA",Path.home()/".local/share"))/"FileMover"
class API:
    def __init__(self,engine): self.engine=engine; self.window=None
    def state(self): return self.engine.snapshot()
    def save(self,jobs,auto):
        try: self.engine.save(jobs,auto); return {"ok":True}
        except Exception as e: return {"ok":False,"error":str(e)}
    def start(self):
        try: self.engine.start(); return {"ok":True}
        except Exception as e: return {"ok":False,"error":str(e)}
    def pause(self): self.engine.pause(); return {"ok":True}
    def browse(self):
        result=self.window.create_file_dialog(webview.FOLDER_DIALOG)
        return result[0] if result else ""
def main():
    DATA.mkdir(parents=True,exist_ok=True)
    guard=open(DATA/"instance.lock","a+b")
    if os.name=="nt":
        import msvcrt
        try: guard.seek(0); msvcrt.locking(guard.fileno(),msvcrt.LK_NBLCK,1)
        except OSError:
            import ctypes
            ctypes.windll.user32.MessageBoxW(None,"FileMover is already running.","FileMover",0)
            return
    engine=Engine(DATA); engine.start_monitor(); api=API(engine)
    win=webview.create_window("FileMover | Server Sync",str(BASE/"ui"/"index.html"),js_api=api,width=1180,height=780,min_size=(860,590))
    api.window=win
    if engine.auto and any(j["enabled"] for j in engine.jobs): engine.start()
    try: webview.start(debug=False)
    finally: engine.close(); guard.close()
if __name__=="__main__": main()
