"""Local-first video caption studio. Run: python app.py"""
from __future__ import annotations
import argparse, base64, json, math, mimetypes, os, re, shutil, tempfile, threading, uuid, webbrowser, zipfile
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit, unquote, parse_qs
from caption_engine import (DEFAULT_STYLE, MODELS, LANGUAGES, probe, preview_video,
                            transcribe, validate_cues, validate_style, make_srt, make_vtt,
                            render, build_ass, output_size, require_ffmpeg)
import voice_studio as voice

ROOT = Path(__file__).resolve().parent
def load_env_file():
    env_path = ROOT / ".env"
    if not env_path.is_file():
        return
    for line in env_path.read_text(encoding="utf-8").splitlines():
        value = line.strip()
        if not value or value.startswith("#") or "=" not in value:
            continue
        key, setting = value.split("=", 1)
        key, setting = key.strip(), setting.strip().strip("\"'")
        if key and key.replace("_","").isalnum():
            os.environ.setdefault(key, setting)

load_env_file()
DATA = Path(os.environ.get("BRAINDOSE_DATA", str(ROOT/"projects"))).resolve()
WEB = ROOT/"web"
MAX_UPLOAD_MB = int(os.environ.get("BRAINDOSE_MAX_UPLOAD_MB", "1024"))
MAX_UPLOAD = MAX_UPLOAD_MB * 1024**2
MAX_DURATION = float(os.environ.get("BRAINDOSE_MAX_DURATION_SECONDS", "3600"))
if MAX_UPLOAD_MB < 1 or not math.isfinite(MAX_DURATION) or MAX_DURATION <= 0:
    raise ValueError("Upload size and maximum duration settings must be positive.")
EXTENSIONS = {".mp4",".mov",".mkv",".avi",".webm",".m4v"}
LOCK = threading.RLock()
POOL = ThreadPoolExecutor(max_workers=1)
ACTIVE = {}
ID_PATTERN = re.compile(r"^[0-9a-f]{32}$")

def folder_for(pid):
    if not ID_PATTERN.fullmatch(pid): raise ValueError("Invalid project ID.")
    return DATA/pid

def load(pid):
    path = folder_for(pid)/"project.json"
    if not path.is_file(): raise FileNotFoundError("Project not found.")
    return json.loads(path.read_text(encoding="utf-8"))

def save(p):
    path = folder_for(p["id"])/"project.json"
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(p, ensure_ascii=False, indent=2),encoding="utf-8")
    temp.replace(path)

def snapshot(pid):
    with LOCK:
        p = load(pid)
        p["job"] = ACTIVE.get(pid, {"state":"idle","progress":0,"message":"Ready"})
        return p

def job_update(pid, progress, message):
    with LOCK:
        ACTIVE[pid].update(progress=round(max(0,min(100,progress)),1),message=message)

