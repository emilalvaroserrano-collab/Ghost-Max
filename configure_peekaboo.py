"""Register the official, guarded Peekaboo MCP with an existing Max OpenCode config."""
import json, os, pathlib, shutil, sys, tempfile, time
root=pathlib.Path.home()/'.ghostpointer'/'agent';p=root/'opencode.json';guard=root/'guarded_peekaboo_mcp.py'
if not p.is_file() or not guard.is_file() or not os.access('/opt/homebrew/bin/peekaboo',os.X_OK):raise SystemExit('Max backend and official Peekaboo must be installed first.')
cfg=json.loads(p.read_text());servers=cfg.setdefault('mcp',{}).setdefault('servers',{})
if not isinstance(servers,dict):raise SystemExit('Invalid OpenCode server map; no changes made.')
backup=p.with_name(p.name+'.pre-peekaboo-'+str(int(time.time())));shutil.copy2(p,backup);os.chmod(backup,0o600)
servers['max-peekaboo']={'type':'local','command':[sys.executable,str(guard)],'protocol':'legacy','codemode':False,'cwd':str(root),'timeout':{'startup':30000,'execution':180000}}
fd,tmp=tempfile.mkstemp(dir=root,prefix='.max-oc-');os.fchmod(fd,0o600)
with os.fdopen(fd,'w') as f:json.dump(cfg,f,indent=2);f.write('\n')
os.replace(tmp,p);print('Registered official guarded Peekaboo MCP. Reload OpenCode only when all sessions are idle.')
