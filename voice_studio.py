"""Local project history, language detection, and Edge TTS audio generation."""
from __future__ import annotations

import asyncio
import base64
from contextlib import contextmanager
import io
import json
import math
import os
import re
import shutil
import sqlite3
import subprocess
import wave
import zipfile
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path
from xml.etree import ElementTree

MAX_TEXT_CHARS = 25_000
MAX_IMPORT_BYTES = 10 * 1024 * 1024
LANGUAGE_NAMES = {
    "en": "English", "ur": "Urdu", "ps": "Pashto", "hi": "Hindi",
    "ar": "Arabic", "de": "German", "fr": "French", "es": "Spanish",
    "tr": "Turkish",
}
PRESETS = {
    "cinematic": {"rate": -5, "pitch": -2, "volume": 0},
    "documentary": {"rate": -4, "pitch": -2, "volume": 0},
    "calm": {"rate": -8, "pitch": 0, "volume": 0},
    "motivational": {"rate": 3, "pitch": 2, "volume": 0},
    "professional": {"rate": 0, "pitch": 0, "volume": 0},
    "shorts": {"rate": 8, "pitch": 1, "volume": 0},
    "educational": {"rate": -2, "pitch": 0, "volume": 0},
    "conversation": {"rate": 0, "pitch": 0, "volume": 0},
}
class EdgeTTSProvider:
    """Online Microsoft Edge speech adapter; no premium API key is used."""
    identifier = "edge"
    display_name = "Microsoft Edge TTS"

    async def list_voices(self):
        try:
            import edge_tts
        except ImportError as exc:
            raise RuntimeError("Install voice studio dependencies with pip install -r requirements.txt.") from exc
        return await asyncio.wait_for(edge_tts.list_voices(), timeout=20)

    async def synthesize(self, text, voice, settings, destination):
        try:
            import edge_tts
        except ImportError as exc:
            raise RuntimeError("Install Edge TTS with pip install -r requirements.txt.") from exc
        values = {key: f"{value:+d}{suffix}" for key, value, suffix in (
            ("rate", settings["rate"], "%"),
            ("pitch", settings["pitch"], "Hz"),
            ("volume", settings["volume"], "%"),
        )}
        communicate = edge_tts.Communicate(text, voice, **values)
        await asyncio.wait_for(communicate.save(str(destination)), timeout=120)


PROVIDERS = {EdgeTTSProvider.identifier: EdgeTTSProvider()}
LANGUAGE_LABELS = {
    "cinematic": "Cinematic Psychology", "documentary": "Deep Documentary",
    "calm": "Calm Storytelling", "motivational": "Motivational Speaker",
    "professional": "Professional Narrator", "shorts": "Energetic YouTube Shorts",
    "educational": "Educational Voice", "conversation": "Natural Conversation",
}
VOICE_CACHE = None


def detect_language(text: str, override: str | None = None) -> dict:
    if not isinstance(text, str) or not text.strip():
        raise ValueError("Enter text before detecting its language.")
    if len(text) > MAX_TEXT_CHARS:
        raise ValueError(f"Text is limited to {MAX_TEXT_CHARS:,} characters.")
    if override is not None:
        if override not in LANGUAGE_NAMES:
            raise ValueError("Unsupported language selection.")
        return {"language": override, "name": LANGUAGE_NAMES[override],
                "confidence": 1.0, "source": "manual", "needs_selection": False}

    sample = text[:6000]
    script_counts = {
        "arabic": sum("\u0600" <= char <= "\u06ff" for char in sample),
        "devanagari": sum("\u0900" <= char <= "\u097f" for char in sample),
    }
    if script_counts["devanagari"] > max(2, len(sample) * .03):
        language, confidence = "hi", .96
    elif script_counts["arabic"] > max(2, len(sample) * .03):
        pashto_markers = sum(char in "ټځڅډړږښګڼ" for char in sample)
        urdu_markers = sum(char in "ٹڈڑڑھںے" for char in sample)
        if pashto_markers:
            language, confidence = "ps", min(.95, .76 + pashto_markers * .04)
        elif urdu_markers:
            language, confidence = "ur", min(.95, .76 + urdu_markers * .035)
        else:
            try:
                from langdetect import DetectorFactory, detect_langs
                DetectorFactory.seed = 0
                candidates = detect_langs(sample)
                arabic_candidates = [item for item in candidates
                                     if item.lang in {"ar", "ur", "ps"}]
                if arabic_candidates:
                    best = arabic_candidates[0]
                    language, confidence = best.lang, float(best.prob)
                else:
                    language, confidence = "und", 0.0
            except Exception:
                language, confidence = "und", 0.0
    else:
        try:
            from langdetect import DetectorFactory, detect_langs
            DetectorFactory.seed = 0
            candidates = detect_langs(sample)
            allowed = [item for item in candidates if item.lang in LANGUAGE_NAMES]
            if not allowed:
                language, confidence = "und", 0.0
            else:
                language, confidence = allowed[0].lang, float(allowed[0].prob)
        except Exception:
            language, confidence = "und", 0.0
        if language == "und":
            latin_letters = sum(char.isalpha() and char.isascii() for char in sample)
            if latin_letters >= max(10, len(sample) * .20):
                language, confidence = "en", min(.99, .55 + latin_letters / max(len(sample), 1) * .3)
    confidence = round(confidence, 3)
    return {"language": language,
            "name": LANGUAGE_NAMES.get(language, "Uncertain"),
            "confidence": confidence,
            "source": "script analysis" if script_counts["arabic"] or script_counts["devanagari"] else "language model",
            "needs_selection": language == "und" or confidence < .55}


