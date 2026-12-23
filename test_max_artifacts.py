import os, pathlib, tempfile, unittest
from max_artifacts import MaxArtifacts, ArtifactError

class Tests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        p=pathlib.Path(self.tmp.name).resolve()
        self.a=p/"alpha";self.b=p/"beta";self.a.mkdir();self.b.mkdir()
        (self.a/"README.md").write_text("First\n✨ hello\n")
        (self.b/"README.md").write_text("other project")
        (self.a/"nested").mkdir();(self.a/"nested"/"code.py").write_text("print('hello')\n")
        self.service=MaxArtifacts({"a":self.a,"b":self.b}.get,p/"private-store")
    def tearDown(self): self.tmp.cleanup()
    def test_diff_save_stale(self):
        f=self.service.file("a","README.md")
        draft="Second\n✨ hello\n"
        self.assertIn("-First",self.service.diff("a","README.md",f["revision"],draft)["diff"])
        result=self.service.save("a","README.md",f["revision"],draft)
        self.assertEqual(result["text"],draft)
        self.assertEqual((self.b/"README.md").read_text(),"other project")
        with self.assertRaises(ArtifactError):self.service.save("a","README.md",f["revision"],"oops")
    def test_paths(self):
        (self.a/".env").write_text("SECRET=hidden")
        (self.a/"credentials.json").write_text("{}")
        (self.a/"nested"/"escape.md").symlink_to(self.b/"README.md")
        (self.a/"link_dir").symlink_to(self.b,target_is_directory=True)
        os.link(self.b/"README.md",self.a/"hardlink.md")
        (self.a/"fake.md").write_bytes(b"\x00binary")
        (self.a/"private.md").write_text("-----BEGIN PRIVATE KEY-----")
        for path in ("../beta/README.md",".env","credentials.json","nested/escape.md","link_dir/README.md","hardlink.md","fake.md","private.md","/etc/passwd","nested//code.py"):
            with self.subTest(path=path), self.assertRaises(ArtifactError):self.service.file("a",path)
        files={f["path"] for f in self.service.files("a")["files"]}
        self.assertNotIn("nested/escape.md",files);self.assertNotIn("credentials.json",files)
        with self.assertRaises(ArtifactError):self.service.file("unregistered","README.md")
    def test_annotations(self):
        f=self.service.file("a","README.md")
        start=f["text"].index("✨")
        a=self.service.annotate("a","README.md",f["revision"],start,start+1,"✨","Review symbol")
        self.assertEqual(a["quote"],"✨")
        self.assertEqual(len(self.service.file("a","README.md")["annotations"]),1)
        self.assertEqual(self.service.file("b","README.md")["annotations"],[])
        r=self.service.save("a","README.md",f["revision"],"changed")
        self.assertTrue(r["annotations"][0]["stale"])
        self.assertTrue(self.service.remove_annotation("a",a["id"])["removed"])
    def test_artifacts(self):
        a=self.service.create("a","snapshot.md",source_path="README.md")
        self.assertIn("First",self.service.artifact("a",a["id"])["text"])
        self.assertEqual(self.service.artifacts("b")["artifacts"],[])
        with self.assertRaises(ArtifactError):self.service.artifact("b",a["id"])
        with self.assertRaises(ArtifactError):self.service.create("a","../../unsafe.txt","bad")
        self.assertTrue(self.service.remove("a",a["id"])["removed"])
    def test_no_new_project_file(self):
        with self.assertRaises(ArtifactError):self.service.save("a","created.py","0"*64,"print(1)")
        self.assertFalse((self.a/"created.py").exists())
    def test_dispatch(self):
        f=self.service.get("/api/artifacts/editor/file",{"project_id":["a"],"path":["README.md"]})
        self.assertIn("First",f["text"])
        d=self.service.post("/api/artifacts/editor/diff",{"project_id":"a","path":"README.md","revision":f["revision"],"text":"edited"})
        self.assertTrue(d["changed"])

if __name__=="__main__": unittest.main()
