"""Extract actual worker class definitions; no server startup, daemon or remote effects."""
import ast,itertools,json,os,queue,subprocess,tempfile,threading,time,unittest,urllib.parse
from pathlib import Path
from unittest.mock import patch
import peekaboo_bridge as pb

class CodingError(RuntimeError): pass
class Safety:
    def blocked_error(self): return None
class Pref:
    def __init__(self): self.model={"providerID":"test","id":"A"}
    def selected(self): return self.model.copy()
SAFETY=Safety()
OPERATOR_MODELS=Pref()
CODING_WORKSPACE=LOCATION="/tmp"
CODING_AGENTS={"read-only":"plan","edit":"build"}
CODING_POLL_S=.01
CODING_TIMEOUT_S=1
log=lambda _ : None
tree=ast.parse(Path("server.py").read_text())
compiled=ast.Module(body=[n for n in tree.body if isinstance(n,ast.ClassDef) and n.name in ("CodingWorker","OperatorWorker")],type_ignores=[])
exec(compile(compiled,"server.py","exec"))

class Tests(unittest.TestCase):
    def setUp(self):
        self.t=tempfile.TemporaryDirectory()
        self.p=patch.object(pb,"WORKDIR",Path(self.t.name)); self.p.start()
    def tearDown(self): self.p.stop();self.t.cleanup()
    def wait(self,fn):
        for _ in range(200):
            if fn(): return
            time.sleep(.005)
        self.fail("worker timed out")
    def test_pinned_model_and_evidence_owner(self):
        calls=[]; pref=Pref()
        worker=None
        def oc(method,path,body,timeout=None):
            calls.append((path,body))
            if path=="/api/session": return {"data":{"id":"s1"}}
            if path.endswith("/prompt"):
                task=next(iter(worker.tasks.values()))
                pb.update(task["lease"],{"evidence":[{"kind":"official-peekaboo","tool":"permissions"}]})
            return {}
        worker=OperatorWorker(oc_request_fn=oc,get_messages=lambda sid:[{"id":"x","type":"assistant","text":"Done"},{"id":"y","type":"idle"}],model_preference=pref)
        events=[];worker.subscribe(events.append)
        task=worker.submit("Find YouTube tab","voice1")
        pref.model["id"]="B"
        self.wait(lambda:not worker.busy())
        self.assertEqual(task["model"]["id"],"A")
        self.assertEqual(calls[0][1]["model"]["id"],"A")
        self.assertEqual(calls[0][1]["agent"],"max-computer-worker")
        self.assertEqual(worker.status(owner="voice2")["tasks"],[])
        self.assertEqual(worker.status(task["task_id"],"voice1")["task"]["status"],"completed")
        self.assertTrue(events[-1]["task"]["evidence"])
    def test_cancel_before_session_admitted(self):
        started=threading.Event();release=threading.Event();calls=[]
        def oc(method,path,body,timeout=None):
            calls.append(path)
            if path=="/api/session":
                started.set();release.wait(1)
                return {"data":{"id":"late"}}
            return {}
        worker=OperatorWorker(oc_request_fn=oc,get_messages=lambda sid:[])
        task=worker.submit("Find YouTube tab","voice1")
        self.assertTrue(started.wait(1))
        key=worker.tasks[task["task_id"]]["lease"]
        worker.cancel(owner="voice1")
        with self.assertRaises(RuntimeError): pb.lease(key)
        release.set()
        self.wait(lambda:any(x.endswith("/interrupt") for x in calls))
        self.assertFalse(any(x.endswith("/prompt") for x in calls))
        self.assertEqual(worker.status(task["task_id"],"voice1")["task"]["status"],"cancelled")
    def test_no_evidence_fails(self):
        def oc(method,path,body,timeout=None): return {"data":{"id":"s"}} if path=="/api/session" else {}
        worker=OperatorWorker(oc_request_fn=oc,get_messages=lambda sid:[{"type":"assistant","text":"Done"},{"type":"idle"}])
        task=worker.submit("Find YouTube tab","v")
        self.wait(lambda:not worker.busy())
        self.assertEqual(worker.status(task["task_id"],"v")["task"]["status"],"failed")

if __name__=="__main__": unittest.main()