async def _list_voices_async():
    return await PROVIDERS["edge"].list_voices()


def list_voices():
    global VOICE_CACHE
    now = datetime.now(timezone.utc).timestamp()
    if VOICE_CACHE and now - VOICE_CACHE[0] < 900:
        return VOICE_CACHE[1]
    try:
        voices = asyncio.run(_list_voices_async())
    except Exception as exc:
        raise RuntimeError(f"Could not retrieve live Edge TTS voices: {exc}") from exc
    result = []
    for voice in voices:
        locale = voice.get("Locale", "")
        language = locale.split("-")[0].lower()
        if language not in LANGUAGE_NAMES:
            continue
        result.append({
            "id": voice["ShortName"],
            "name": voice.get("FriendlyName", voice["ShortName"]),
            "language": language,
            "locale": locale,
            "gender": voice.get("Gender", "Unknown"),
            "provider": "edge",
        })
    VOICE_CACHE = (now, result)
    return result


def validate_generation(payload: dict, voices: list[dict]) -> dict:
    if not isinstance(payload, dict):
        raise ValueError("Expected a JSON object.")
    text = payload.get("text")
    if not isinstance(text, str) or not text.strip():
        raise ValueError("Enter a script before generating voice-over.")
    if len(text) > MAX_TEXT_CHARS:
        raise ValueError(f"Script is limited to {MAX_TEXT_CHARS:,} characters.")
    language = payload.get("language")
    if language not in LANGUAGE_NAMES:
        raise ValueError("Select a supported language.")
    voice = payload.get("voice")
    selected = next((item for item in voices if item["id"] == voice), None)
    if not selected or selected["language"] != language:
        raise ValueError("The selected voice does not support this language. Choose a compatible voice.")
    preset = payload.get("preset", "professional")
    if preset not in PRESETS:
        raise ValueError("Select a valid narration preset.")
    settings = PRESETS[preset].copy()
    for key in ("rate", "pitch", "volume"):
        if key in payload:
            try:
                value = int(payload[key])
            except (TypeError, ValueError, OverflowError) as exc:
                raise ValueError(f"Invalid {key} setting.") from exc
            if not -50 <= value <= 50:
                raise ValueError(f"{key.title()} must be between -50 and 50.")
            settings[key] = value
    output_format = payload.get("format", "mp3")
    if output_format not in {"mp3", "wav"}:
        raise ValueError("Choose MP3 or WAV output.")
    try:
        sample_rate = int(payload.get("sample_rate", 44100))
        mp3_bitrate = int(payload.get("mp3_bitrate", 192))
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("Invalid audio export settings.") from exc
    if sample_rate not in {22050, 44100, 48000} or mp3_bitrate not in {128, 192, 256, 320}:
        raise ValueError("Choose a supported sample rate and MP3 bitrate.")
    try:
        sentence_pause = float(payload.get("sentence_pause", .16))
        paragraph_pause = float(payload.get("paragraph_pause", .42))
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("Pause durations must be numbers.") from exc
    if not (math.isfinite(sentence_pause) and 0 <= sentence_pause <= 1.5 and
            math.isfinite(paragraph_pause) and 0 <= paragraph_pause <= 3):
        raise ValueError("Sentence pause must be 0–1.5 seconds and paragraph pause 0–3 seconds.")
    outro = payload.get("outro", False)
    if not isinstance(outro, bool):
        raise ValueError("Invalid outro setting.")
    normalize = payload.get("normalize", False)
    trim_silence = payload.get("trim_silence", False)
    if not isinstance(normalize, bool) or not isinstance(trim_silence, bool):
        raise ValueError("Invalid audio processing option.")
    script = text.strip()
    if outro:
        outro_text = str(payload.get("outro_text", "BrainDose — Understand your mind. Understand yourself.")).strip()
        if not outro_text or len(outro_text) > 500:
            raise ValueError("Custom outro must contain 1–500 characters.")
        script += "\n\n" + outro_text
    return {
        "text": script, "language": language, "voice": voice, "preset": preset,
        "original_text": text.strip(),
        "settings": settings, "format": output_format,
        "sentence_pause": sentence_pause, "paragraph_pause": paragraph_pause,
        "normalize": normalize, "trim_silence": trim_silence,
        "sample_rate": sample_rate, "mp3_bitrate": mp3_bitrate,
        "project_name": clean_name(payload.get("project_name", "BrainDose Voice-over")),
        "episode": clean_episode(payload.get("episode", "")),
        "target_duration": clean_target_duration(payload.get("target_duration")),
    }


