"""Private, lease-scoped Peekaboo worker bridge. No ungated action fallback."""
import fcntl, hashlib, json, os, secrets, socket, subprocess, time
from contextlib import contextmanager
from pathlib import Path

WORKDIR = Path(os.environ.get("GHOST_PEEKABOO_LEASE_DIR", "~/.ghostpointer/max-native/leases")).expanduser()
SOCKET = Path(os.environ.get("GHOST_PEEKABOO_SOCKET","~/.ghostpointer/max-native/peekaboo.sock")).expanduser()
CLI = "/opt/homebrew/bin/peekaboo"

def _path(key):
    if not isinstance(key, str) or len(key)!=32 or any(c not in '0123456789abcdef' for c in key):
        raise ValueError("Invalid operator job lease")
    return WORKDIR / (key+".json")

def _write(path, obj):
    WORKDIR.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(WORKDIR,0o700)
    tmp=path.with_name(path.name+"."+secrets.token_hex(4))
    fd=os.open(tmp,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
    with os.fdopen(fd,"w") as f: json.dump(obj,f)
    os.replace(tmp,path)

def create_lease(ttl=1800):
    key=secrets.token_hex(16)
    _write(_path(key),{"job":key,"expires_at":time.time()+ttl,"observations":{},"evidence":[]})
    return key

@contextmanager
def _lease_lock(key):
    p=_path(key)
    if not WORKDIR.is_dir(): raise RuntimeError("Operator job is no longer active")
    with open(str(p)+".lock","a") as f:
        os.chmod(str(p)+".lock",0o600)
        fcntl.flock(f,fcntl.LOCK_EX)
        yield

def revoke(key):
    if key:
        with _lease_lock(key): _path(key).unlink(missing_ok=True)

def update(key, changes):
    with _lease_lock(key):
        obj=lease(key); obj.update(changes); _write(_path(key),obj)

def target_info(job,target):
    obj=lease(job)
    expected=obj["observations"].get(target)
    if not expected: raise RuntimeError("Target missing or stale; search again")
    return expected


def lease(key):
    try: obj=json.loads(_path(key).read_text())
    except (OSError,ValueError): raise RuntimeError("Operator job is no longer active")
    if obj["expires_at"]<time.time() or obj.get("job")!=key: raise RuntimeError("Operator job lease expired")
    return obj

def _socket_call(op, **kw):
    data=json.dumps(dict(op=op,**kw)).encode()+b"\n"
    with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as s:
        s.settimeout(12)
        s.connect(str(SOCKET)); s.sendall(data)
        with s.makefile("rb") as f: raw=f.readline(16*1024*1024)
    if not raw: raise RuntimeError("Max native helper returned no result")
    res=json.loads(raw)
    if not isinstance(res,dict): raise RuntimeError("Unexpected Peekaboo response")
    if res.get("error") or res.get("success") is False or res.get("ok") is False:
        raise RuntimeError(str(res.get("error") or res.get("message") or "Peekaboo rejected the action"))
    return res

def observe(op, **kw):
    try: return _socket_call(op,**kw)
    except (FileNotFoundError,ConnectionRefusedError,TimeoutError):
        if op not in ("windows","see"): raise RuntimeError("Open Max.app to enable native computer control")
        args=["window","list"] if op=="windows" else ["see","--tree","--no-screenshot","--fresh","--depth","12","--max-elements","1000","--timeout","5000"]
        if kw.get("window_id"): args+=["--window-id",str(kw["window_id"])]
        elif kw.get("app"): args+=["--app",kw["app"]]
        p=subprocess.run([CLI,*args,"--json"],capture_output=True,text=True,timeout=10,check=True)
        return json.loads(p.stdout)

def _data(result):
    if isinstance(result.get("data"),dict): return result["data"]
    if isinstance(result.get("result"),dict): return result["result"]
    return result

def _elements(result):
    data=_data(result)
    elems=data.get("ui_elements",data.get("elements",[]))
    if isinstance(elems,dict): elems=list(elems.values())
    out=[]
    def walk(nodes):
        for el in nodes:
            if not isinstance(el,dict): continue
            if el.get("id") or el.get("element_id"): out.append(el)
            if isinstance(el.get("children"),list): walk(el["children"])
    walk(elems if isinstance(elems,list) else [])
    return out

def _identity(el):
    return {k:el.get(k) for k in ("ax_role","role","role_description","title","label","description","bounds","is_selected","is_actionable","is_enabled")}

def _label(el):
    return " ".join(str(el.get(k) or "") for k in ("title","label","description","role_description"))

def _id(el):
    return str(el.get("id") or el.get("element_id") or "")

def _snapshot(result):
    d=_data(result)
    return d.get("snapshot_id") or d.get("snapshotId") or result.get("snapshot_id")

def find(job, app, query, window_id=None):
    lease(job)
    if not app.strip() or not query.strip(): raise ValueError("app and exact query are required")
    if len(query)>120 or len(app)>100: raise ValueError("Target query too long")
    win=observe("windows",app=app)
    d=_data(win); windows=d.get("windows",[])
    if not isinstance(windows,list): raise RuntimeError("Peekaboo windows result unavailable")
    ids=[str(w.get("window_id") or w.get("windowId") or w.get("id")) for w in windows if isinstance(w,dict)]
    if window_id:
        if str(window_id) not in ids: raise RuntimeError("Window no longer belongs to the target app")
        ids=[str(window_id)]
    found=[]
    for wid in ids[:16]:
        state=observe("see",window_id=wid,capture=False)
        data=_data(state)
        if str(data.get("application_name","")).casefold()!=app.casefold(): continue
        if data.get("mutation_targeting_available") is not True: continue
        for el in _elements(state):
            label=_label(el)
            if query.casefold() not in label.casefold(): continue
            if not el.get("is_actionable") or el.get("is_enabled") is False: continue
            if not _id(el) or not _snapshot(state): continue
            token=hashlib.sha256(json.dumps([wid,_identity(el)],sort_keys=True).encode()).hexdigest()[:24]
            found.append({"target":token,"window_id":wid,"app":app,"label":label[:180],"identity":_identity(el)})
    update(job,{"observations":{x["target"]:x for x in found},"evidence":lease(job)["evidence"][-9:]+[{"kind":"find","app":app,"query":query,"matches":len(found)}]})
    return {"ok":True,"matches":[{k:v for k,v in x.items() if k!="identity"} for x in found],"count":len(found),"truncated":len(ids)>16}

def click(job, target, safety_check):
    obj=lease(job); expected=obj["observations"].get(target)
    if not expected: raise RuntimeError("Target missing or stale; search again")
    if len(obj["observations"])!=1: raise RuntimeError("Ambiguous targets; ask or narrow query")
    label=(expected["app"]+" "+expected["label"]).casefold()
    if any(x in label for x in ("password","api key","max.cloudgpu","127.0.0.1:8765","ghost operator","mac operator","max os","keychain access","terminal","script editor","passwords")):
        raise RuntimeError("Protected target")
    # Refresh immediately inside Ghost's desktop lock and compare exact semantic identity and bounds.
    state=observe("see",window_id=expected["window_id"],capture=False)
    data=_data(state)
    if str(data.get("application_name","")).casefold()!=expected["app"].casefold() or data.get("mutation_targeting_available") is not True:
        raise RuntimeError("Target window identity changed or targeting unavailable")
    matches=[el for el in _elements(state) if _identity(el)==expected["identity"]]
    if len(matches)!=1 or not _snapshot(state): raise RuntimeError("Target changed; search again before acting")
    auth={"window_id":expected["window_id"],"snapshot_id":_snapshot(state),"element_id":_id(matches[0]),"expires_at":time.time()+10}
    update(job,{"click_authorization":auth})
    # No direct CLI fallback for mutation.
    try:
        lease(job); safety_check()
        result=_socket_call("click",job=job,window_id=expected["window_id"],snapshot_id=_snapshot(state),element_id=_id(matches[0]))
        lease(job)
        update(job,{"observations":{},"evidence":lease(job)["evidence"][-9:]+[{"kind":"click","app":expected["app"],"target":expected["label"]}]})
    finally:
        try: update(job,{"click_authorization":None})
        except RuntimeError: pass
    return {"ok":True,"clicked":expected["label"],"result":result,"note":"Re-observe the target to verify the outcome"}
