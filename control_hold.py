"""Explicit user takeover of desktop input; independent of emergency Stop."""
import os, pathlib
PATH=pathlib.Path(os.environ.get('MAX_DESKTOP_CONTROL_HOLD',str(pathlib.Path.home()/'.ghostpointer'/'max-user-control')))
def held():
    return PATH.exists()
def set_held(value):
    if value:
        PATH.parent.mkdir(parents=True,exist_ok=True)
        fd=os.open(PATH,os.O_CREAT|os.O_WRONLY|os.O_NOFOLLOW,0o600); os.close(fd)
    else: PATH.unlink(missing_ok=True)
    return held()
def block_message():
    return 'You have control of the Mac. Wait until the user chooses Give Max control; do not retry desktop input.' if held() else None