def clean_name(value) -> str:
    name = re.sub(r"[^\w .()-]+", "", str(value)).strip(" .")[:80]
    return name or "BrainDose Voice-over"


def clean_episode(value) -> str:
    episode = str(value).strip()
    if episode and not re.fullmatch(r"\d{1,6}", episode):
        raise ValueError("Episode number must contain up to six digits.")
    return episode.zfill(3) if episode else ""


def clean_target_duration(value):
    if value in (None, "", "custom"):
        return None
    try:
        target = int(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("Choose a valid Shorts duration.") from exc
    if not 1 <= target <= 3600:
        raise ValueError("Shorts duration target must be between 1 and 3600 seconds.")
    return target


def init_history(data_dir: Path):
    data_dir.mkdir(parents=True, exist_ok=True)
    db = data_dir / "voiceovers.sqlite3"
    with _db(db) as connection:
        connection.execute("""
            CREATE TABLE IF NOT EXISTS voice_projects (
                id TEXT PRIMARY KEY, parent_id TEXT, project_name TEXT NOT NULL,
                episode TEXT NOT NULL, script TEXT NOT NULL, language TEXT NOT NULL,
                provider TEXT NOT NULL, voice TEXT NOT NULL, settings TEXT NOT NULL,
                output_format TEXT NOT NULL, audio_mp3 TEXT, audio_wav TEXT,
                duration REAL, status TEXT NOT NULL, progress REAL NOT NULL DEFAULT 0,
                message TEXT NOT NULL DEFAULT '', results TEXT, created_at TEXT NOT NULL
            )
        """)
        connection.execute("CREATE INDEX IF NOT EXISTS idx_voice_created ON voice_projects(created_at DESC)")
    return db


def recover_interrupted(data_dir: Path):
    with _db(init_history(data_dir)) as connection:
        connection.execute("""
            UPDATE voice_projects SET status='error', message='Generation was interrupted when BrainDose stopped.'
            WHERE status IN ('queued','running')
        """)


@contextmanager
def _db(db_path):
    connection = sqlite3.connect(db_path, timeout=15)
    connection.row_factory = sqlite3.Row
    try:
        with connection:
            yield connection
    finally:
        connection.close()


def create_record(db_path, record_id, project_name, episode, script, language,
                  provider, voice, settings, output_format, parent_id=None):
    created = datetime.now(timezone.utc).isoformat()
    with _db(db_path) as connection:
        connection.execute("""
            INSERT INTO voice_projects
            (id,parent_id,project_name,episode,script,language,provider,voice,settings,
             output_format,status,progress,message,created_at)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,0,?,?)
        """, (record_id, parent_id, project_name, episode, script, language, provider,
              voice, json.dumps(settings, ensure_ascii=False), output_format,
              "queued", "Waiting for generation", created))


def update_record(db_path, record_id, **values):
    allowed = {"status", "progress", "message", "audio_mp3", "audio_wav",
               "duration", "results", "settings", "voice"}
    updates = {key: value for key, value in values.items() if key in allowed}
    for key in ("results","settings"):
        if key in updates:
            updates[key] = json.dumps(updates[key], ensure_ascii=False)
    if not updates:
        return
    assignments = ",".join(f"{key}=?" for key in updates)
    with _db(db_path) as connection:
        cursor = connection.execute(f"UPDATE voice_projects SET {assignments} WHERE id=?",
                                    [*updates.values(), record_id])
        if cursor.rowcount != 1:
            raise FileNotFoundError("Voice-over project not found.")


def record_dict(row):
    item = dict(row)
    item["settings"] = json.loads(item["settings"])
    item["results"] = json.loads(item["results"]) if item["results"] else None
    return item


def get_record(db_path, record_id):
    with _db(db_path) as connection:
        row = connection.execute("SELECT * FROM voice_projects WHERE id=?", (record_id,)).fetchone()
    if not row:
        raise FileNotFoundError("Voice-over project not found.")
    return record_dict(row)


def history(db_path, limit=100):
    with _db(db_path) as connection:
        rows = connection.execute(
            "SELECT * FROM voice_projects WHERE parent_id IS NULL ORDER BY created_at DESC LIMIT ?",
            (limit,)).fetchall()
    return [record_dict(row) for row in rows]


def delete_record(db_path, record_id, output_dir):
    record = get_record(db_path, record_id)
    if record["status"] == "running":
        raise ValueError("Wait for generation to finish before deleting this project.")
    with _db(db_path) as connection:
        rows = connection.execute(
            "SELECT id FROM voice_projects WHERE id=? OR parent_id=?", (record_id, record_id)).fetchall()
    folders = [(output_dir / row["id"]).resolve() for row in rows]
    root = output_dir.resolve()
    if any(folder.parent != root for folder in folders):
        raise ValueError("Invalid project path.")
    with _db(db_path) as connection:
        connection.executemany("DELETE FROM voice_projects WHERE id=?", [(row["id"],) for row in rows])
    for folder in folders:
        if folder.exists():
            shutil.rmtree(folder)


def split_script(text: str, sentence_pause=.16, paragraph_pause=.42, max_chars=2500):
    paragraphs = [part.strip() for part in re.split(r"\n\s*\n", text) if part.strip()]
    segments = []
    for paragraph_index, paragraph in enumerate(paragraphs):
        sentences = re.split(r"(?<=[.!?؟۔])\s+", paragraph)
        pieces = []
        for sentence in sentences:
            sentence = sentence.strip()
            if not sentence:
                continue
            if len(sentence) <= max_chars:
                pieces.append(sentence)
            else:
                words = sentence.split()
                chunk = ""
                for word in words:
                    candidate = (chunk + " " + word).strip()
                    if len(candidate) > max_chars and chunk:
                        pieces.append(chunk)
                        chunk = word
                    else:
                        chunk = candidate
                if chunk:
                    pieces.append(chunk)
        for piece_index, piece in enumerate(pieces):
            is_last = piece_index == len(pieces) - 1
            pause = 0.0
            if not is_last:
                pause = sentence_pause
            elif paragraph_index < len(paragraphs) - 1:
                pause = paragraph_pause
            segments.append((piece, pause))
    return segments


def _edge_save(text, voice, settings, destination):
    async def save():
        for attempt in range(2):
            try:
                await PROVIDERS["edge"].synthesize(text, voice, settings, destination)
                return
            except Exception:
                destination.unlink(missing_ok=True)
                if attempt:
                    raise
                await asyncio.sleep(.5)
    asyncio.run(save())


def _write_silence(path, seconds, sample_rate=44100):
    frames = max(1, round(seconds * sample_rate))
    with wave.open(str(path), "wb") as target:
        target.setnchannels(1)
        target.setsampwidth(2)
        target.setframerate(sample_rate)
        target.writeframes(b"\0\0" * frames)


def _ffmpeg_concat(segments, directory, output, settings, normalize=False,
                   trim_silence=False, sample_rate=44100, mp3_bitrate=192):
    if not shutil.which("ffmpeg"):
        raise RuntimeError("FFmpeg is required to export MP3 and WAV voice-over files.")
    inputs = []
    for index, (segment_path, pause) in enumerate(segments):
        inputs.append(segment_path)
        if pause > 0 and index < len(segments) - 1:
            silence = directory / f"silence-{index:03d}.wav"
            _write_silence(silence, pause, sample_rate)
            inputs.append(silence)
    args = ["ffmpeg", "-hide_banner", "-nostdin", "-y", "-loglevel", "error"]
    for path in inputs:
        args += ["-i", str(path)]
    filters = []
    labels = []
    for index in range(len(inputs)):
        label = f"a{index}"
        filters.append(f"[{index}:a]aresample={sample_rate},aformat=sample_fmts=fltp:channel_layouts=mono[{label}]")
        labels.append(f"[{label}]")
    audio_filters = []
    if normalize:
        audio_filters.append("loudnorm=I=-16:LRA=11:TP=-1.5")
    if trim_silence:
        audio_filters.append("silenceremove=start_periods=1:start_duration=0.1:start_threshold=-50dB:stop_periods=-1:stop_duration=1:stop_threshold=-50dB")
    filters.append("".join(labels) + f"concat=n={len(inputs)}:v=0:a=1[merged]")
    current_label = "merged"
    for index, audio_filter in enumerate(audio_filters):
        next_label = f"filtered{index}"
        filters.append(f"[{current_label}]{audio_filter}[{next_label}]")
        current_label = next_label
    args += ["-filter_complex", ";".join(filters), "-map", f"[{current_label}]"]
    if output.suffix == ".mp3":
        args += ["-c:a", "libmp3lame", "-b:a", f"{mp3_bitrate}k", "-ar", str(sample_rate),
                 "-metadata", "title=BrainDose AI Voice-over",
                 "-metadata", "artist=BrainDose AI Studio"]
    else:
        args += ["-c:a", "pcm_s16le", "-ar", str(sample_rate), "-ac", "1",
                 "-metadata", "title=BrainDose AI Voice-over",
                 "-metadata", "artist=BrainDose AI Studio"]
    args.append(str(output))
    result = subprocess.run(args, capture_output=True, text=True, timeout=600)
    if result.returncode:
        raise RuntimeError("Audio export failed: " + result.stderr[-1800:])
    if not output.is_file() or output.stat().st_size < 128:
        raise RuntimeError("The audio provider returned an empty or invalid audio file.")


def generate_audio(text, voice, language, settings, directory, sentence_pause=.16,
                   paragraph_pause=.42, normalize=False, trim_silence=False,
                   sample_rate=44100, mp3_bitrate=192, progress=lambda *_: None):
    directory.mkdir(parents=True, exist_ok=True)
    segments = split_script(text, sentence_pause, paragraph_pause)
    if not segments:
        raise ValueError("Enter a script before generating voice-over.")
    try:
        source_files = []
        for index, (part, pause) in enumerate(segments):
            source = directory / f"segment-{index:03d}.mp3"
            _edge_save(part, voice, settings, source)
            if not source.is_file() or source.stat().st_size < 128:
                raise RuntimeError(f"Voice provider returned an empty audio segment ({index + 1}).")
            source_files.append((source, pause))
            progress((index + 1) / len(segments) * 80, f"Generating speech ({index + 1}/{len(segments)})...")
        mp3 = directory / "voiceover.mp3"
        wav = directory / "voiceover.wav"
        _ffmpeg_concat(source_files, directory, mp3, settings, normalize,
                       trim_silence, sample_rate, mp3_bitrate)
        progress(90, "Preparing WAV export...")
        _ffmpeg_concat(source_files, directory, wav, settings, normalize,
                       trim_silence, sample_rate, mp3_bitrate)
        probe = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                                "-of", "default=noprint_wrappers=1:nokey=1", str(mp3)],
                               capture_output=True, text=True, timeout=20)
        if probe.returncode:
            raise RuntimeError("Could not verify the generated audio duration.")
        try:
            duration = float(probe.stdout.strip())
        except ValueError as exc:
            raise RuntimeError("Could not read the generated audio duration.") from exc
        if not math.isfinite(duration) or duration <= 0:
            raise RuntimeError("Generated audio has an invalid duration.")
        progress(100, "Voice-over ready")
        return {"mp3": mp3, "wav": wav, "duration": duration,
                "segments": len(segments), "estimated_timestamps": True}
    finally:
        for temporary in directory.glob("segment-*.mp3"):
            temporary.unlink(missing_ok=True)
        for temporary in directory.glob("silence-*.wav"):
            temporary.unlink(missing_ok=True)