def run_job(pid, kind, options):
    try:
        with LOCK: p = load(pid)
        folder = folder_for(pid)
        if kind == "prepare":
            metadata = probe(folder/p["source"])
            if metadata["duration"] > MAX_DURATION:
                raise ValueError(f"Video exceeds the {MAX_DURATION:g}-second duration limit.")
            preview = preview_video(folder/p["source"],folder,metadata,
                                    lambda v: job_update(pid,v,"Preparing browser preview..."))
            with LOCK:
                p = load(pid); p.update(metadata=metadata, preview=preview); save(p)
        elif kind == "transcribe":
            cues, detected = transcribe(folder/p["source"],p["metadata"]["duration"],
                                       options["model"], options["language"], options["device"],
                                       options["max_words"], lambda v,m: job_update(pid,v,m))
            with LOCK:
                p=load(pid); p.update(cues=cues,language=detected,render_ready=False); save(p)
        elif kind == "render":
            audio_options = p.get("voiceover")
            voice_path = DATA / audio_options["path"] if audio_options else None
            render(folder/p["source"],folder,p["metadata"],p["cues"],p["style"],
                   voiceover_path=voice_path,voiceover_mode=audio_options.get("mode","replace") if audio_options else "replace",
                   background_volume=audio_options.get("background_volume",0) if audio_options else 0,
                   progress=lambda v: job_update(pid,v,"Rendering captioned MP4..."))
            with LOCK:
                p=load(pid); p["render_ready"]=True; save(p)
        elif kind == "sync_voice":
            cues, detected = transcribe(
                Path(options["voice_path"]), p["metadata"]["duration"],
                options.get("model","tiny"), options["language"], "cpu", 6,
                lambda v,m: job_update(pid,v,m))
            if not cues:
                raise ValueError("No speech was recognized in the generated voice-over.")
            with LOCK:
                p=load(pid); p.update(cues=cues,language=detected,render_ready=False,
                                      caption_timing_source="Whisper timestamps from generated voice-over")
                save(p)
        with LOCK:
            ACTIVE[pid] = {"state":"done","kind":kind,"progress":100,
                           "message": {"prepare":"Video ready","transcribe":"Transcription complete",
                                       "render":"Captioned video is ready",
                                       "sync_voice":"Voice-over captions synchronized (review timestamps)"}[kind]}
    except Exception as exc:
        with LOCK:
            ACTIVE[pid]={"state":"error","kind":kind,"progress":0,"message":str(exc)}

def start_job(pid, kind, options=None):
    with LOCK:
        if ACTIVE.get(pid,{}).get("state")=="running": raise ValueError("This project already has a running job.")
        ACTIVE[pid]={"state":"running","kind":kind,"progress":0,"message":"Queued..."}
        POOL.submit(run_job,pid,kind,options or {})

def voice_database(data_dir=None):
    return voice.init_history((data_dir or DATA))

def voice_folder(data_dir=None):
    return (data_dir or DATA) / "voiceovers"

def run_voice_job(project_id, payload, data_dir=None):
    data_dir = data_dir or DATA
    db_path = voice_database(data_dir)
    voice.update_record(db_path, project_id, status="running", progress=0,
                        message="Contacting Edge TTS. Script text is sent to Microsoft online.")
    folder = voice_folder(data_dir) / project_id
    try:
        generated = voice.generate_audio(
            payload["text"], payload["voice"], payload["language"], payload["settings"],
            folder, payload["sentence_pause"], payload["paragraph_pause"],
            normalize=payload["normalize"],
            trim_silence=payload["trim_silence"],
            sample_rate=payload["sample_rate"],
            mp3_bitrate=payload["mp3_bitrate"],
            progress=lambda pct, message: voice.update_record(
                db_path, project_id, status="running", progress=pct, message=message))
        language_name = voice.LANGUAGE_NAMES[payload["language"]]
        stem = f"BrainDose_{payload['episode']}_{language_name}" if payload["episode"] else f"BrainDose_Voiceover_{language_name}"
        mp3 = folder / f"{stem}.mp3"
        wav = folder / f"{stem}.wav"
        generated["mp3"].replace(mp3)
        generated["wav"].replace(wav)
        message = "Voice-over ready"
        target = payload.get("target_duration")
        if target and generated["duration"] > target:
            message += f" — {generated['duration']:.1f}s exceeds the {target}s target; adjust rate or edit the script, then regenerate."
        voice.update_record(
            db_path, project_id, status="done", progress=100, message=message,
            audio_mp3=str(mp3.relative_to(data_dir)), audio_wav=str(wav.relative_to(data_dir)),
            duration=generated["duration"])
    except Exception as exc:
        shutil.rmtree(folder, ignore_errors=True)
        voice.update_record(db_path, project_id, status="error", message=str(exc))

