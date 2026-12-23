"""Only explicit, scoped operator milestone reports are sent to local Ergo TTS."""
import hashlib
import io
import json
import re
import threading
import time
import urllib.request
import uuid
import wave
from collections import OrderedDict

ERGO_BASE = "http://127.0.0.1:7453"
MAX_TEXT = 180
MAX_AUDIO_BYTES = 4 * 1024 * 1024
REPORT_TTL = 180
SECRETS = re.compile(r"(?i)(?:api[_ -]?key|password|token|client[_ -]?secret|bearer\s|https?://\S+@|\bsk-[\w-]{10,})")
STEP = re.compile(r"^[A-Za-z0-9_. -]{1,24}$")

def parse(text):
    for line in str(text or "").splitlines():
        if not line.startswith("MAX_REPORT: "): continue
        try: obj=json.loads(line.removeprefix("MAX_REPORT: "))
        except (ValueError,TypeError):continue
        if not isinstance(obj,dict) or set(obj)!={"step","status","say"}:continue
        step,status,say=obj["step"],obj["status"],obj["say"]
        if not isinstance(step,str) or not STEP.fullmatch(step):continue
        if status not in ("completed","blocked","failed") or not isinstance(say,str):continue
        say=" ".join(say.split())
        if not say or len(say)>MAX_TEXT or SECRETS.search(say):continue
        yield {"step":step,"status":status,"say":say}

class Reports:
    def __init__(self):
        self.lock=threading.RLock()
        self.synthesis=threading.Lock()
        self.rows=OrderedDict()
        self.audio=OrderedDict()
        self.seen=OrderedDict()
    def add(self,session,report):
        key=(session,report["step"],report["status"])
        with self.lock:
            if key in self.seen:return
            self.seen[key]=True
            while len(self.seen)>2048:self.seen.popitem(last=False)
            ident=uuid.uuid4().hex
            self.rows[ident]={"id":ident,"status":report["status"],"say":report["say"],"at":time.time()}
            while len(self.rows)>100:
                old,_=self.rows.popitem(last=False);self.audio.pop(old,None)
    def feed(self):
        with self.lock:return [dict(v) for v in self.rows.values() if time.time()-v["at"]<=REPORT_TTL]
    def speak(self,ident):
        with self.lock:
            row=self.rows.get(ident)
            if not row or time.time()-row["at"]>REPORT_TTL:raise KeyError("Unknown or expired operator report")
            if ident in self.audio:return self.audio[ident]
        with self.synthesis:
            with self.lock:
                if ident in self.audio:return self.audio[ident]
            req=urllib.request.Request(ERGO_BASE+"/v2/speakers",headers={"Accept":"application/json"})
            with urllib.request.urlopen(req,timeout=3) as response:voices=json.load(response)["speakers"]
            default=next((v for v in voices if v.get("label")=="AmericanMale"),None)
            if default is None:raise RuntimeError("Ergo default voice unavailable")
            payload=json.dumps({"model":"ergo-v3","input":row["say"],"voice":default["id"],"response_format":"wav"}).encode()
            req=urllib.request.Request(ERGO_BASE+"/v1/audio/speech",data=payload,headers={"Content-Type":"application/json"},method="POST")
            with urllib.request.urlopen(req,timeout=25) as response:raw=response.read(MAX_AUDIO_BYTES+1)
            if len(raw)>MAX_AUDIO_BYTES:raise RuntimeError("Operator speech exceeded the audio limit")
            with wave.open(io.BytesIO(raw)) as wav:
                if wav.getnframes()<1 or wav.getnchannels() not in (1,2):raise RuntimeError("Invalid Ergo speech")
            with self.lock:
                self.audio[ident]=raw
                while len(self.audio)>12:self.audio.popitem(last=False)
            return raw
REPORTS=Reports()
