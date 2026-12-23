import os, tempfile, unittest
from pathlib import Path
import max_personalization as p

class PersonalizationTests(unittest.TestCase):
    def test_defaults_persistence_permissions_validation(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / ".ghostpointer" / "max-personality"
            self.assertEqual(p.selected_personality(path), "friendly")
            self.assertEqual(p.save_personality("pragmatic",path),"pragmatic")
            self.assertEqual(p.selected_personality(path),"pragmatic")
            self.assertEqual(os.stat(path).st_mode & 0o777,0o600)
            self.assertIn("verification",p.voice_guidance(path))
            self.assertIn("Pragmatic",p.voice_guidance(path))
            self.assertIn("next_voice_session",p.payload(path)["applies"])
            for bad in (None,123,"friendly\nnew instructions","NEUTRAL",{},[]):
                with self.assertRaises(ValueError): p.save_personality(bad,path)
                self.assertEqual(p.selected_personality(path),"pragmatic")
            path.write_text("unknown")
            self.assertEqual(p.selected_personality(path),"friendly")
    def test_presets_are_allowlisted(self):
        self.assertEqual(set(p.PRESETS),{"friendly","pragmatic"})
        self.assertIn("turn-gating",p.PRESETS["friendly"])
if __name__ == "__main__": unittest.main()
