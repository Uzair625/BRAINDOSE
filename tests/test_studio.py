import base64, json, os, shutil, subprocess, sys, tempfile, time, unittest, urllib.request
from pathlib import Path
from http.server import ThreadingHTTPServer
import threading
from unittest.mock import patch
from types import SimpleNamespace
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import caption_engine as e
import app as app_module

def cue(start=0,end=1.5,text="Your worth is yours"):
    return {"start":start,"end":end,"text":text,"secondary":"اپنی قدر پہچانیں","words":[]}

class EngineTests(unittest.TestCase):
    def test_timestamps(self):
        self.assertEqual(e.srt_time(3661.234),"01:01:01,234")
        self.assertEqual(e.ass_time(62.31),"0:01:02.31")
    def test_validation(self):
        self.assertEqual(e.validate_cues([cue()],2)[0]["text"],"Your worth is yours")
        with self.assertRaises(ValueError): e.validate_cues([cue(),cue(1,2)],3)
        with self.assertRaises(ValueError): e.validate_style({"font":"Arial,\n[Events]"})
        with self.assertRaises(ValueError): e.validate_style([])
        with self.assertRaises(ValueError): e.validate_style({"size":{}})
        with self.assertRaises(ValueError): e.validate_style({"bold":"false"})
        with self.assertRaises(ValueError): e.validate_cues([cue(float("nan"),2)],3)
    def test_ass_and_srt(self):
        style=e.validate_style({"format":"vertical"})
        a=e.build_ass([cue()],style,(1080,1920))
        self.assertEqual(a.count("Dialogue:"),4)
        self.assertIn("اپنی قدر پہچانیں",a)
        self.assertIn("00:00:00,000 --> 00:00:01,500",e.make_srt([cue()]))
        self.assertIn("00:00:00.000 --> 00:00:01.500",e.make_vtt([cue()]))
        self.assertTrue(e.make_vtt([cue()]).startswith("WEBVTT\n"))
        self.assertNotIn("{\\pos",e.safe_ass("{\\pos(1,2)}"))
    def test_transcribe_adapter(self):
        class FakeModel:
            def __init__(self,*a,**kw): pass
            def transcribe(self,*a,**kw):
                assert kw["word_timestamps"]
                words=[SimpleNamespace(start=0,end=.4,word=" Hello"),SimpleNamespace(start=.5,end=1,word=" world.")]
                return iter([SimpleNamespace(start=0,end=1,text="Hello world.",words=words)]),SimpleNamespace(language="en")
        with patch.dict(sys.modules,{"faster_whisper":SimpleNamespace(WhisperModel=FakeModel)}):
            e.MODELCACHE.clear()
            cues,lang=e.transcribe(Path("example.mp4"),2,"small","auto","cpu",6,lambda *args:None)
            self.assertEqual(cues[0]["text"],"Hello world.")
            self.assertEqual(lang,"en")
            e.MODELCACHE.clear()

    def test_probe_media_metadata(self):
        payload={"streams":[
            {"codec_type":"video","codec_name":"h264","width":1920,"height":1080,
             "avg_frame_rate":"30000/1001","disposition":{"attached_pic":0}},
            {"codec_type":"audio","codec_name":"aac"}],
            "format":{"duration":"12.5"}}
        result=SimpleNamespace(returncode=0,stdout=json.dumps(payload))
        with patch.object(e,"require_ffmpeg"), patch.object(e.subprocess,"run",return_value=result):
            metadata=e.probe(Path("sample.mp4"))
        self.assertEqual(metadata["aspect_ratio"],"16:9")
        self.assertEqual(metadata["fps"],29.97)

    def test_config_endpoint(self):
        with patch.object(app_module,"MAX_UPLOAD",25*1024**2), patch.object(app_module,"MAX_DURATION",900):
            server=ThreadingHTTPServer(("127.0.0.1",0),app_module.Handler)
            thread=threading.Thread(target=server.serve_forever,daemon=True)
            thread.start()
            try:
                url=f"http://127.0.0.1:{server.server_port}/api/config"
                with urllib.request.urlopen(url,timeout=5) as response:
                    config=json.loads(response.read())
                    self.assertEqual(response.headers["X-Content-Type-Options"], "nosniff")
                    self.assertEqual(response.headers["X-Frame-Options"], "DENY")
                    self.assertIn("default-src 'self'", response.headers["Content-Security-Policy"])
                self.assertEqual(config,{"max_upload_bytes":25*1024**2,"max_duration_seconds":900})
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=5)

    def test_extract_text_endpoint_decodes_base64_and_returns_security_headers(self):
        server=ThreadingHTTPServer(("127.0.0.1",0),app_module.Handler)
        thread=threading.Thread(target=server.serve_forever,daemon=True)
        thread.start()
        try:
            payload=json.dumps({"filename":"script.txt","data":base64.b64encode(b"Hello").decode()}).encode()
            request=urllib.request.Request(
                f"http://127.0.0.1:{server.server_port}/api/tts/extract-text",data=payload,
                headers={"Content-Type":"application/json","X-BrainDose-Local":"1"})
            with patch.object(app_module.voice,"extract_text",return_value="Hello"):
                with urllib.request.urlopen(request,timeout=5) as response:
                    result=json.loads(response.read())
                    self.assertEqual(response.headers["X-Content-Type-Options"],"nosniff")
            self.assertEqual(result,{"text":"Hello","characters":5})
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)

    def test_prepare_rejects_video_over_duration_limit(self):
        pid="a"*32
        with tempfile.TemporaryDirectory() as directory:
            folder=Path(directory)/pid
            folder.mkdir()
            (folder/"project.json").write_text(json.dumps({"id":pid,"source":"source.mp4"}),encoding="utf-8")
            with patch.object(app_module,"DATA",Path(directory)), \
                 patch.object(app_module,"MAX_DURATION",5), \
                 patch.object(app_module,"probe",return_value={"duration":10}), \
                 patch.object(app_module,"preview_video") as preview:
                app_module.ACTIVE[pid]={"state":"running"}
                try:
                    app_module.run_job(pid,"prepare",{})
                    self.assertEqual(app_module.ACTIVE[pid]["state"],"error")
                    self.assertIn("duration limit",app_module.ACTIVE[pid]["message"])
                    preview.assert_not_called()
                finally:
                    app_module.ACTIVE.pop(pid,None)

