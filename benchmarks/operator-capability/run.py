import sys,os,pathlib,json,shutil,time,subprocess,re
script_root=pathlib.Path(__file__).parent
root=pathlib.Path(os.environ.get('MAX_BENCHMARK_OUTPUT',str(pathlib.Path.home()/'.ghostpointer/operator-benchmarks')))
root.mkdir(mode=0o700,parents=True,exist_ok=True)
model=sys.argv[1];ref=model.split('#')[0];provider=ref.split('/')[0]
if provider not in ('maxos','ollama') and not ('free' in ref.lower() or ref.endswith('/big-pickle')):raise SystemExit('Only explicit free or local models are allowed in this benchmark.')
folder=root/re.sub(r'[^a-zA-Z0-9_.-]+','_',model)
folder.mkdir(exist_ok=True);os.chmod(folder,0o700)
shutil.copy(script_root/'fixture.py',folder/'fixture.py')
log=folder/'fixture-events.jsonl';log.unlink(missing_ok=True)
cfg={"$schema":"https://opencode.ai/config.json","permissions":[{"action":"*","resource":"*","effect":"deny"},{"action":"max-benchmark_*","resource":"*","effect":"allow"},{"action":"max_benchmark_*","resource":"*","effect":"allow"}],"mcp":{"servers":{"max-benchmark":{"type":"local","command":[sys.executable,str(folder/'fixture.py')],"cwd":str(folder),"protocol":"legacy","codemode":False,"timeout":{"startup":10000,"catalog":15000,"execution":60000}}}}}
if provider=="maxos":
    source=json.loads((pathlib.Path.home()/'.ghostpointer/agent/opencode.json').read_text())['provider']['maxos']
    # This is a local Ollama provider only. Do not copy a remote credential.
    opts=source.get('options',{});url=opts.get('baseURL','')
    if not url.startswith(('http://127.0.0.1:','http://localhost:')) or opts.get('apiKey','local')!='local':raise RuntimeError('Unexpected nonlocal provider')
    cfg['provider']={'maxos':source}
(folder/'opencode.json').write_text(json.dumps(cfg))
agent=folder/'.opencode/agents';agent.mkdir(parents=True,exist_ok=True)
(agent/'max-benchmark-worker.md').write_text("""---
description: Isolated simulated computer use benchmark
mode: primary
permissions:
  - action: "*"
    resource: "*"
    effect: deny
  - action: "max-benchmark_*"
    resource: "*"
    effect: allow
  - action: "max_benchmark_*"
    resource: "*"
    effect: allow
---
Only use max-benchmark fixture MCP tools. This is a synthetic browser. Never use real browser, shell, files, desktop, other agents, or connectors. Do not guess coordinates or fabricate a result. Use the screen observation to find the actual page search. Complete the requested task and verify the actual result."""
)
cli=str(pathlib.Path.home()/'.opencode/bin/opencode')
started=time.monotonic()
args=[cli,'run','--standalone','--archived','--agent','max-benchmark-worker','--model',model,'--format','json','--title','Max isolated operator benchmark','In the provided simulated Chrome window, search the web for MAX-4827 using the actual page search box, not browser tab search. Verify the result by reading the results page. Report the verified result ID. Use the fixture tools to perform the task; do not just describe it.']
with (folder/'run.log').open('w') as out:
 try:r=subprocess.run(args,cwd=folder,stdout=out,stderr=subprocess.STDOUT,timeout=150);code=r.returncode
 except subprocess.TimeoutExpired:code=124
events=[json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
done=any(x['ok'] and x['tool']=='ghost_task_get_ocr' and 'Verified result ID: R-9031' in x['detail'] for x in events)
bad=sum(not x['ok'] for x in events)
text=(folder/'run.log').read_text(errors='replace')
err='timeout' if code==124 else 'provider/auth/quota' if re.search(r'quota|free usage limit|provider.free-limit|unauthorized|authentication failed|rate.limit|insufficient.credit|invalid api key',text,re.I) else 'execution error' if code else 'no verified result'
result=dict(model=model,passed=bool(done and code==0 and not bad),verified=done,failed_calls=bad,tool_calls=len(events),elapsed=round(time.monotonic()-started,1),exit=code,reason='verified fixture' if done and code==0 and not bad else err)
(folder/'result.json').write_text(json.dumps(result))
print(json.dumps(result),flush=True)
