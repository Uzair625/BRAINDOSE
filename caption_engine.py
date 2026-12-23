"""Transcription, subtitle editing and FFmpeg rendering for BrainDose."""
from __future__ import annotations
import json, math, re, shutil, subprocess, threading
from fractions import Fraction
from pathlib import Path

MODELS = {"tiny", "base", "small", "medium", "large-v3", "turbo"}
LANGUAGES = {"auto": None, "en": "en", "ur": "ur", "ps": "ps", "hi": "hi",
             "ar": "ar", "de": "de", "fr": "fr", "es": "es", "tr": "tr"}
DEFAULT_STYLE = {
    "font": "Arial", "size": 72, "color": "#FFFFFF", "highlight": "#E9B84E",
    "outline": "#111111", "outline_width": 4, "position": "bottom",
    "margin": 240, "bold": True, "mode": "highlight", "format": "original",
    "background": False, "secondary_color": "#F4D991", "secondary_font": "Arial",
}
MODELCACHE = {}
MODEL_LOCK = threading.Lock()

def require_ffmpeg():
    for x in ("ffmpeg", "ffprobe"):
        if not shutil.which(x):
            raise RuntimeError(f"{x} is missing from PATH. Install FFmpeg first.")

def probe(path):
    require_ffmpeg()
    p = subprocess.run(["ffprobe", "-v", "error", "-show_streams", "-show_format",
                        "-of", "json", str(path)], capture_output=True, text=True, timeout=60)
    if p.returncode:
        raise ValueError("Could not read this video. Please upload a valid video file.")
    try:
        data = json.loads(p.stdout)
    except json.JSONDecodeError as exc:
        raise ValueError("Could not read this video. Please upload a valid video file.") from exc
    if not isinstance(data, dict) or not isinstance(data.get("streams"), list):
        raise ValueError("Could not read this video. Please upload a valid video file.")
    video = next((s for s in data["streams"] if isinstance(s, dict) and s.get("codec_type") == "video" and
                  not s.get("disposition", {}).get("attached_pic")), None)
    audio = next((s for s in data["streams"] if isinstance(s, dict) and s.get("codec_type") == "audio"), None)
    if not video or not audio:
        raise ValueError("The video must contain both a video stream and an audio stream.")
    try:
        w, h = int(video["width"]), int(video["height"])
    except (KeyError, TypeError, ValueError, OverflowError) as exc:
        raise ValueError("Could not determine the video dimensions.") from exc
    if w <= 0 or h <= 0:
        raise ValueError("Could not determine the video dimensions.")
    rotation = next((s.get("rotation", 0) for s in video.get("side_data_list", [])
                     if "rotation" in s), 0)
    try:
        if abs(round(float(rotation))) % 180 == 90: w, h = h, w
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("Could not determine the video orientation.") from exc
    try:
        duration = float(data.get("format", {}).get("duration") or video.get("duration") or 0)
    except (AttributeError, TypeError, ValueError, OverflowError) as exc:
        raise ValueError("Could not determine the video duration.") from exc
    if not math.isfinite(duration) or duration <= 0:
        raise ValueError("Could not determine the video duration.")
    fps = 0.0
    for rate in (video.get("avg_frame_rate"), video.get("r_frame_rate")):
        try:
            fps = float(Fraction(rate))
            if math.isfinite(fps) and fps > 0:
                break
        except (ValueError, ZeroDivisionError, TypeError):
            fps = 0.0
    divisor = math.gcd(w, h)
    return {"width": w, "height": h, "duration": duration,
            "aspect_ratio": f"{w // divisor}:{h // divisor}", "fps": round(fps, 3),
            "video_codec": video.get("codec_name"), "audio_codec": audio.get("codec_name")}

def run_ffmpeg(args, cwd, duration, progress):
    """Read machine-readable progress; stderr is saved separately to avoid pipe deadlocks."""
    with open(Path(cwd) / "ffmpeg.log", "w+", encoding="utf-8") as log:
        proc = subprocess.Popen(["ffmpeg", "-hide_banner", "-nostdin", "-y", "-loglevel", "error",
                                "-progress", "pipe:1", "-nostats", *args],
                                cwd=cwd, stdout=subprocess.PIPE, stderr=log,
                                text=True, encoding="utf-8", errors="replace")
        try:
            for line in proc.stdout:
                if line.startswith("out_time_us="):
                    try: progress(min(99, 100 * int(line.split("=")[1]) / 1e6 / duration))
                    except ValueError: pass
            code = proc.wait()
        finally:
            if proc.poll() is None: proc.kill(); proc.wait()
            if proc.stdout: proc.stdout.close()
        if code:
            log.seek(0)
            raise RuntimeError("FFmpeg failed: " + log.read()[-2500:])
    progress(100)

