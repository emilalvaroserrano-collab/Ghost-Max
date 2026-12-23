import tempfile, unittest
from pathlib import Path
from unittest.mock import patch
import peekaboo_bridge as pb

class TestLease(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.p=patch.object(pb,"WORKDIR",Path(self.tmp.name))
        self.p.start()
        self.key=pb.create_lease()
        self.elem={"id":"elem_44","ax_role":"AXRadioButton","role_description":"tab","role":"checkbox","label":"YouTube – Audio playing","title":"YouTube","bounds":{"x":20,"y":30,"width":100,"height":12},"is_actionable":True,"is_selected":False,"is_enabled":True}
    def tearDown(self):
        self.p.stop();self.tmp.cleanup()
    def fake(self,op,**kw):
        if op=="windows": return {"data":{"windows":[{"window_id":7}]}}
        return {"data":{"application_name":"Google Chrome","mutation_targeting_available":True,"snapshot_id":"ps1_example","ui_elements":[self.elem]}}
    def test_find_and_click_revalidates(self):
        with patch.object(pb,"observe",side_effect=self.fake),patch.object(pb,"_socket_call",return_value={"success":True}) as click:
            found=pb.find(self.key,"Google Chrome","YouTube")
            self.assertEqual(found["count"],1)
            result=pb.click(self.key,found["matches"][0]["target"],lambda:None)
            self.assertTrue(result["ok"])
            click.assert_called_once_with("click",job=self.key,window_id="7",snapshot_id="ps1_example",element_id="elem_44")
            with self.assertRaises(RuntimeError): pb.click(self.key,found["matches"][0]["target"],lambda:None)
    def test_stale_and_cancel(self):
        with patch.object(pb,"observe",side_effect=self.fake),patch.object(pb,"_socket_call") as click:
            tok=pb.find(self.key,"Google Chrome","YouTube")["matches"][0]["target"]
            self.elem["bounds"]["x"]+=10
            with self.assertRaises(RuntimeError): pb.click(self.key,tok,lambda:None)
            pb.revoke(self.key)
            with self.assertRaises(RuntimeError): pb.find(self.key,"Google Chrome","YouTube")
            click.assert_not_called()
    def test_no_mutation_fallback_and_stop(self):
        with patch.object(pb,"observe",side_effect=self.fake),patch.object(pb,"_socket_call",side_effect=FileNotFoundError("no helper")) as click:
            tok=pb.find(self.key,"Google Chrome","YouTube")["matches"][0]["target"]
            with self.assertRaises(RuntimeError): pb.click(self.key,tok,lambda: (_ for _ in ()).throw(RuntimeError("stop")))
            click.assert_not_called()
            with self.assertRaises(FileNotFoundError): pb.click(self.key,tok,lambda:None)
            click.assert_called_once()

if __name__=="__main__": unittest.main()
