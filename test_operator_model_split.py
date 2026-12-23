import os,tempfile,unittest
from unittest import mock
D=tempfile.mkdtemp(prefix='max-split-test-');os.environ['GHOST_DATA_DIR']=D;os.environ['GHOST_DESKTOP_LOCK']=D+'/desktop.lock'
import server
CAT={'data':[{'providerID':'one','modelID':'a','name':'A','tools':True,'vision':True,'variants':['high']},{'providerID':'two','modelID':'b','name':'B','tools':True,'vision':False,'variants':[]},{'providerID':'two','modelID':'text','tools':False}], 'recommended':{'providerID':'one','id':'a'}}
class Fake:
 def __init__(self):self.calls=[];self.count=0
 def __call__(self,method,path,body=None,timeout=120):
  self.calls.append((method,path,body))
  if path=='/api/session':self.count+=1;return {'data':{'id':'s%d'%self.count}}
  return {'data':{}}
class TestOperatorModel(unittest.TestCase):
 def test_model_selection_and_pinned_jobs(self):
  with tempfile.TemporaryDirectory() as ws:
   p=server.OperatorModelPreference(ws+'/model.json',lambda:CAT);f=Fake();w=server.CodingWorker(allowed_workspace=ws,oc_request_fn=f,get_messages=lambda _:[],poll_s=.02,timeout_s=4,model_preference=p)
   self.assertEqual(p.selected(),{'providerID':'one','id':'a'})
   self.assertEqual(p.select({'providerID':'one','id':'a','variant':'high'})['variant'],'high')
   first=w.submit(ws,'first harmless lookup');self.assertEqual(first['model']['id'],'a')
   p.select({'providerID':'two','id':'b'}); second=w.submit(ws,'second harmless lookup');self.assertEqual(second['model']['id'],'b')
   self.assertEqual(w.status(first['id'])['task']['model']['id'],'a')
   self.assertEqual([c[2]['model']['id'] for c in f.calls if c[1]=='/api/session'],['a','b'])
   self.assertEqual(server.OperatorModelPreference(ws+'/model.json',lambda:CAT).selected()['id'],'b')
   for bad in ({'providerID':'two','id':'text'},{'providerID':'no','id':'bad'},{'providerID':'one','id':'a','variant':'unknown'}):
    with self.assertRaises(server.CodingError): p.select(bad)
   with self.assertRaises(server.CodingError):w.submit(ws,'busy',session_id=first['session_id'])
   w.cancel('all')
 def test_voice_model_not_touched(self):
  with tempfile.TemporaryDirectory() as ws:
   p=server.OperatorModelPreference(ws+'/model.json',lambda:CAT)
   with mock.patch.object(server.gemini_live,'save_model',side_effect=AssertionError('voice changed')),mock.patch.object(server.gemini_live,'save_voice',side_effect=AssertionError('voice changed')):
    p.select({'providerID':'two','id':'b'});self.assertEqual(p.selected()['id'],'b')
 def test_provider_failures_are_explicit_and_do_not_claim_quota_for_other_errors(self):
  model={'providerID':'two','id':'b','variant':'high'}
  for failure in ({"message":"insufficient_quota"},{"statusCode":429},{"statusCode":402}):
   result=server.operator_model_failure(model,failure)
   self.assertIn("two/b (high)",result)
   self.assertIn("quota",result)
   self.assertIn("No fallback",result)
  self.assertIn("authenticate",server.operator_model_failure(model,{"statusCode":401}))
  self.assertIsNone(server.operator_model_failure(model,{"message":"Computer input timed out"}))
if __name__=='__main__':unittest.main()