def preview_video(path, folder, metadata, progress=lambda _: None):
    if path.suffix.lower() == ".mp4" and metadata["video_codec"] == "h264" and metadata["audio_codec"] == "aac":
        return path.name
    run_ffmpeg(["-i", path.name, "-map", "0:v:0", "-map", "0:a:0",
                "-vf", "scale=720:720:force_original_aspect_ratio=decrease:force_divisible_by=2,setsar=1",
                "-c:v", "libx264", "-preset", "veryfast", "-crf", "24", "-pix_fmt", "yuv420p",
                "-c:a", "aac", "-movflags", "+faststart", "preview.mp4"],
               folder, metadata["duration"], progress)
    return "preview.mp4"

def chunk_words(words, max_words=6, max_duration=3.5):
    out, current = [], []
    def flush():
        if current:
            out.append({"start": current[0]["start"], "end": current[-1]["end"],
                        "text": " ".join(w["text"] for w in current).strip(),
                        "secondary": "", "words": [dict(w) for w in current]})
            current.clear()
    for word in words:
        if current and (len(current) >= max_words or
                        word["end"] - current[0]["start"] > max_duration or
                        word["start"] - current[-1]["end"] > .65):
            flush()
        current.append(word)
        if re.search(r"[.!?؟۔]$", word["text"]) and len(current) >= 2: flush()
    flush()
    return out

def transcribe(source, duration, model_name, language, device, max_words, progress):
    if model_name not in MODELS or language not in LANGUAGES or device not in {"cpu", "cuda"}:
        raise ValueError("Invalid transcription options.")
    if not math.isfinite(float(duration)) or float(duration) <= 0:
        raise ValueError("Invalid video duration.")
    duration = float(duration)
    try:
        from faster_whisper import WhisperModel
    except ImportError as e:
        raise RuntimeError("Install faster-whisper first: pip install -r requirements.txt") from e
    progress(1, "Loading speech model (first use may download model files)...")
    with MODEL_LOCK:
        key = (model_name, device)
        if key not in MODELCACHE:
            MODELCACHE.clear()
            MODELCACHE[key] = WhisperModel(model_name, device=device,
                                           compute_type="int8" if device == "cpu" else "float16")
        model = MODELCACHE[key]
        segments, info = model.transcribe(str(source), language=LANGUAGES[language],
                                          beam_size=5, word_timestamps=True, vad_filter=True)
        cues = []
        for seg in segments:
            words = []
            for w in seg.words or []:
                start = max(0, float(w.start or 0))
                end = min(duration, float(w.end or start))
                if end > start and w.word.strip():
                    words.append({"start": round(start, 3), "end": round(end, 3), "text": w.word.strip()})
            if words:
                cues.extend(chunk_words(words, max_words))
            elif seg.text.strip() and seg.end > seg.start:
                cues.append({"start": max(0, seg.start), "end": min(duration, seg.end),
                             "text": seg.text.strip(), "secondary": "", "words": []})
            progress(min(96, 5 + seg.end / duration * 90), "Transcribing speech...")
    # ASR can produce overlapping edges. Normalize to at least 10 ms.
    clean = []
    for cue in sorted(cues, key=lambda c: c["start"]):
        cue["start"] = round(max(cue["start"], clean[-1]["end"] if clean else 0), 3)
        cue["end"] = round(min(cue["end"], duration), 3)
        if cue["end"] - cue["start"] >= .01: clean.append(cue)
    return clean, info.language

def validate_cues(cues, duration):
    if not isinstance(cues, list) or len(cues) > 20000:
        raise ValueError("Invalid caption list.")
    result = []
    for i, cue in enumerate(cues, 1):
        try: start, end = float(cue["start"]), float(cue["end"])
        except (ValueError, KeyError, TypeError): raise ValueError(f"Caption {i}: invalid timestamp.")
        if not math.isfinite(start) or not math.isfinite(end) or start < 0 or end-start < .009 or end > duration + .005:
            raise ValueError(f"Caption {i}: times must fit the video and end after start.")
        primary = str(cue.get("text", "")).strip()
        secondary = str(cue.get("secondary", "")).strip()
        if not primary and not secondary: continue
        if len(primary) > 500 or len(secondary) > 500: raise ValueError(f"Caption {i} is too long.")
        words = []
        for w in cue.get("words", [])[:150]:
            try:
                ws, we = float(w["start"]), float(w["end"])
                if math.isfinite(ws) and math.isfinite(we) and we > ws:
                    words.append({"start": ws, "end": we, "text": str(w["text"])[:200]})
            except (ValueError, KeyError, TypeError): pass
        result.append({"start": round(start, 3), "end": round(min(end, duration), 3),
                       "text": primary, "secondary": secondary, "words": words})
    result.sort(key=lambda c: c["start"])
    for a, b in zip(result, result[1:]):
        if b["start"] < a["end"] - .001:
            raise ValueError(f"Captions overlap near {b['start']:.2f}s. Adjust their timestamps.")
    return result

