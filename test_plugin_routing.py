import tempfile,unittest
from pathlib import Path
import plugin_routing as p

class TestPluginRouting(unittest.TestCase):
    def test_scope_and_evidence(self):
        with tempfile.TemporaryDirectory() as td:
            self.assertTrue(p.ensure_agents(td,['todoist','openai-docs']))
            self.assertFalse(p.ensure_agents(td,['todoist','openai-docs']))
            a=(Path(td)/'.opencode/agents/max-plugin-todoist.md').read_text()
            self.assertIn('action: "max-todoist_*"',a)
            self.assertNotIn('max-openai-docs_',a)
            self.assertIn('effect: deny',a)
            def tool(name,status):return {'type':'tool','name':name,'state':{'status':status}}
            m=[{'content':[tool('max-todoist_find_tasks','completed'),tool('max-todoist_create_task','failed'),tool('shell','completed'),tool('max-openai-docs_search_openai_docs','completed')]}]
            self.assertEqual(p.verified_calls('todoist',m),[{'tool':'max-todoist_find_tasks','status':'completed'}])
            self.assertEqual(p.verified_calls('todoist',[{'content':[{'type':'text','text':'done'}]}]),[])
            with self.assertRaises(ValueError):p.agent_name('../bad')
if __name__=='__main__':unittest.main()
