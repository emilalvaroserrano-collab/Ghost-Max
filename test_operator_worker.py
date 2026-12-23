"""Extract actual worker class definitions; no server startup, daemon or remote effects."""
import ast,itertools,json,os,queue,subprocess,tempfile,threading,time,unittest,urllib.parse
from pathlib import Path
from unittest.mock import patch
import peekaboo_bridge as pb
import re
from types import SimpleNamespace
max_personalization=SimpleNamespace(voice_guidance=lambda: "")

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
oc_request=lambda *a,**k: {}
tree=ast.parse(Path("server.py").read_text())
compiled=ast.Module(body=[n for n in tree.body if isinstance(n,(ast.ClassDef,ast.FunctionDef)) and n.name in ("CodingWorker","OperatorWorker","operator_model_label","operator_model_failure")],type_ignores=[])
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
    def test_desktop_deadline_and_artifact_verification(self):
        w=OperatorWorker(oc_request_fn=lambda *a,**k:{},get_messages=lambda sid:[])
        self.assertEqual(w.timeout_s,1800)
        self.assertIsNone(w._deadline_reason({"_last_progress_mono":180},0,181))
        self.assertIn("stalled",w._deadline_reason({"_last_progress_mono":0},0,241))
        self.assertIsNone(w._deadline_reason({"_last_progress_mono":0,"_tool_inflight_since":1},0,400))
        folder=Path(self.t.name)/"Desktop"/"MAX-Benchmark";folder.mkdir(parents=True)
        objective="Open Desktop and create a folder named MAX-Benchmark. Save AI-Agent-Research.txt and Execution-Proof.png."
        self.assertEqual(len(w._requested_files(objective,self.t.name)["missing"]),2)
        for name in ("AI-Agent-Research.txt","Execution-Proof.png"):(folder/name).write_text("fixture")
        self.assertEqual(w._requested_files(objective,self.t.name)["missing"],[])

    def test_pinned_model_and_evidence_owner(self):
        calls=[]; pref=Pref()
        worker=None
        def oc(method,path,body,timeout=None):
            calls.append((path,body))
            if path=="/api/session": return {"data":{"id":"s1"}}
            if path.endswith("/prompt"):
                task=next(iter(worker.tasks.values()))
                pb.update(task["lease"],{"evidence":[{"kind":"ghost-max","tool":"computer_status"}]})
            return {}
        worker=OperatorWorker(oc_request_fn=oc,get_messages=lambda sid:[{"id":"x","type":"assistant","text":"Done"},{"id":"y","type":"idle"}],model_preference=pref)
        events=[];worker.subscribe(events.append)
        task=worker.submit("Find YouTube tab","voice1")
        pref.model["id"]="B"
        self.wait(lambda:not worker.busy())
        self.assertEqual(task["model"]["id"],"A")
        self.assertEqual(calls[0][1]["model"]["id"],"A")
        self.assertEqual(calls[0][1]["agent"],"max-ghost-worker")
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
