import sys,os,tempfile,time,struct,zlib
from pathlib import Path
from unittest.mock import patch
import mcp_ghost as m,peekaboo_bridge as pb,control_hold
with tempfile.TemporaryDirectory(prefix='max-guard-test-') as td:
 root=Path(td);(root/'Desktop'/'MAX-Benchmark').mkdir(parents=True)
 calls=[];w={'app':'Finder','title':'Desktop','x':100,'y':100,'w':700,'h':500}
 def wins(app='',all_layers=False):return ({'frontmost':'Finder'},[w])
 def fake(name,args,source='agent'):calls.append((name,args.copy()));return {'ok':True}
 with patch.object(pb,'WORKDIR',root/'leases'),patch.object(m,'HOME',str(root)),patch.object(m,'safety_state',return_value={'stopped':False}),patch.object(control_hold,'held',return_value=False),patch.object(m,'windows_data',side_effect=wins),patch.object(m,'run_tool',side_effect=fake):
  job=pb.create_lease(1800);pb.update(job,{'objective':'Open Finder Desktop, create folder named MAX-Benchmark, save screenshot as Execution-Proof.png'})
  m._ghost_task('get_ocr',{'job':job})
  assert calls[-1][1]['region']==[100.,100.,700.,500.]
  try:m._ghost_task('click',{'job':job,'app':'Finder','x':900,'y':400});raise AssertionError('outside accepted')
  except m.ToolError:pass
  m._ghost_task('click',{'job':job,'app':'Finder','x':150,'y':130})
  try:m._ghost_task('click',{'job':job,'app':'Finder','x':150,'y':130});raise AssertionError('stale accepted')
  except m.ToolError:pass
  m._ghost_task('get_ocr',{'job':job})
  m._ghost_task('click_text',{'job':job,'app':'Finder','text':'Desktop'})
  assert calls[-1][1]['region']==[100.,100.,700.,500.]
  m._ghost_task('get_ocr',{'job':job})
  # Test actual exclusive PNG write through synthetic captured image, not user screenshot.
  def chunk(typ,data):return struct.pack('>I',len(data))+typ+data+struct.pack('>I',zlib.crc32(typ+data)&0xffffffff)
  png=b'\x89PNG\r\n\x1a\n'+chunk(b'IHDR',struct.pack('>IIBBBBB',1,1,8,2,0,0,0))+chunk(b'IDAT',zlib.compress(b'\x00\x00\x00\x00'))+chunk(b'IEND',b'')
  def daemon(req,timeout=60):Path(req['path']).write_bytes(png);return {'ok':True,'path':req['path']}
  with patch.object(m,'daemon',side_effect=daemon):
   d=m._ghost_save_screenshot({'job':job,'app':'Finder','path':'~/Desktop/MAX-Benchmark/Execution-Proof.png'});assert d['verified']
   try:m._ghost_save_screenshot({'job':job,'app':'Finder','path':'~/Desktop/MAX-Benchmark/Execution-Proof.png'});raise AssertionError('overwrite allowed')
   except m.ToolError:pass
  # No actual Finder windows: open target Desktop rather than OCR the other app.
  count=[0]
  def empty_then_window(app='',all_layers=False):
   count[0]+=1;return {'frontmost':'Finder'},([] if count[0]==1 else [w])
  with patch.object(m,'windows_data',side_effect=empty_then_window):
   m._ghost_task('open_app',{'job':job,'app':'Finder'})
   assert calls[-1][1]['target']=='~/Desktop'
print('PASS crop OCR, reject outside/stale clicks, scope text click, proof file verified/no-overwrite, Finder Desktop window recovery')

