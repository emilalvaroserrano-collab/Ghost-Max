"""Explicit user takeover of desktop input; independent of emergency Stop."""
import os, pathlib
PATH=pathlib.Path(os.environ.get('MAX_DESKTOP_CONTROL_HOLD',str(pathlib.Path.home()/'.ghostpointer'/'max-user-control')))
AUTO=PATH.with_name('max-user-control-auto')
WAIT=PATH.with_name('max-user-control-wait')
def held():
    return PATH.exists()
def automatic():return held() and AUTO.exists()
def begin_wait():
    import time,json
    WAIT.parent.mkdir(parents=True,exist_ok=True)
    WAIT.write_text(json.dumps({'pid':os.getpid(),'until':time.time()+620}))
def end_wait():WAIT.unlink(missing_ok=True)
def waiting():
    import time,json
    try:
        d=json.loads(WAIT.read_text());os.kill(int(d['pid']),0);return held() and float(d['until'])>time.time()
    except (OSError,ValueError,KeyError,TypeError):return False
def set_held(value, automatic=False):
    if value:
        PATH.parent.mkdir(parents=True,exist_ok=True)
        existed=held()
        fd=os.open(PATH,os.O_CREAT|os.O_WRONLY|os.O_NOFOLLOW,0o600); os.close(fd)
        if automatic and not existed: AUTO.touch(mode=0o600,exist_ok=True)
        elif not automatic:AUTO.unlink(missing_ok=True)
    else:
        PATH.unlink(missing_ok=True); AUTO.unlink(missing_ok=True)
    return held()
def block_message():
    return 'You have control of the Mac. Wait until the user chooses Give Back Control; do not retry desktop input.' if held() else None

# Only a real foreground Peekaboo action owns the shared pointer.
FG=PATH.with_name("max-foreground-active")
def begin_foreground():
    import time,json,tempfile
    fd,tmp=tempfile.mkstemp(dir=FG.parent,prefix=".max-fg-");os.fchmod(fd,0o600)
    with os.fdopen(fd,"w") as f:json.dump({"pid":os.getpid(),"until":time.time()+650},f)
    os.replace(tmp,FG)
def end_foreground():
    try:FG.unlink()
    except FileNotFoundError:pass
def foreground_active():
    import json,time
    try:
        d=json.loads(FG.read_text());os.kill(int(d["pid"]),0);return float(d["until"])>time.time()
    except (OSError,ValueError,KeyError,TypeError):return False
