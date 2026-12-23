import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import visible_terminal as v

class VisibleTerminalTests(unittest.TestCase):
    def test_real_session_without_duplicate_prompt_or_focus_steal(self):
        with tempfile.TemporaryDirectory() as td:
            p=Path(td);work=p/"workspace with spaces";work.mkdir()
            cli=p/"opencode";cli.touch()
            for bad in ("x;touch bad","../abc",""):
                with self.assertRaises(ValueError):
                    v.terminal_command(str(work),bad,str(cli))
            with patch.dict(v.os.environ,{"MAX_VISIBLE_TERMINAL":"1"}),patch.object(v,"_RECENT",{}),patch.object(v,"_already_visible",return_value=False),patch("control_hold.held",return_value=False),patch("control_hold.foreground_active",return_value=True),patch.object(v.subprocess,"run",return_value=subprocess.CompletedProcess([],0,"","")) as launch:
                result=v.show_session(str(work),"ses_fixture",front=True,binary=str(cli),root=p/"launch")
                self.assertTrue(result["ok"])
                self.assertFalse(result["foreground"])
                args=launch.call_args.args[0]
                self.assertIn("-g",args)
                script=Path(args[-1]).read_text()
                self.assertIn("mini --session ses_fixture --replay",script)
                self.assertNotIn("--prompt",script)
                self.assertEqual(v.show_session(str(work),"ses_fixture",binary=str(cli),root=p/"launch")["state"],"attached")
                self.assertEqual(launch.call_count,1)

    def test_full_tui_attaches_the_exact_session(self):
        with tempfile.TemporaryDirectory() as td:
            cli=Path(td)/"opencode";cli.touch()
            cmd=v.terminal_command(td,"ses_123",str(cli),full_tui=True)
            self.assertIn("opencode --session ses_123",cmd)
            self.assertIn("ses_123",cmd)
            self.assertNotIn("--prompt",cmd)
            self.assertNotIn("OPENCODE_SERVER_PASSWORD",cmd)
            self.assertNotIn(" mini ",cmd)

if __name__=="__main__":unittest.main()