def validate_style(style):
    if not isinstance(style, dict):
        raise ValueError("Invalid caption style.")
    out = DEFAULT_STYLE.copy()
    out.update({k:v for k,v in style.items() if k in DEFAULT_STYLE})
    for font in ("font", "secondary_font"):
        if not isinstance(out[font], str) or not re.fullmatch(r"[\w .-]{1,60}", out[font]):
            raise ValueError("Enter a valid font family name.")
    for color in ("color", "highlight", "outline", "secondary_color"):
        if not re.fullmatch(r"#[0-9a-fA-F]{6}", str(out[color])):
            raise ValueError("Invalid color.")
    for key, low, high in (("size", 24, 160), ("outline_width", 0, 12), ("margin", 0, 800)):
        try:
            n = float(out[key])
        except (ValueError, TypeError, OverflowError) as exc:
            raise ValueError("Style value out of range.") from exc
        if not math.isfinite(n) or not low <= n <= high: raise ValueError("Style value out of range.")
        out[key] = round(n)
    for k, choices in [("position", {"top","center","bottom"}), ("mode", {"static","highlight","pop"}),
                       ("format", {"original","vertical","square"})]:
        if out[k] not in choices: raise ValueError(f"Invalid {k}.")
    for k in ("bold","background"):
        if not isinstance(out[k], bool): raise ValueError(f"Invalid {k} value.")
    return out

