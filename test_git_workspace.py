import tempfile, unittest, subprocess
from pathlib import Path
from git_workspace import GitWorkspace,GitWorkspaceError
class TestGitWorkspace(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name).resolve()
  self.git("init","-q");self.git("config","user.name","Test");self.git("config","user.email","test@example.invalid")
  (self.root/"readme.md").write_text("one\n");self.git("add","readme.md");self.git("commit","-qm","Initial")
  self.g=GitWorkspace(lambda p:self.root if p=="valid" else None)
 def tearDown(self):self.tmp.cleanup()
 def git(self,*args):return subprocess.check_output(["git","-C",str(self.root),*args],stderr=subprocess.STDOUT)
 def test_diff_stage_unstage_commit(self):
  (self.root/"readme.md").write_text("two\n")
  self.assertIn("+two",self.g.diff("valid","readme.md")["diff"])
  self.g.action("valid",{"action":"stage","paths":["readme.md"]})
  self.assertIn("+two",self.g.diff("valid","readme.md",True)["diff"])
  self.g.action("valid",{"action":"unstage","path":"readme.md"})
  self.assertFalse(self.g.status("valid")["files"][0]["staged"])
  self.g.action("valid",{"action":"stage","path":"readme.md"})
  with self.assertRaises(GitWorkspaceError):self.g.action("valid",{"action":"commit","message":"Change"})
  self.assertTrue(self.g.action("valid",{"action":"commit","message":"Change","confirmed":True})["clean"])
 def test_untracked_path_scope(self):
  (self.root/"new.txt").write_text("hello\n")
  self.assertIn("+hello",self.g.diff("valid","new.txt")["diff"])
  for path in ("../etc/passwd",".git/config","/etc/passwd",":(glob)**","-x","*"):
   with self.assertRaises(GitWorkspaceError):
    self.g.action("valid",{"action":"stage","path":path})
  with self.assertRaises(GitWorkspaceError):self.g.status("invalid")
 def test_worktrees(self):
  w=self.g.action("valid",{"action":"worktree-create","name":"feature","confirmed":True})["worktrees"]
  self.assertEqual(len(w),2)
  self.assertEqual(self.g.status("valid","feature")["branch"],"feature")
  self.assertTrue(self.g.status("valid")["clean"])
  path=Path(next(x["path"] for x in w if x["managed"]))
  (path/"scratch").write_text("preserve")
  with self.assertRaises(GitWorkspaceError):self.g.action("valid",{"action":"worktree-remove","name":"feature","confirmed":True})
  (path/"scratch").unlink()
  (path/"tmp").write_text("ignore");(path/".gitignore").write_text("tmp\n")
  with self.assertRaises(GitWorkspaceError):self.g.action("valid",{"action":"worktree-remove","name":"feature","confirmed":True})
  (path/"tmp").unlink();(path/".gitignore").unlink()
  self.assertEqual(len(self.g.action("valid",{"action":"worktree-remove","name":"feature","confirmed":True})["worktrees"]),1)
 def test_push_validation(self):
  self.git("remote","add","origin","file:///tmp/should-not-push")
  branch=self.g.status("valid")["branch"]
  with self.assertRaises(GitWorkspaceError):self.g.action("valid",{"action":"push","remote":"origin","branch":branch,"confirmed":True})
  with self.assertRaises(GitWorkspaceError):self.g.action("valid",{"action":"push","remote":"origin","branch":branch})
if __name__=="__main__":unittest.main()