class _VttText(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []

    def handle_data(self, data):
        self.parts.append(data)


def extract_text(filename: str, raw: bytes) -> str:
    if len(raw) > MAX_IMPORT_BYTES:
        raise ValueError("Imported files are limited to 10 MB.")
    suffix = Path(filename).suffix.lower()
    if suffix in {".txt", ".srt"}:
        text = raw.decode("utf-8-sig")
        if suffix == ".srt":
            text = re.sub(r"(?m)^\s*\d+\s*$", "", text)
            text = re.sub(r"(?m)^\s*(?:\d{2}:)?\d{2}:\d{2}[,.]\d{3}\s*-->\s*.*$", "", text)
    elif suffix == ".vtt":
        content = raw.decode("utf-8-sig")
        content = re.sub(r"(?m)^\s*(WEBVTT|NOTE.*|STYLE)\s*$", "", content)
        content = re.sub(r"(?m)^\s*(?:\d{2}:)?\d{2}:\d{2}[.,]\d{3}\s*-->\s*.*$", "", content)
        parser = _VttText()
        parser.feed(content)
        text = "".join(parser.parts)
    elif suffix == ".docx":
        try:
            with zipfile.ZipFile(io.BytesIO(raw)) as archive:
                document = archive.getinfo("word/document.xml")
                if document.file_size > 20 * 1024 * 1024:
                    raise ValueError("DOCX document text exceeds the import limit.")
                xml = ElementTree.fromstring(archive.read(document))
        except (zipfile.BadZipFile, KeyError, ElementTree.ParseError) as exc:
            raise ValueError("Could not read this DOCX file.") from exc
        namespaces = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
        text = "\n".join("".join(node.itertext()) for node in xml.findall(".//w:p", namespaces))
    else:
        raise ValueError("Supported text imports: TXT, SRT, VTT and DOCX.")
    text = re.sub(r"<[^>]*>", "", text)
    text = "\n".join(line.strip() for line in text.splitlines() if line.strip())
    if not text:
        raise ValueError("No readable text was found in the imported file.")
    if len(text) > MAX_TEXT_CHARS:
        raise ValueError(f"Imported text exceeds the {MAX_TEXT_CHARS:,}-character limit.")
    return text


def ocr_image(filename: str, raw: bytes, language: str | None = None) -> str:
    if len(raw) > MAX_IMPORT_BYTES:
        raise ValueError("Images are limited to 10 MB.")
    if Path(filename).suffix.lower() not in {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff"}:
        raise ValueError("Supported OCR images: PNG, JPG, WEBP, BMP and TIFF.")
    if shutil.which("tesseract") is None:
        raise RuntimeError("Install Tesseract OCR and add it to PATH to extract text from images.")
    try:
        from PIL import Image
        import pytesseract
        Image.MAX_IMAGE_PIXELS = 25_000_000
        image = Image.open(io.BytesIO(raw))
        image.verify()
        image = Image.open(io.BytesIO(raw)).convert("RGB")
        tesseract_languages = {
            "en":"eng","ur":"urd","ps":"pus","hi":"hin","ar":"ara",
            "de":"deu","fr":"fra","es":"spa","tr":"tur",
        }
        lang = tesseract_languages.get(language or "en")
        if not lang:
            raise ValueError("Select a supported OCR language.")
        if lang not in pytesseract.get_languages(config=""):
            raise RuntimeError(f"Tesseract language data '{lang}' is not installed. Install the matching traineddata file.")
        text = pytesseract.image_to_string(image, lang=lang, timeout=30)
    except Exception as exc:
        raise RuntimeError(f"Could not extract text from this image: {exc}") from exc
    if not text.strip():
        raise ValueError("No text was detected in the image.")
    return text.strip()[:MAX_TEXT_CHARS]