def output_size(meta, style):
    if style["format"] == "vertical": return 1080, 1920
    if style["format"] == "square": return 1080, 1080
    w, h = meta["width"], meta["height"]
    factor = min(1, 1920/max(w,h))
    return max(2, int(w*factor)//2*2), max(2, int(h*factor)//2*2)

def srt_time(seconds):
    ms = max(0, round(seconds*1000))
    h, ms = divmod(ms, 3600000); m, ms = divmod(ms, 60000); s, ms = divmod(ms,1000)
    return f"{h:02}:{m:02}:{s:02},{ms:03}"

def ass_time(seconds):
    cs = max(0, round(seconds*100)); h, cs = divmod(cs,360000)
    m, cs = divmod(cs,6000); s, cs = divmod(cs,100)
    return f"{h}:{m:02}:{s:02}.{cs:02}"

def ass_color(color):
    return "&H00"+color[5:7]+color[3:5]+color[1:3]+"&"

def safe_ass(text):
    # Prevent embedded ASS override commands; preserve line breaks.
    return text.replace("\\", "＼").replace("{","｛").replace("}","｝").replace("\r","").replace("\n",r"\N")

def timed_words(cue):
    split = cue["text"].split()
    words = cue.get("words",[])
    if (split and split == [w["text"] for w in words] and
            abs(cue["start"]-words[0]["start"]) <= .06 and
            abs(cue["end"]-words[-1]["end"]) <= .06):
        result = []
        for i, word in enumerate(words):
            st = max(cue["start"], min(cue["end"], word["start"]))
            en = min(cue["end"], max(st, words[i+1]["start"] if i+1<len(words) else cue["end"]))
            if i == 0: st = cue["start"]
            if en > st: result.append((i, st, en))
        if len(result)==len(split): return split, result
    # After an edit, use even estimated timings; line timing remains user-controlled.
    if not split: return [], []
    span = (cue["end"]-cue["start"])/len(split)
    return split, [(i,cue["start"]+i*span,cue["start"]+(i+1)*span) for i in range(len(split))]

def build_ass(cues, style, dimensions):
    w,h = dimensions
    factor = h / 1920
    fs = max(12, round(style["size"]*factor))
    outline = max(0, round(style["outline_width"]*factor, 2))
    margin = min(h//2-1, round(style["margin"]*factor))
    align = {"top":8, "center":5, "bottom":2}[style["position"]]
    border = 3 if style["background"] else 1
    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {w}
PlayResY: {h}
WrapStyle: 0
ScaledBorderAndShadow: yes
[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Main,{style['font']},{fs},{ass_color(style['color'])},{ass_color(style['highlight'])},{ass_color(style['outline'])},&H70000000,{-1 if style['bold'] else 0},0,0,0,100,100,0,0,{border},{outline},0,{align},{int(w*.055)},{int(w*.055)},{margin},1
[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    events = []
    def emit(a,b,text,secondary):
        if ass_time(a)==ass_time(b): return
        if secondary:
            pre = r"{\c"+ass_color(style["secondary_color"])+r"\fn"+style["secondary_font"]+r"\fs"+str(max(10,round(fs*.75)))+"}"
            text += (r"\N" if text else "")+pre+safe_ass(secondary)
        events.append(f"Dialogue: 0,{ass_time(a)},{ass_time(b)},Main,,0,0,0,,{text}")
    for c in cues:
        if style["mode"] == "static" or not c["text"].strip():
            emit(c["start"],c["end"],safe_ass(c["text"]),c["secondary"])
            continue
        words, timings = timed_words(c)
        for idx,a,b in timings:
            if style["mode"] == "pop":
                text = safe_ass(words[idx])
            else:
                text = " ".join((r"{\c"+ass_color(style["highlight"])+"}"+safe_ass(word)+r"{\c"+ass_color(style["color"])+"}" if j==idx else safe_ass(word)) for j,word in enumerate(words))
            emit(a,b,text,c["secondary"])
    return header+"\n".join(events)+"\n"

def make_srt(cues):
    return "\n\n".join(f"{i}\n{srt_time(c['start'])} --> {srt_time(c['end'])}\n"+ "\n".join(t for t in (c["text"],c["secondary"]) if t) for i,c in enumerate(cues,1))+"\n"

def make_vtt(cues):
    events = []
    for cue in cues:
        start = srt_time(cue["start"]).replace(",", ".")
        end = srt_time(cue["end"]).replace(",", ".")
        text = "\n".join(value for value in (cue["text"], cue["secondary"]) if value)
        if text:
            events.append(f"{start} --> {end}\n{text}")
    return "WEBVTT\n\n" + "\n\n".join(events) + "\n"

def render(source, folder, meta, cues, style, progress=lambda _: None,
           voiceover_path=None, voiceover_mode="replace", background_volume=0):
    require_ffmpeg()
    w,h = output_size(meta, style)
    (folder / "captions.ass").write_text(build_ass(cues,style,(w,h)),encoding="utf-8-sig")
    vf = f"scale={w}:{h}:force_original_aspect_ratio=decrease:force_divisible_by=2,pad={w}:{h}:(ow-iw)/2:(oh-ih)/2:color=black,setsar=1,ass=captions.ass"
    # Relative ASS filename avoids OS-specific filter escaping; subprocess uses no shell.
    args = ["-i", source.name]
    if voiceover_path:
        voiceover_path = Path(voiceover_path).resolve()
        if not voiceover_path.is_file():
            raise FileNotFoundError("Generated voice-over audio is not available.")
        if voiceover_mode not in {"replace","mix"}:
            raise ValueError("Invalid voice-over audio mode.")
        try:
            background_volume = float(background_volume)
        except (TypeError,ValueError,OverflowError) as exc:
            raise ValueError("Invalid background audio level.") from exc
        if not math.isfinite(background_volume) or not 0 <= background_volume <= 100:
            raise ValueError("Background audio level must be between 0 and 100 percent.")
        args += ["-i",str(voiceover_path)]
        duration = f"{meta['duration']:.3f}"
        if voiceover_mode == "mix":
            volume = background_volume / 100
            audio_filter = (
                f"[0:a]volume={volume:.3f}[background];"
                f"[1:a]volume=1[voice];"
                f"[background][voice]amix=inputs=2:duration=longest:dropout_transition=0,"
                f"apad,atrim=duration={duration}[audio]"
            )
        else:
            audio_filter = f"[1:a]apad,atrim=duration={duration}[audio]"
        args += ["-filter_complex",audio_filter,"-map","0:v:0","-map","[audio]"]
    else:
        args += ["-map","0:v:0","-map","0:a:0"]
    args += ["-vf",vf,"-c:v","libx264","-preset","veryfast","-crf","18","-pix_fmt","yuv420p",
             "-c:a","aac","-b:a","160k","-movflags","+faststart","render.tmp.mp4"]
    run_ffmpeg(args,folder,meta["duration"],progress)
    (folder/"render.tmp.mp4").replace(folder/"captioned.mp4")
    return folder/"captioned.mp4"