@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"),"FFmpeg required")
class IntegrationTests(unittest.TestCase):
    def test_render_replace_and_mix_voiceover_audio(self):
        with tempfile.TemporaryDirectory() as directory:
            folder=Path(directory)
            source=folder/"sample.mp4"
            voiceover=folder/"voiceover.wav"
            subprocess.run([
                "ffmpeg","-v","error","-f","lavfi","-i","color=c=navy:s=320x480:r=24:d=2",
                "-f","lavfi","-i","sine=frequency=330:duration=2","-c:v","libx264",
                "-pix_fmt","yuv420p","-c:a","aac","-shortest",str(source)
            ],check=True,timeout=30)
            subprocess.run([
                "ffmpeg","-v","error","-f","lavfi","-i","sine=frequency=880:duration=1",
                "-ac","1","-ar","44100","-c:a","pcm_s16le",str(voiceover)
            ],check=True,timeout=30)
            metadata=e.probe(source)
            for mode in ("replace","mix"):
                output=e.render(source,folder,metadata,[cue()],e.validate_style({}),
                                 voiceover_path=voiceover,voiceover_mode=mode,
                                 background_volume=20)
                result=e.probe(output)
                self.assertAlmostEqual(result["duration"],2,delta=.1)
                self.assertEqual(result["audio_codec"],"aac")

    def test_real_render_and_http(self):
        with tempfile.TemporaryDirectory() as directory:
            folder=Path(directory)
            source=folder/"sample.mp4"
            subprocess.run(["ffmpeg","-v","error","-f","lavfi","-i","color=c=navy:s=320x480:r=24:d=2","-f","lavfi","-i","sine=frequency=440:duration=2","-c:v","libx264","-pix_fmt","yuv420p","-c:a","aac","-shortest",str(source)],check=True)
            meta=e.probe(source)
            out=e.render(source,folder,meta,[cue()],e.validate_style({"format":"vertical","font":"DejaVu Sans","secondary_font":"DejaVu Sans"}))
            self.assertEqual(e.probe(out)["height"],1920)
            self.assertEqual(e.probe(out)["width"],1080)
            import socket
            with socket.socket() as sock:
                sock.bind(("127.0.0.1",0)); port=sock.getsockname()[1]
            proc=subprocess.Popen([sys.executable,str(Path(__file__).resolve().parents[1]/"app.py"),"--port",str(port),"--no-browser"],env={**os.environ,"BRAINDOSE_DATA":str(folder/"projects")},stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            base=f"http://127.0.0.1:{port}"
            def http(path,data=None,headers=None):
                req=urllib.request.Request(base+path,data=data,headers=headers or {})
                with urllib.request.urlopen(req,timeout=30) as r: return r.read(),r.status
            def post(path,data):
                return json.loads(http(path,json.dumps(data).encode(),{"Content-Type":"application/json","X-BrainDose-Local":"1"})[0])
            try:
                for _ in range(100):
                    try: http("/"); break
                    except OSError: time.sleep(.05)
                body,status=http("/api/upload",source.read_bytes(),{"X-BrainDose-Local":"1","X-Filename":"sample.mp4","Content-Type":"application/octet-stream"})
                self.assertEqual(status,201)
                pid=json.loads(body)["id"]; route="/api/project/"+pid
                def wait_job():
                    for _ in range(300):
                        item=json.loads(http(route)[0])
                        if item["job"]["state"]!="running": return item
                        time.sleep(.1)
                    self.fail("Job timeout")
                p=wait_job();self.assertEqual(p["job"]["state"],"done",p["job"])
                self.assertEqual(http(route+"/preview",headers={"Range":"bytes=0-63"})[1],206)
                post(route+"/save",{"cues":[cue()],"style":e.DEFAULT_STYLE})
                srt=http(route+"/download/srt")[0].decode("utf-8-sig")
                self.assertIn("Your worth is yours",srt)
                post(route+"/render",{})
                p=wait_job(); self.assertTrue(p["render_ready"],p["job"])
                self.assertGreater(len(http(route+"/download/mp4")[0]),1000)
                post(route+"/delete",{})
                self.assertEqual(json.loads(http("/api/projects")[0]),[])
            finally:
                proc.terminate(); proc.wait(timeout=10)

if __name__=="__main__": unittest.main()
