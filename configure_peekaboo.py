"""Keep optional Peekaboo disabled for the Ghost Max operator build."""
import json, os, pathlib, shutil, sys, tempfile, time
root=pathlib.Path.home()/'.ghostpointer'/'agent';p=root/'opencode.json';guard=root/'guarded_peekaboo_mcp.py'
if not p.is_file():raise SystemExit('Install the Max backend first.')
cfg=json.loads(p.read_text());servers=cfg.setdefault('mcp',{}).setdefault('servers',{})
if not isinstance(servers,dict):raise SystemExit('Invalid OpenCode server map; no changes made.')
backup=p.with_name(p.name+'.pre-peekaboo-'+str(int(time.time())));shutil.copy2(p,backup);os.chmod(backup,0o600)
if 'max-peekaboo' in servers:servers['max-peekaboo']['disabled']=True
if 'ghost-pointer' not in servers:raise SystemExit('Ghost-pointer MCP must be configured first.')
fd,tmp=tempfile.mkstemp(dir=root,prefix='.max-oc-');os.fchmod(fd,0o600)
with os.fdopen(fd,'w') as f:json.dump(cfg,f,indent=2);f.write('\n')
os.replace(tmp,p);print('Ghost Max operator selected; optional Peekaboo disabled. Reload OpenCode only when all sessions are idle.')