def run_batch_job(batch_id, payload, data_dir=None):
    data_dir = data_dir or DATA
    db_path = voice_database(data_dir)
    items = payload["scripts"]
    voice.update_record(db_path, batch_id, status="running", progress=0,
                        message="Preparing language-specific voice-overs...")
    try:
        available = voice.list_voices()
        results = []
        total = len(items)
        for index, (language, script) in enumerate(items.items()):
            project_id = uuid.uuid4().hex
            language_voices = [item for item in available if item["language"] == language]
            selected_voice = payload.get("voices", {}).get(language)
            if not selected_voice and language_voices:
                preferred = next((item for item in language_voices if item["gender"] == "Female"),
                                 language_voices[0])
                selected_voice = preferred["id"]
            voice.create_record(
                db_path, project_id, payload["project_name"], payload["episode"],
                script, language, "edge", selected_voice or "",
                {"preset": payload.get("preset", "professional")}, "mp3",
                parent_id=batch_id)
            options = {
                "text": script, "language": language, "voice": selected_voice or "",
                "preset": payload.get("preset", "professional"),
                "format": "mp3", "sentence_pause": payload.get("sentence_pause", .16),
                "paragraph_pause": payload.get("paragraph_pause", .42),
                "normalize": payload.get("normalize", False),
                "trim_silence": payload.get("trim_silence", False),
                "sample_rate": payload.get("sample_rate", 44100),
                "mp3_bitrate": payload.get("mp3_bitrate", 192),
                "project_name": payload["project_name"], "episode": payload["episode"],
                "target_duration": None,
            }
            try:
                validated = voice.validate_generation(options, available)
                voice.update_record(
                    db_path, project_id, status="running", message="Generating audio...",
                    voice=validated["voice"],
                    settings={"preset":validated["preset"],**validated["settings"],
                              "sentence_pause":validated["sentence_pause"],
                              "paragraph_pause":validated["paragraph_pause"],
                              "normalize":validated["normalize"],
                              "trim_silence":validated["trim_silence"],
                              "sample_rate":validated["sample_rate"],
                              "mp3_bitrate":validated["mp3_bitrate"]})
                folder = voice_folder(data_dir) / project_id
                generated = voice.generate_audio(
                    validated["text"], validated["voice"], language, validated["settings"],
                    folder, validated["sentence_pause"], validated["paragraph_pause"],
                    normalize=validated["normalize"],
                    trim_silence=validated["trim_silence"],
                    sample_rate=validated["sample_rate"],
                    mp3_bitrate=validated["mp3_bitrate"])
                language_name = voice.LANGUAGE_NAMES[language]
                stem = (f"BrainDose_{validated['episode']}_{language_name}" if validated["episode"]
                        else f"BrainDose_{language_name}")
                mp3, wav = folder / f"{stem}.mp3", folder / f"{stem}.wav"
                generated["mp3"].replace(mp3)
                generated["wav"].replace(wav)
                voice.update_record(
                    db_path, project_id, status="done", progress=100,
                    message="Voice-over ready",
                    audio_mp3=str(mp3.relative_to(data_dir)),
                    audio_wav=str(wav.relative_to(data_dir)), duration=generated["duration"])
                results.append({"id": project_id, "language": language, "status": "done",
                                "duration": generated["duration"], "message": "Voice-over ready"})
            except Exception as exc:
                shutil.rmtree(voice_folder(data_dir) / project_id, ignore_errors=True)
                voice.update_record(db_path, project_id, status="error", message=str(exc))
                results.append({"id": project_id, "language": language,
                                "status": "error", "message": str(exc)})
            voice.update_record(
                db_path, batch_id, progress=round((index + 1) * 100 / total, 1),
                message=f"Processed {index + 1} of {total} languages",
                results=results)
        succeeded = sum(result["status"] == "done" for result in results)
        state = "done" if succeeded else "error"
        voice.update_record(db_path, batch_id, status=state, progress=100, results=results,
                            message=f"Batch complete: {succeeded} of {total} voice-overs generated.")
    except Exception as exc:
        voice.update_record(db_path, batch_id, status="error", message=str(exc))

