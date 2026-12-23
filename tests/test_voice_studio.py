import json
import shutil
import sqlite3
import subprocess
import tempfile
import time
import threading
import urllib.error
import urllib.request
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import app
import voice_studio as voice
from http.server import ThreadingHTTPServer


VOICE_FIXTURES = [
    {"id":"en-US-TestNeural","name":"English Test","language":"en","locale":"en-US","gender":"Female","provider":"edge"},
    {"id":"ur-PK-TestNeural","name":"Urdu Test","language":"ur","locale":"ur-PK","gender":"Female","provider":"edge"},
    {"id":"ps-AF-TestNeural","name":"Pashto Test","language":"ps","locale":"ps-AF","gender":"Female","provider":"edge"},
]


class LanguageAndImportTests(unittest.TestCase):
    def test_detects_english_urdu_and_pashto_samples(self):
        samples = {
            "en":"This is a clear English script about the human mind and emotions.",
            "ur":"یہ ایک اردو جملہ ہے جو ذہن اور جذبات کے بارے میں ہے۔",
            "ps":"دا د پښتو یوه جمله ده چې د انسان د ذهن او احساساتو په اړه ده.",
        }
        for expected, text in samples.items():
            with self.subTest(language=expected):
                result=voice.detect_language(text)
                self.assertEqual(result["language"],expected)
                self.assertGreaterEqual(result["confidence"],.55)

    def test_manual_language_override_does_not_change_text(self):
        text="This English text is intentionally marked as Urdu by the user."
        result=voice.detect_language(text,"ur")
        self.assertEqual(result["language"],"ur")
        self.assertEqual(result["source"],"manual")
        self.assertEqual(text,"This English text is intentionally marked as Urdu by the user.")

    def test_empty_and_unknown_script(self):
        with self.assertRaisesRegex(ValueError,"Enter text"):
            voice.detect_language("  ")
        with self.assertRaises(ValueError):
            voice.detect_language("hello","unsupported")

    def test_imports_srt_vtt_and_docx_without_timestamps(self):
        srt=b"1\r\n00:00:00,000 --> 00:00:01,000\r\nHello world\r\n\r\n2\r\n00:00:01,000 --> 00:00:02,000\r\nSecond line\r\n"
        self.assertEqual(voice.extract_text("subs.srt",srt),"Hello world\nSecond line")
        vtt=b"WEBVTT\n\n00:01.000 --> 00:02.500\n<c.green>Hello there</c>\n"
        self.assertEqual(voice.extract_text("subs.vtt",vtt),"Hello there")
        stream=__import__("io").BytesIO()
        with __import__("zipfile").ZipFile(stream,"w") as archive:
            archive.writestr("word/document.xml",
                '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                '<w:body><w:p><w:r><w:t>DOCX words</w:t></w:r></w:p></w:body></w:document>')
        self.assertEqual(voice.extract_text("script.docx",stream.getvalue()),"DOCX words")

    def test_ocr_reports_missing_tesseract_instead_of_failing_silently(self):
        with patch.object(voice.shutil,"which",return_value=None):
            with self.assertRaisesRegex(RuntimeError,"Install Tesseract OCR"):
                voice.ocr_image("image.png",b"image bytes","en")

    def test_unsupported_voice_and_empty_generation_are_rejected(self):
        with self.assertRaisesRegex(ValueError,"Enter a script"):
            voice.validate_generation({"text":" ","language":"en","voice":"en-US-TestNeural"},VOICE_FIXTURES)
        with self.assertRaisesRegex(ValueError,"does not support"):
            voice.validate_generation({"text":"hello","language":"ps","voice":"ur-PK-TestNeural"},VOICE_FIXTURES)

    def test_segments_preserve_long_script_order_and_pauses(self):
        text="First sentence. Second sentence!\n\nThird paragraph."
        segments=voice.split_script(text,sentence_pause=.2,paragraph_pause=.6)
        self.assertEqual(" ".join(part for part,_ in segments),
                         "First sentence. Second sentence! Third paragraph.")
        self.assertEqual(segments[0][1],.2)
        self.assertEqual(segments[1][1],.6)
        self.assertEqual(segments[2][1],0)
        long_text=" ".join("word"+str(index) for index in range(1200))
        chunks=voice.split_script(long_text)
        self.assertGreater(len(chunks),1)
        self.assertEqual(" ".join(part for part,_ in chunks),long_text)

    def test_generation_validation_supports_custom_shorts_target(self):
        payload=voice.validate_generation({
            "text":"A short script.","language":"en","voice":"en-US-TestNeural",
            "target_duration":23,"format":"wav","preset":"calm",
        },VOICE_FIXTURES)
        self.assertEqual(payload["target_duration"],23)
        self.assertEqual(payload["format"],"wav")
        self.assertEqual(payload["settings"],{"rate":-8,"pitch":0,"volume":0})


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"),"FFmpeg required")
class AudioTests(unittest.TestCase):
    def test_audio_generation_merges_segments_and_exports_mp3_and_wav(self):
        def fake_provider(text,voice_name,settings,destination):
            subprocess.run([
                "ffmpeg","-v","error","-f","lavfi","-i","sine=frequency=440:duration=0.35",
                "-ac","1","-ar","24000","-c:a","libmp3lame","-b:a","48k",str(destination)
            ],check=True,timeout=30)
        with tempfile.TemporaryDirectory() as temp:
            directory=Path(temp)
            result=None
            with patch.object(voice,"_edge_save",side_effect=fake_provider):
                result=voice.generate_audio("First sentence. Second sentence!","en-US-TestNeural",
                    "en",{"rate":0,"pitch":0,"volume":0},directory,
                    sentence_pause=.2,paragraph_pause=.4,normalize=True,trim_silence=True,
                    sample_rate=48000,mp3_bitrate=256)
            self.assertTrue(result["mp3"].is_file())
            self.assertTrue(result["wav"].is_file())
            self.assertEqual(result["segments"],2)
            self.assertGreater(result["duration"],.8)
            metadata=subprocess.run([
                "ffprobe","-v","error","-select_streams","a:0","-show_entries",
                "stream=sample_rate,channels,bits_per_sample,codec_name","-of","json",str(result["wav"])
            ],check=True,capture_output=True,text=True,timeout=20)
            stream=json.loads(metadata.stdout)["streams"][0]
            self.assertEqual(stream["sample_rate"],"48000")
            self.assertEqual(stream["channels"],1)
            self.assertEqual(stream["bits_per_sample"],16)

    def test_provider_failure_is_persisted_and_reported(self):
        with tempfile.TemporaryDirectory() as temp:
            data_dir=Path(temp)
            db_path=voice.init_history(data_dir)
            project_id=uuid.uuid4().hex
            payload={"text":"Hello","voice":"en-US-TestNeural","language":"en",
                     "settings":{"rate":0,"pitch":0,"volume":0},"sentence_pause":.1,
                     "paragraph_pause":.2,"normalize":False,"trim_silence":False,
                     "sample_rate":44100,"mp3_bitrate":192}
            voice.create_record(db_path,project_id,"Failure test","","Hello","en","edge",
                                payload["voice"],payload["settings"],"mp3")
            with patch.object(voice,"generate_audio",side_effect=RuntimeError("provider unavailable")):
                app.run_voice_job(project_id,payload,data_dir)
            record=voice.get_record(db_path,project_id)
            self.assertEqual(record["status"],"error")
            self.assertIn("provider unavailable",record["message"])

    def test_batch_generation_records_each_language_and_exports_zip(self):
        with tempfile.TemporaryDirectory() as temp:
            data_dir=Path(temp)
            db_path=voice.init_history(data_dir)
            batch_id=uuid.uuid4().hex
            voice.create_record(db_path,batch_id,"Demo batch","002","{}","batch","edge","",
                                {"preset":"professional"},"mp3")
            def fake_generate(text,voice_name,language,settings,directory,*args,**kwargs):
                directory.mkdir(parents=True,exist_ok=True)
                mp3=directory/"voiceover.mp3"; wav=directory/"voiceover.wav"
                mp3.write_bytes(b"mp3 audio bytes "*20);wav.write_bytes(b"wav audio bytes "*20)
                return {"mp3":mp3,"wav":wav,"duration":2.5}
            payload={"scripts":{"en":"English script","ur":"اردو متن","ps":"پښتو متن"},
                     "voices":{},"preset":"professional","project_name":"Demo batch",
                     "episode":"002","sentence_pause":.16,"paragraph_pause":.42,"normalize":False}
            with patch.object(voice,"list_voices",return_value=VOICE_FIXTURES), \
                 patch.object(voice,"generate_audio",side_effect=fake_generate):
                app.run_batch_job(batch_id,payload,data_dir)
            parent=voice.get_record(db_path,batch_id)
            self.assertEqual(parent["status"],"done")
            self.assertEqual(len(parent["results"]),3)
            self.assertTrue(all(result["status"]=="done" for result in parent["results"]))
            names=sorted(path.name for path in (data_dir/"voiceovers").glob("*/*.mp3"))
            self.assertEqual(names,["BrainDose_002_English.mp3","BrainDose_002_Pashto.mp3","BrainDose_002_Urdu.mp3"])
            self.assertEqual(len(voice.history(db_path)),1)


class VoiceHttpTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.data_dir=Path(self.temp.name)
        self.data_patch=patch.object(app,"DATA",self.data_dir)
        self.data_patch.start()
        self.server=ThreadingHTTPServer(("127.0.0.1",0),app.Handler)
        self.thread=threading.Thread(target=self.server.serve_forever,daemon=True)
        self.thread.start()
        self.base=f"http://127.0.0.1:{self.server.server_port}"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
        self.data_patch.stop()
        self.temp.cleanup()

    def post(self,path,payload):
        request=urllib.request.Request(
            self.base+path,data=json.dumps(payload,ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type":"application/json","X-BrainDose-Local":"1"})
        try:
            with urllib.request.urlopen(request,timeout=10) as response:
                return response.status,json.loads(response.read())
        except urllib.error.HTTPError as error:
            return error.code,json.loads(error.read())

    def test_generate_job_and_audio_download(self):
        with patch.object(voice,"list_voices",return_value=VOICE_FIXTURES), \
             patch.object(app.POOL,"submit",return_value=None) as submit:
            status,created=self.post("/api/tts/generate",{
                "text":"A test narration.","language":"en","voice":"en-US-TestNeural",
                "preset":"calm","format":"wav","project_name":"HTTP demo"
            })
        self.assertEqual(status,202)
        submit.assert_called_once()
        project_id=created["id"]
        record=voice.get_record(self.data_dir/"voiceovers.sqlite3",project_id)
        folder=self.data_dir/"voiceovers"/project_id
        folder.mkdir(parents=True)
        mp3=folder/"BrainDose_Voiceover_English.mp3"
        wav=folder/"BrainDose_Voiceover_English.wav"
        mp3.write_bytes(b"mp3"*100);wav.write_bytes(b"wav"*100)
        voice.update_record(self.data_dir/"voiceovers.sqlite3",project_id,status="done",
            progress=100,message="ready",audio_mp3=str(mp3.relative_to(self.data_dir)),
            audio_wav=str(wav.relative_to(self.data_dir)),duration=2.5)
        with urllib.request.urlopen(self.base+f"/api/tts/download/{project_id}?format=mp3",timeout=10) as response:
            self.assertEqual(response.headers.get_content_type(),"audio/mpeg")
            self.assertEqual(response.read(),b"mp3"*100)
        request=urllib.request.Request(self.base+f"/api/tts/history/{project_id}",
                                       headers={"X-BrainDose-Local":"1"},method="DELETE")
        with urllib.request.urlopen(request,timeout=10) as response:
            self.assertEqual(response.status,200)
        self.assertFalse(folder.exists())

    def test_batch_zip_contains_completed_language_outputs(self):
        db_path=self.data_dir/"voiceovers.sqlite3"
        voice.init_history(self.data_dir)
        batch_id=uuid.uuid4().hex
        voice.create_record(db_path,batch_id,"Demo","003","{}","batch","edge","",
                            {"preset":"professional"},"mp3")
        results=[]
        for language in ("en","ur"):
            child_id=uuid.uuid4().hex
            folder=self.data_dir/"voiceovers"/child_id
            folder.mkdir(parents=True)
            audio=folder/f"BrainDose_003_{voice.LANGUAGE_NAMES[language]}.mp3"
            audio.write_bytes((language.encode("ascii"))*100)
            wav=folder/f"BrainDose_003_{voice.LANGUAGE_NAMES[language]}.wav"
            wav.write_bytes((language.encode("ascii"))*100)
            voice.create_record(db_path,child_id,"Demo","003","script",language,"edge",
                                language+"-voice",{},"mp3",parent_id=batch_id)
            voice.update_record(db_path,child_id,status="done",audio_mp3=str(audio.relative_to(self.data_dir)),
                                audio_wav=str(wav.relative_to(self.data_dir)))
            results.append({"id":child_id,"language":language,"status":"done"})
        voice.update_record(db_path,batch_id,status="done",results=results)
        with urllib.request.urlopen(self.base+f"/api/tts/download/{batch_id}?format=zip",timeout=10) as response:
            self.assertEqual(response.headers.get_content_type(),"application/zip")
            import io,zipfile
            with zipfile.ZipFile(io.BytesIO(response.read())) as archive:
                self.assertEqual(sorted(archive.namelist()),[
                    "BrainDose_003_English.mp3","BrainDose_003_English.wav",
                    "BrainDose_003_Urdu.mp3","BrainDose_003_Urdu.wav"])
        deadline=time.monotonic()+2
        while any((self.data_dir/"voiceovers").glob("braindose-batch-*.zip")) and time.monotonic()<deadline:
            time.sleep(.01)
        self.assertFalse(any((self.data_dir/"voiceovers").glob("braindose-batch-*.zip")))

    def test_attaches_voiceover_and_records_sync_request(self):
        video_id=uuid.uuid4().hex
        video_folder=self.data_dir/video_id
        video_folder.mkdir()
        video={"id":video_id,"source":"source.mp4","cues":[],"style":{},
               "metadata":{"duration":12},"render_ready":True}
        (video_folder/"project.json").write_text(json.dumps(video),encoding="utf-8")
        voice_id=uuid.uuid4().hex
        audio_dir=self.data_dir/"voiceovers"/voice_id
        audio_dir.mkdir(parents=True)
        audio=audio_dir/"voice.mp3"
        audio.write_bytes(b"synthetic audio"*50)
        db_path=voice.init_history(self.data_dir)
        voice.create_record(db_path,voice_id,"Demo","","Test script","en","edge",
                            "en-US-TestNeural",{"rate":0},"mp3")
        voice.update_record(db_path,voice_id,status="done",
                            audio_mp3=str(audio.relative_to(self.data_dir)),duration=3)
        app.ACTIVE.pop(video_id,None)
        with patch.object(app.POOL,"submit",return_value=None) as submit:
            status,result=self.post("/api/project/"+video_id+"/voiceover",{
                "voice_id":voice_id,"mode":"mix","background_volume":15,"sync_captions":True
            })
        self.assertEqual(status,200)
        self.assertTrue(result["syncing"])
        submit.assert_called_once()
        saved=json.loads((video_folder/"project.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["voiceover"]["mode"],"mix")
        self.assertEqual(saved["voiceover"]["background_volume"],15)
        app.ACTIVE.pop(video_id,None)


if __name__ == "__main__":
    unittest.main()

