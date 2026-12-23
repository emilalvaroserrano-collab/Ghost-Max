"""Scheduled Tasks UI on top of Max's existing routine scheduler."""
import copy
import time
import re
import routines

TEMPLATES=[
 {"id":"health","name":"Mac health check","description":"Read current Max computer status.","schedule":{"type":"interval","minutes":60},"action":"health"},
 {"id":"apps","name":"App inventory","description":"List available and running apps.","schedule":{"type":"daily","time":"09:00"},"action":"apps"},
 {"id":"windows","name":"Window overview","description":"List visible windows and app names.","schedule":{"type":"daily","time":"09:00"},"action":"windows"},
 {"id":"open-app","name":"Open an app","description":"Open a named application using Max's normal approval rules.","schedule":{"type":"daily","time":"09:00"},"action":"open-app"},
 {"id":"review","name":"Daily Max project review","description":"Read-only OpenCode review of the Ghost-Max workspace.","schedule":{"type":"daily","time":"09:00"},"action":"opencode","prompt":"Review the Ghost-Max project's current state and summarize the three most useful next tasks. Do not edit files, contact services, deploy, or perform desktop actions."},
]
class ScheduledTasks:
 def __init__(self,store,runner,scheduler,workspace,can_start=lambda:True):
  self.store,self.runner,self.scheduler,self.workspace,self.can_start=store,runner,scheduler,workspace,can_start
 def _locked(self):return self.scheduler.control_lock
 def _get(self,ref):
  r=self.store.get(ref)
  if not r or not r.get("schedule"):raise routines.RoutineError("Scheduled task not found.")
  return r
 def status(self):
  jobs=[]
  for r in self.store.list():
   if not r.get("schedule"):continue
   sched=r["schedule"];status="finished" if sched.get("finished") else "paused" if sched.get("paused") else "scheduled"
   jobs.append({"id":r["id"],"name":r["name"],"description":r.get("description",""),"schedule":sched,
                "status":status,"last_run":r.get("last_run"),"last_status":r.get("last_status"),
                "last_result":r.get("last_result"),"scheduled_runs":r.get("scheduled_runs",0),
                "created_here":bool(r.get("scheduled_ui"))})
  ids={x["id"] for x in jobs}
  runs=[r for r in self.runner.recent() if r.get("routine_id") in ids][:15]
  return {"ok":True,"templates":TEMPLATES,"tasks":jobs,"runs":runs,
          "saved_routines":[{"id":r["id"],"name":r["name"]} for r in self.store.list() if not r.get("schedule")]}
 def create(self,body):
  name=str(body.get("name") or "").strip()
  if not name or len(name)>80:raise routines.RoutineError("Enter a task name up to 80 characters.")
  action=body.get("action");description=str(body.get("description") or "")[:400]
  params=[]
  if action=="health":steps=[{"tool":"computer_status","args":{}}]
  elif action=="apps":steps=[{"tool":"list_apps","args":{}}]
  elif action=="windows":steps=[{"tool":"list_windows","args":{}}]
  elif action=="open-app":
   app=str(body.get("app") or "").strip()
   if not app or len(app)>100 or not re.fullmatch(r"[A-Za-z0-9 ._()+&-]+",app):raise routines.RoutineError("Enter an installed app name.")
   steps=[{"tool":"open_app","args":{"app":app}}]
  elif action=="opencode":
   objective=str(body.get("prompt") or "").strip()
   if not objective or len(objective)>3000:raise routines.RoutineError("Enter a read-only OpenCode task prompt.")
   steps=[{"tool":"delegate_coding","args":{"workspace":self.workspace,"objective":objective,
                                          "mode":"read-only"}}]
  elif action=="saved":
   old=self.store.get(body.get("routine_id"))
   if not old or old.get("schedule"):raise routines.RoutineError("Choose an existing unscheduled routine.")
   steps=copy.deepcopy(old["steps"]);params=copy.deepcopy(old.get("params",[]))
   routines.resolve_params(old,{}) # scheduled runs must have all parameter defaults
  else:raise routines.RoutineError("Choose a supported task action.")
  s=body.get("schedule")
  if not isinstance(s,dict):raise routines.RoutineError("Choose a schedule.")
  if s.get("type")=="daily":
   schedule={"type":"daily","time":str(s.get("time",""))}
   if s.get("weekdays"):schedule["days"]=[0,1,2,3,4]
  elif s.get("type")=="interval":
   try:m=int(s.get("minutes"))
   except (ValueError,TypeError):raise routines.RoutineError("Enter an interval in minutes.")
   if not 1<=m<=10080:raise routines.RoutineError("Use an interval from 1 minute to 7 days.")
   schedule={"type":"interval","minutes":m}
  else:raise routines.RoutineError("Choose daily or interval.")
  if s.get("max_runs") not in (None,""):
   try:maxruns=int(s["max_runs"])
   except (ValueError,TypeError):raise routines.RoutineError("Max runs must be a whole number.")
   if not 1<=maxruns<=10000:raise routines.RoutineError("Max runs must be 1 to 10000.")
   schedule["max_runs"]=maxruns
  schedule["paused"]=body.get("enable") is not True
  with self._locked():
   saved=self.store.save({"name":name,"description":description,"steps":steps,"params":params,
                          "schedule":schedule,"trusted":False})
   self.store.patch(saved["id"],scheduled_ui=True,last_fired=time.time())
   return {"ok":True,"id":saved["id"],"status":"paused" if schedule["paused"] else "scheduled"}
 def _cancel_active(self,ident):
  for run in self.runner.recent():
   if run.get("routine_id")==ident and run.get("status")=="running":self.runner.cancel(run["id"])
 def action(self,ref,action):
  with self._locked():
   r=self._get(ref);ident=r["id"];sched=dict(r["schedule"])
   if action=="run":
    if not self.can_start():raise routines.RoutineError("Max is stopped. Resume Max before running a task.")
    run=self.runner.start(ident,{},source="scheduled-ui")
    return {"ok":True,"run":run}
   if action=="pause":
    sched["paused"]=True;self.store.patch(ident,schedule=sched);self._cancel_active(ident)
    return {"ok":True,"status":"paused"}
   if action=="resume":
    if sched.get("finished") or routines.schedule_over(sched,int(r.get("scheduled_runs") or 0),time.time()):
     raise routines.RoutineError("This schedule has finished. Create a new schedule.")
    sched["paused"]=False;self.store.patch(ident,schedule=sched,last_fired=time.time())
    return {"ok":True,"status":"scheduled"}
   if action=="remove":
    self._cancel_active(ident)
    if r.get("scheduled_ui"):self.store.delete(ident)
    else:self.store.patch(ident,schedule=None)
    return {"ok":True,"removed":True}
   raise routines.RoutineError("Unknown scheduled task control.")
