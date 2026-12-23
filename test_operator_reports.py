import unittest
import io, wave, json
from unittest.mock import patch
import operator_reports as r

class ReportsTest(unittest.TestCase):
    def test_strict_format_and_privacy(self):
        text='MAX_REPORT: {"step":"1","status":"completed","say":"Folder verified."}'
        self.assertEqual(list(r.parse(text))[0]["say"],"Folder verified.")
        self.assertEqual(list(r.parse('MAX_REPORT: {"step":"1","status":"completed","say":"API key test"}')),[])
        self.assertEqual(list(r.parse('MAX_REPORT: {"step":"1","status":"completed","say":"unterminated')),[])
        self.assertEqual(list(r.parse('not a report '+text)),[])
    def test_scope_dedup_and_audio_limit(self):
        reports=r.Reports()
        record={"step":"1","status":"completed","say":"Folder verified."}
        reports.add("s1",record);reports.add("s1",record);reports.add("s2",record)
        self.assertEqual(len(reports.feed()),2)
        ident=reports.feed()[0]["id"]
        buf=io.BytesIO()
        with wave.open(buf,"wb") as w:w.setnchannels(1);w.setsampwidth(2);w.setframerate(44100);w.writeframes(b"\x00\x00"*10)
        voices=io.BytesIO(json.dumps({"speakers":[{"id":"test","label":"AmericanMale"}]}).encode())
        audio=io.BytesIO(buf.getvalue())
        with patch.object(r.urllib.request,"urlopen",side_effect=[voices,audio]) as req:
            self.assertEqual(reports.speak(ident),buf.getvalue())
            self.assertEqual(reports.speak(ident),buf.getvalue())
            self.assertEqual(req.call_count,2)
        with self.assertRaises(KeyError):reports.speak("unknown")

if __name__=="__main__":unittest.main()