class Handler(BaseHTTPRequestHandler):
    server_version = "BrainDoseStudio/1.0"
    def log_message(self, fmt, *args):
        print(f"[BrainDose] {fmt % args}")
    def end_headers(self):
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; media-src 'self' blob:; connect-src 'self'; object-src 'none'; base-uri 'self'; frame-ancestors 'none'; form-action 'self'")
        super().end_headers()
    def host_ok(self):
        host = self.headers.get("Host","").lower()
        return host in {f"127.0.0.1:{self.server.server_port}", f"localhost:{self.server.server_port}"}
    def send_json(self, obj, status=200):
        body=json.dumps(obj,ensure_ascii=False).encode("utf-8")
        self.send_response(status); self.send_header("Content-Type","application/json; charset=utf-8")
        self.send_header("Content-Length",str(len(body))); self.send_header("Cache-Control","no-store")
        self.end_headers(); self.wfile.write(body)
    def length(self, limit):
        if self.headers.get("Transfer-Encoding"): raise ValueError("Transfer encoding not supported.")
        try: length=int(self.headers.get("Content-Length","0"))
        except ValueError: raise ValueError("Invalid content length.")
        if length<=0 or length>limit: raise ValueError(f"Request must be between 1 byte and {limit//1024//1024} MB.")
        return length
    def json_body(self):
        try:
            return json.loads(self.rfile.read(self.length(20*1024**2)).decode("utf-8"))
        except UnicodeDecodeError as exc:
            raise ValueError("Request body must be UTF-8 JSON.") from exc
    def check_write(self):
        if not self.host_ok() or self.headers.get("X-BrainDose-Local")!="1":
            raise PermissionError("Only local application requests are allowed.")
        origin=self.headers.get("Origin")
        if origin and origin not in {f"http://127.0.0.1:{self.server.server_port}", f"http://localhost:{self.server.server_port}"}:
            raise PermissionError("Cross-origin write rejected.")
    def send_file(self, path, download=None):
        if not path.is_file(): raise FileNotFoundError("File not found.")
        total=path.stat().st_size
        start,end,status=0,total-1,200
        r=self.headers.get("Range")
        if r:
            match=re.fullmatch(r"bytes=(\d*)-(\d*)",r)
            if not match or not total:
                self.send_response(416); self.send_header("Content-Range",f"bytes */{total}"); self.end_headers(); return
            a,b=match.groups()
            if a: start=int(a); end=min(total-1,int(b)) if b else total-1
            elif b: start=max(0,total-int(b))
            else: start=total
            if start>=total or end<start:
                self.send_response(416); self.send_header("Content-Range",f"bytes */{total}"); self.end_headers(); return
            status=206
        self.send_response(status)
        content_type = "application/zip" if path.suffix.lower() == ".zip" else mimetypes.guess_type(path.name)[0]
        self.send_header("Content-Type",content_type or "application/octet-stream")
        self.send_header("Accept-Ranges","bytes")
        self.send_header("Content-Length",str(max(0,end-start+1)))
        self.send_header("Cache-Control","no-store")
        if status==206: self.send_header("Content-Range",f"bytes {start}-{end}/{total}")
        if download: self.send_header("Content-Disposition",f'attachment; filename="{download}"')
        self.end_headers()
        with path.open("rb") as f:
            f.seek(start); remaining=end-start+1
            while remaining>0:
                buf=f.read(min(1024*256,remaining))
                if not buf: break
                self.wfile.write(buf); remaining-=len(buf)
    def error_json(self, exc):
        if isinstance(exc,PermissionError): code=403
        elif isinstance(exc,FileNotFoundError): code=404
        elif isinstance(exc,(ValueError,KeyError,TypeError)): code=400
        else: code=500
        self.send_json({"error":str(exc)},code)
    def do_GET(self):
        try:
            if not self.host_ok(): raise PermissionError("Invalid local host.")
            path=urlsplit(self.path).path
            if path in ("/","/index.html"): return self.send_file(WEB/"index.html")
            if path in ("/style.css","/studio.js","/voice.js"): return self.send_file(WEB/path[1:])
            if path=="/api/tts/providers":
                voices = voice.list_voices()
                languages = sorted({item["language"] for item in voices})
                return self.send_json({
                    "providers": [{"id":"edge","name":"Microsoft Edge TTS",
                                   "online":True,"requires_api_key":False,
                                   "notice":"Online service; script text is sent to Microsoft. Availability and terms may change."}],
                    "voices": voices, "languages": languages,
                    "language_catalog": voice.LANGUAGE_NAMES,
                    "presets": voice.LANGUAGE_LABELS,
                })
            if path=="/api/tts/voices":
                language = parse_qs(urlsplit(self.path).query).get("language", [""])[0]
                voices = voice.list_voices()
                return self.send_json([item for item in voices if not language or item["language"] == language])
            if path=="/api/tts/history":
                voice_database()
                return self.send_json(voice.history(DATA / "voiceovers.sqlite3"))
            match = re.fullmatch(r"/api/tts/jobs/([0-9a-f]{32})", path)
            if match:
                voice_database()
                return self.send_json(voice.get_record(DATA / "voiceovers.sqlite3", match.group(1)))
            match = re.fullmatch(r"/api/tts/download/([0-9a-f]{32})", path)
            if match:
                item = voice.get_record(voice_database(), match.group(1))
                output_format = parse_qs(urlsplit(self.path).query).get("format", ["mp3"])[0]
                if output_format == "zip" and item["language"] == "batch":
                    if item["status"] not in {"done", "error"}:
                        raise ValueError("Wait for batch generation to finish.")
                    root = voice_folder()
                    root.mkdir(parents=True, exist_ok=True)
                    handle = tempfile.NamedTemporaryFile(prefix="braindose-batch-",suffix=".zip",
                                                         dir=root,delete=False)
                    zip_path = Path(handle.name)
                    handle.close()
                    completed = []
                    for result in item.get("results") or []:
                        if result.get("status") != "done":
                            continue
                        child = voice.get_record(voice_database(),result["id"])
                        for relative in (child["audio_mp3"],child["audio_wav"]):
                            if not relative:
                                continue
                            audio_path = (DATA / relative).resolve()
                            if root.resolve() in audio_path.parents and audio_path.is_file():
                                completed.append(audio_path)
                    if not completed:
                        zip_path.unlink(missing_ok=True)
                        raise FileNotFoundError("This batch has no completed MP3 files.")
                    try:
                        with zipfile.ZipFile(zip_path,"w",compression=zipfile.ZIP_DEFLATED) as archive:
                            for audio_path in completed:
                                archive.write(audio_path,audio_path.name)
                        return self.send_file(zip_path,"BrainDose_voiceovers.zip")
                    finally:
                        zip_path.unlink(missing_ok=True)
                if output_format not in {"mp3", "wav"}: raise ValueError("Choose MP3 or WAV.")
                if item["status"] != "done": raise FileNotFoundError("Audio is not ready.")
                relative = item["audio_mp3"] if output_format == "mp3" else item["audio_wav"]
                if not relative: raise FileNotFoundError("Requested audio format is not available.")
                audio_path = (DATA / relative).resolve()
                if voice_folder().resolve() not in audio_path.parents or not audio_path.is_file():
                    raise PermissionError("Invalid audio path.")
                return self.send_file(audio_path, audio_path.name)
            if path=="/api/config":
                return self.send_json({"max_upload_bytes":MAX_UPLOAD,
                                       "max_duration_seconds":MAX_DURATION})
            if path=="/api/projects":
                with LOCK:
                    items=[]
                    for f in DATA.glob("*/project.json"):
                        try:
                            p=load(f.parent.name)
                            items.append({"id":p["id"],"name":p["name"],"created":f.stat().st_mtime})
                        except Exception: continue
                    return self.send_json(sorted(items,key=lambda p:p["created"],reverse=True))
            m=re.fullmatch(r"/api/project/([0-9a-f]{32})(?:/(preview|download/(?:mp4|srt|vtt|txt|json|ass)))?",path)
            if not m: raise FileNotFoundError("Not found.")
            pid,action=m.groups()
            p=snapshot(pid); folder=folder_for(pid)
            if not action: return self.send_json(p)
            if action=="preview":
                if not p.get("preview"): raise FileNotFoundError("Preview is not ready.")
                return self.send_file(folder/p["preview"])
            kind=action.split("/")[-1]
            if kind=="mp4":
                if not p.get("render_ready"): raise FileNotFoundError("Render the video first.")
                return self.send_file(folder/"captioned.mp4","BrainDose_captioned.mp4")
            if kind=="srt": body=make_srt(p["cues"])
            elif kind=="vtt": body=make_vtt(p["cues"])
            elif kind=="txt": body="\n".join(c["text"]+("\n"+c["secondary"] if c["secondary"] else "") for c in p["cues"])
            elif kind=="json": body=json.dumps({"cues":p["cues"],"style":p["style"],"language":p.get("language")},ensure_ascii=False,indent=2)
            else: body=build_ass(p["cues"],p["style"],output_size(p["metadata"],p["style"]))
            raw=body.encode("utf-8-sig" if kind in ("srt","ass") else "utf-8")
            self.send_response(200); self.send_header("Content-Type","application/octet-stream")
            self.send_header("Content-Length",str(len(raw)))
            self.send_header("Content-Disposition",f'attachment; filename="BrainDose_captions.{kind}"')
            self.end_headers(); self.wfile.write(raw)
        except (BrokenPipeError,ConnectionResetError): pass
        except Exception as exc: self.error_json(exc)
    def do_POST(self):
        try:
            self.check_write(); path=urlsplit(self.path).path
            if path=="/api/tts/detect-language":
                data=self.json_body()
                return self.send_json(voice.detect_language(data.get("text",""), data.get("language")))
            if path=="/api/tts/extract-text":
                data=self.json_body()
                filename=data.get("filename","")
                encoded=data.get("data","")
                if not isinstance(filename,str) or not isinstance(encoded,str):
                    raise ValueError("Invalid import request.")
                try:
                    raw=base64.b64decode(encoded, validate=True)
                except (ValueError, base64.binascii.Error) as exc:
                    raise ValueError("Invalid encoded file data.") from exc
                suffix=Path(filename).suffix.lower()
                text=voice.ocr_image(filename,raw,data.get("language")) if suffix in {".png",".jpg",".jpeg",".webp",".bmp",".tif",".tiff"} else voice.extract_text(filename,raw)
                return self.send_json({"text":text,"characters":len(text)})
            if path=="/api/tts/generate":
                data=self.json_body()
                voices=voice.list_voices()
                payload=voice.validate_generation(data,voices)
                db_path=voice_database()
                project_id=uuid.uuid4().hex
                persisted_settings={"preset":payload["preset"],**payload["settings"],
                    "sentence_pause":payload["sentence_pause"],
                    "paragraph_pause":payload["paragraph_pause"],
                    "normalize":payload["normalize"],"trim_silence":payload["trim_silence"],
                    "sample_rate":payload["sample_rate"],"mp3_bitrate":payload["mp3_bitrate"],
                    "target_duration":payload["target_duration"],"outro_included":payload["text"]!=payload["original_text"]}
                voice.create_record(db_path,project_id,payload["project_name"],payload["episode"],
                                    payload["original_text"],payload["language"],"edge",payload["voice"],
                                    persisted_settings,
                                    payload["format"])
                POOL.submit(run_voice_job,project_id,payload)
                return self.send_json({"id":project_id,"status":"queued"},202)
            if path=="/api/tts/batch":
                data=self.json_body()
                scripts=data.get("scripts")
                if not isinstance(scripts,dict) or not scripts:
                    raise ValueError("Provide at least one script for batch generation.")
                if any(language not in {"en","ur","ps"} for language in scripts):
                    raise ValueError("Batch languages must be English, Urdu or Pashto.")
                for language, text in scripts.items():
                    if not isinstance(text,str) or not text.strip():
                        raise ValueError(f"Enter a {voice.LANGUAGE_NAMES[language]} script.")
                    if len(text)>voice.MAX_TEXT_CHARS:
                        raise ValueError(f"{voice.LANGUAGE_NAMES[language]} script exceeds the character limit.")
                preset=data.get("preset","professional")
                if preset not in voice.PRESETS: raise ValueError("Select a valid narration preset.")
                selected_voices=data.get("voices",{})
                if not isinstance(selected_voices,dict) or any(
                        language not in {"en","ur","ps"} or not isinstance(selected,str)
                        for language,selected in selected_voices.items()):
                    raise ValueError("Invalid batch voice selections.")
                try:
                    sentence_pause=float(data.get("sentence_pause",.16))
                    paragraph_pause=float(data.get("paragraph_pause",.42))
                except (TypeError,ValueError,OverflowError) as exc:
                    raise ValueError("Pause durations must be numbers.") from exc
                if not (math.isfinite(sentence_pause) and 0<=sentence_pause<=1.5 and
                        math.isfinite(paragraph_pause) and 0<=paragraph_pause<=3):
                    raise ValueError("Sentence pause must be 0–1.5 seconds and paragraph pause 0–3 seconds.")
                episode=voice.clean_episode(data.get("episode",""))
                name=voice.clean_name(data.get("project_name","BrainDose multilingual batch"))
                batch_id=uuid.uuid4().hex
                voice.create_record(voice_database(),batch_id,name,episode,
                                    json.dumps(scripts,ensure_ascii=False),"batch","edge","",
                                    {"preset":preset},"mp3")
                batch_payload={"scripts":scripts,"voices":selected_voices,"preset":preset,
                               "project_name":name,"episode":episode,
                               "sentence_pause":sentence_pause,
                               "paragraph_pause":paragraph_pause,
                               "normalize":bool(data.get("normalize",False))}
                POOL.submit(run_batch_job,batch_id,batch_payload)
                return self.send_json({"id":batch_id,"status":"queued"},202)
            if path=="/api/upload":
                n=self.length(MAX_UPLOAD)
                original=unquote(self.headers.get("X-Filename","video.mp4"))
                original=original.replace("\\","/").split("/")[-1][:200]
                ext=Path(original).suffix.lower()
                if ext not in EXTENSIONS: raise ValueError("Unsupported video format.")
                pid=uuid.uuid4().hex; folder=folder_for(pid); folder.mkdir()
                try:
                    with (folder/("source"+ext)).open("wb") as f:
                        remaining=n
                        while remaining:
                            chunk=self.rfile.read(min(1024*1024,remaining))
                            if not chunk: raise ValueError("Upload was interrupted.")
                            f.write(chunk); remaining-=len(chunk)
                    p={"id":pid,"name":original,"source":"source"+ext,"preview":None,"metadata":None,
                       "cues":[],"style":DEFAULT_STYLE.copy(),"language":None,"render_ready":False}
                    with LOCK: save(p); start_job(pid,"prepare")
                except Exception:
                    shutil.rmtree(folder,ignore_errors=True); raise
                return self.send_json({"id":pid},201)
            m=re.fullmatch(r"/api/project/([0-9a-f]{32})/(transcribe|save|render|delete|prepare|voiceover)",path)
            if not m: raise FileNotFoundError("Not found.")
            pid,action=m.groups()
            data=self.json_body()
            if not isinstance(data,dict): raise ValueError("Expected JSON object.")
            with LOCK:
                p=load(pid)
                if ACTIVE.get(pid,{}).get("state")=="running": raise ValueError("Wait for the current job to finish.")
                if action=="delete":
                    shutil.rmtree(folder_for(pid)); ACTIVE.pop(pid,None); return self.send_json({"ok":True})
                if action=="prepare":
                    start_job(pid,"prepare"); return self.send_json({"ok":True})
                if not p.get("metadata"): raise ValueError("Video preparation has not completed.")
                if action=="voiceover":
                    voice_id=data.get("voice_id","")
                    if not voice_id:
                        p.pop("voiceover",None)
                        p["render_ready"]=False
                        save(p)
                        return self.send_json({"ok":True,"message":"Voice-over removed."})
                    if not isinstance(voice_id,str) or not ID_PATTERN.fullmatch(voice_id):
                        raise ValueError("Invalid voice-over project.")
                    mode=data.get("mode","replace")
                    if mode not in {"replace","mix"}:
                        raise ValueError("Choose replace or mix for the original audio.")
                    try:
                        background_volume=float(data.get("background_volume",20))
                    except (TypeError,ValueError,OverflowError) as exc:
                        raise ValueError("Invalid background audio level.") from exc
                    if not math.isfinite(background_volume) or not 0<=background_volume<=100:
                        raise ValueError("Background audio level must be between 0 and 100 percent.")
                    sync_captions=data.get("sync_captions",False)
                    if not isinstance(sync_captions,bool):
                        raise ValueError("Invalid caption synchronization setting.")
                    record=voice.get_record(voice_database(),voice_id)
                    if record["status"]!="done" or record["language"]=="batch" or not record["audio_mp3"]:
                        raise ValueError("Select a completed single-language voice-over.")
                    audio_path=(DATA/record["audio_mp3"]).resolve()
                    if voice_folder().resolve() not in audio_path.parents or not audio_path.is_file():
                        raise FileNotFoundError("Generated voice-over audio is not available.")
                    p["voiceover"]={"id":voice_id,"path":record["audio_mp3"],
                                    "mode":mode,"background_volume":background_volume}
                    p["render_ready"]=False
                    save(p)
                    if sync_captions:
                        start_job(pid,"sync_voice",{"voice_path":str(audio_path),
                                                   "language":record["language"],"model":"tiny"})
                        return self.send_json({"ok":True,"syncing":True})
                    return self.send_json({"ok":True,"syncing":False})
                if action=="transcribe":
                    options={"model":data.get("model","small"),"language":data.get("language","auto"),
                             "device":data.get("device","cpu"),"max_words":int(data.get("max_words",6))}
                    if options["model"] not in MODELS or options["language"] not in LANGUAGES or options["device"] not in {"cpu","cuda"} or not 2<=options["max_words"]<=12:
                        raise ValueError("Invalid transcription settings.")
                    start_job(pid,"transcribe",options)
                elif action in ("save","render"):
                    cues=validate_cues(data.get("cues",p["cues"]),p["metadata"]["duration"])
                    style=validate_style(data.get("style",p["style"]))
                    if cues!=p["cues"] or style!=p["style"]: p["render_ready"]=False
                    p.update(cues=cues,style=style); save(p)
                    if action=="render":
                        if not cues: raise ValueError("Add at least one caption first.")
                        p["render_ready"]=False; save(p); start_job(pid,"render")
            return self.send_json({"ok":True})
        except (BrokenPipeError,ConnectionResetError): pass
        except Exception as exc: self.error_json(exc)

    def do_DELETE(self):
        try:
            self.check_write()
            path=urlsplit(self.path).path
            match=re.fullmatch(r"/api/tts/history/([0-9a-f]{32})",path)
            if not match: raise FileNotFoundError("Not found.")
            voice.delete_record(voice_database(),match.group(1),voice_folder())
            return self.send_json({"ok":True})
        except (BrokenPipeError,ConnectionResetError): pass
        except Exception as exc: self.error_json(exc)

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port",type=int,default=8765); parser.add_argument("--no-browser",action="store_true")
    args=parser.parse_args()
    require_ffmpeg(); DATA.mkdir(parents=True,exist_ok=True); voice.recover_interrupted(DATA)
    server=ThreadingHTTPServer(("127.0.0.1",args.port),Handler)
    url=f"http://127.0.0.1:{server.server_port}"
    print(f"BrainDose AI Studio: {url}\nProjects: {DATA}\nPress Ctrl+C to stop.")
    if not args.no_browser: threading.Timer(.5,lambda:webbrowser.open(url)).start()
    try: server.serve_forever()
    except KeyboardInterrupt: print("\nStopping (active render/transcription may need to finish)...")
    finally: server.server_close(); POOL.shutdown(wait=True,cancel_futures=True)

if __name__=="__main__": main()
