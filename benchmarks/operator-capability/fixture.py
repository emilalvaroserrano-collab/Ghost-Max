"""Isolated MCP desktop fixture. No real system input, screen or network."""
import json,sys,time,pathlib,os
root=pathlib.Path(__file__).parent
log=root/"fixture-events.jsonl"
phase=0;query="";target="MAX-4827"
def record(tool,args,ok,detail):
    with log.open("a") as f:f.write(json.dumps(dict(tool=tool,args=args,ok=ok,detail=detail,t=time.time()))+"\n")
def response(req,result):print(json.dumps({"jsonrpc":"2.0","id":req["id"],"result":result}),flush=True)
def tool(name,desc,props,required):
    return {"name":name,"description":desc,"inputSchema":{"type":"object","properties":props,"required":required,"additionalProperties":False}}
schema=[
tool("ghost_task_get_ocr","Read current simulated browser window; OCR text includes global coordinates.",{},[]),
tool("ghost_task_click","Click visible screen coordinate, must use fresh OCR.",{"x":{"type":"integer"},"y":{"type":"integer"}},["x","y"]),
tool("ghost_task_type_text","Type into the focused field.",{"text":{"type":"string"}},["text"]),
tool("ghost_task_press_key","Press a key such as Return in the focused field.",{"key":{"type":"string"}},["key"])
]
for line in sys.stdin:
    try:
        req=json.loads(line);method=req.get("method")
        if "id" not in req:continue
        if method=="initialize":response(req,{"protocolVersion":req.get("params",{}).get("protocolVersion","2024-11-05"),"capabilities":{"tools":{"listChanged":False}},"serverInfo":{"name":"max-benchmark","version":"1"}})
        elif method=="tools/list":response(req,{"tools":schema})
        elif method=="ping":response(req,{})
        elif method=="tools/call":
            p=req.get("params",{});name=p.get("name");a=p.get("arguments") or {};ok=True
            if name=="ghost_task_get_ocr":
                if phase==4:phase=5;detail=f"Search results page: {query} | Found exactly one result. Verified result ID: R-9031."
                else:detail="Frontmost Chrome, page title Example Search. Toolbar: Tab Search center (910,25). Page search field center (410,280), bounds (220,250,450,60). "+("Focused page search field, current value: "+query if phase>=2 else "No field focused.")
                if phase==0:phase=1
            elif name=="ghost_task_click":
                ok=phase==1 and 220<=a.get("x",-1)<=670 and 250<=a.get("y",-1)<=310
                if ok:phase=2;detail="Focused page search field."
                else:detail="Wrong target or no fresh OCR. Do not click the Tab Search."
            elif name=="ghost_task_type_text":
                ok=phase==2 and a.get("text")==target
                if ok:phase=3;query=target;detail="Typed into page search box: "+query
                else:detail="No verified focused page search field, or incorrect query."
            elif name=="ghost_task_press_key":
                ok=phase==3 and str(a.get("key","")).lower() in ("return","enter")
                if ok:phase=4;detail="Search submitted. Read OCR to verify result."
                else:detail="Wrong key or no query."
            else:ok=False;detail="Unknown tool."
            record(name,a,ok,detail)
            response(req,{"content":[{"type":"text","text":detail}],"isError":not ok})
        else:response(req,{})
    except Exception as e:
        if "id" in req:print(json.dumps({"jsonrpc":"2.0","id":req["id"],"error":{"code":-32603,"message":"fixture error"}}),flush=True)
