# BrainDose AI Studio

A local Python web application for turning spoken video into editable captions and captioned MP4. Video uploads, transcription and rendering stay on your computer. The optional AI Voice Studio is separate: when you request speech generation, your script is sent to Microsoft Edge TTS online; details and limitations are documented below.

## Quick start — Windows 10/11

1. Install **64-bit Python 3.12** from https://www.python.org/downloads/ (select “Add Python to PATH”). Python 3.10–3.12 recommended.
2. Install a full FFmpeg build with **ffmpeg**, **ffprobe**, **libass** and **libx264**. A common Windows installation command in PowerShell is:

       winget install --id Gyan.FFmpeg -e

   Alternatively see https://ffmpeg.org/download.html. Add the extracted FFmpeg bin directory to PATH. Open a **new** terminal after installation and verify:

       ffmpeg -version
       ffprobe -version
       ffmpeg -filters | findstr "ass"
       ffmpeg -encoders | findstr "libx264"

3. Extract the ZIP into a folder (do not run from inside the ZIP).
4. Double click **start_windows.bat**. It creates a virtual environment, installs dependencies, and opens your local browser. The first installation requires internet.
5. If the browser does not open automatically, go to **http://127.0.0.1:8765**.

### Manual setup (PowerShell)

Open a terminal in the extracted directory:

    py -3.12 -m venv .venv
    .\.venv\Scripts\python.exe -m pip install --upgrade pip
    .\.venv\Scripts\python.exe -m pip install -r requirements.txt
    .\.venv\Scripts\python.exe app.py

If port 8765 is occupied, use app.py --port 8766.

### Linux / macOS

Install Python and a full FFmpeg package using your system's package manager, then:

    python3 -m venv .venv
    source .venv/bin/activate
    python -m pip install -r requirements.txt
    python app.py

## Create your first BrainDose Short

1. Click **New video** or drag a video into the preview. Supported inputs: MP4, MOV, MKV, AVI, WEBM, M4V, up to 1 GB each. The source needs an audio stream. A browser-compatible proxy is generated when necessary.
2. Choose the **spoken language** (Auto, English, Urdu, Pashto), the model, and CPU. Try Small first, or Base on a slower machine. On first use Faster-Whisper downloads the model into its local model cache. Later usage can be offline if dependencies and the model are installed.
3. Click **Generate captions**. The app transcribes speech with word timestamps and groups it into short captions. Wait for progress to finish. Transcription runs locally.
4. Correct spelling and adjust start/end times in the editor. Use Seek to jump to a caption. Add the second-language line manually (for example, English voiceover with Urdu subtitles). **This version transcribes the spoken language; it does not automatically translate into Urdu or Pashto.** Copy in a translation you have prepared.
5. Choose the BrainDose gold preset, Clean white, or Creator green. Customize font, size, text color, active word color, outline thickness, background, bold, position and margins. Select line, highlight, or one-word display. Original ASR timings are used for untouched captions; edited text or materially changed line timings use estimated, equally spaced word timings. The live preview is approximate.
6. Select **Vertical 1080 × 1920** for Shorts, Square 1080 × 1080, or Original (longest edge capped at 1920). The vertical/square mode fits the original frame with black padding, not destructive cropping.
7. Click **Save edits**, then **Render captioned MP4**. When the task finishes, click **Download MP4**. The video contains burned-in captions and audio, encoded H.264/AAC. Download SRT, VTT, TXT, ASS or JSON separately: the subtitle files contain both lines if you filled the secondary caption.
8. Reopen projects using the project selector. Delete a project to permanently remove its local uploaded video, generated files, and subtitle data.

## AI Voice Studio

Open the **AI Voice Studio** tab to type or paste narration, import TXT/SRT/VTT/DOCX, OCR an image, or import caption text from a video project. Language detection keeps the script unchanged; Urdu and Pashto are distinguished using script-specific letters and uncertain results require manual selection. The supported voice list is fetched from the active provider at runtime, so unavailable voices are not substituted.

The configured provider is **Microsoft Edge TTS** through the `edge-tts` package. It works without an API key but is an online service: when you request generation, the script is sent to Microsoft. Service availability, permitted use, throttling and terms are controlled by Microsoft; this app does not promise a commercial license or service SLA. No OpenAI, Azure or ElevenLabs key/provider is configured. Edge voices currently include Urdu and Pashto voices when returned by the live service. No offline TTS provider is configured, so voice generation needs network access.

The provider supports its advertised voice, language, rate, pitch and volume controls; the named narration presets set these supported prosody values and do not claim to control emotion. Text is split at sentence/paragraph boundaries, pauses can be added, and generated MP3 is encoded at the selected bitrate (default 192 kbps). WAV is mono PCM 16-bit. Output sample rate defaults to 44.1 kHz; selecting a higher rate does not improve the voice source quality. Optional loudness normalization and silence trimming are applied by FFmpeg. Shorts duration is estimated before generation and actual duration is reported afterward; scripts are never shortened automatically.

Completed voice-overs and project history are stored locally under `projects/voiceovers/` with metadata in `voiceovers.sqlite3`. Multilingual batches create independent English, Urdu and Pashto records and can download available MP3s individually or as a ZIP. Failed language jobs report their own status; a missing compatible voice is not replaced with a different language.

Image OCR uses local Tesseract. Install Tesseract and the traineddata for each language you need, then ensure `tesseract` is on PATH. The Python wrapper and Pillow are installed with the project requirements; OCR is not sent to an external service. For example, on Windows install Tesseract OCR and the relevant language packs using the installer at https://github.com/UB-Mannheim/tesseract/wiki; on Debian/Ubuntu install `tesseract-ocr` plus packages such as `tesseract-ocr-eng`, `tesseract-ocr-urd`, and `tesseract-ocr-pus`.

The optional `.env` file is loaded from the project directory (copy `.env.example` to `.env`). It supports `BRAINDOSE_DATA`, `BRAINDOSE_MAX_UPLOAD_MB`, and `BRAINDOSE_MAX_DURATION_SECONDS`. Environment variables already set in the process take precedence. No paid-service credentials are read or needed by the configured Edge provider. Keep real credentials only in an untracked local `.env` or a hosting provider's secret manager; never place them in `.env.example`, frontend code, commits, issues, or logs. Local `.env`, projects, databases, generated media, virtual environments, and the duplicate nested source tree are ignored by Git. See [.github/SECURITY.md](.github/SECURITY.md) for reporting and handling guidance.

## Urdu and Pashto

Speech recognition quality depends on the recording, dialect and model. You must proofread both languages. Use an installed Unicode font with Arabic-script coverage; Noto Sans Arabic, Noto Naskh Arabic, or Noto Nastaliq Urdu are possible choices. Download fonts from https://fonts.google.com/ and install them through the operating system. Set the matching font family in the editor. A font must be available to both the browser and FFmpeg/libass; if text is broken or missing, try a different font or a full FFmpeg build with libass complex-text support. Exact appearance differs with the font and rendering platform. Highlight styling for right-to-left text may also render differently from the preview.

## Model and device settings

- CPU (int8): works without an NVIDIA GPU; speed depends on your PC.
- Tiny/Base: quickest to test, generally lower accuracy.
- Small: balanced default.
- Medium/Large-v3: larger downloads, memory requirements and longer CPU processing.
- Turbo: faster large-model variant with a relatively large download.
- CUDA: optional, only if a compatible NVIDIA card, CUDA/cuDNN libraries, CTranslate2 and drivers are installed. If it fails, select CPU.

The initial download can take several minutes or longer. The app's inference uses Faster-Whisper (https://github.com/SYSTRAN/faster-whisper); GPU requirements are described in its documentation. Models and dependencies are not bundled in this archive. No paid API key is required.

## Project structure

- app.py — standard-library HTTP server, upload, local project persistence, job queue, caption and voice APIs.
- caption_engine.py — model adapter, chunking, subtitle timing, validation, ASS/SRT generation and FFmpeg rendering.
- voice_studio.py — language detection, live Edge TTS voice discovery, audio generation/export, OCR/text import and SQLite voice-over history.
- web/index.html, web/style.css, web/studio.js — responsive editing interface and live preview.
- web/voice.js — AI Voice Studio interface, audio preview, batch and history controls.
- requirements.txt — Faster-Whisper, compatible PyAV, Edge TTS, language detection and OCR wrapper dependencies.
- start_windows.bat — Windows launcher.
- tests/test_studio.py — unit tests and real FFmpeg/HTTP integration test.

The server binds only to 127.0.0.1; no account system or multi-user internet hosting is included. Projects are saved under projects/ next to app.py (or an alternative path specified by the BRAINDOSE_DATA environment variable). Video files can be large, so check disk space. Stop the server with Ctrl+C after jobs finish. Use only media you own or have permission to edit and publish.

Upload and duration limits can be adjusted before starting the server with `BRAINDOSE_MAX_UPLOAD_MB` (default `1024`) and `BRAINDOSE_MAX_DURATION_SECONDS` (default `3600`). The app checks duration and audio/video streams during FFprobe validation, and displays the detected resolution, aspect ratio, frame rate and duration.

## Tests

Run:

    python -m unittest discover -s tests -v

Run the unit tests with `.\.venv\Scripts\python.exe -m unittest discover -s tests -v` on Windows, or `python -m unittest discover -s tests -v` elsewhere. Also run `node --check web\studio.js` and `node --check web\voice.js`. The FFmpeg-dependent tests verify caption rendering and voice audio merge/export. Edge voice discovery and short synthesis require network access; OCR requires the external Tesseract executable and matching language data. Speech recognition and generated speech should be reviewed before publishing.

## Troubleshooting

- 'ffmpeg missing': install it, add its bin folder to PATH, reopen terminal.
- AI Voice Studio cannot list voices: check internet access to Microsoft's Edge TTS service and restart the app.
- Image OCR says language data is missing: install the matching Tesseract traineddata (for example `eng`, `urd`, or `pus`).
- Voice generation says no compatible voice: select a language for which the provider currently lists a voice; no cross-language voice substitution is performed.
- 'No module named faster_whisper': use the virtual environment and reinstall requirements.
- Model download error: connect to the internet and verify that Hugging Face/model hosting is reachable.
- CUDA error: switch to CPU and retry.
- No captions generated: verify audible speech; try manually choosing the language or a different model.
- Captions overlap: change the end time of the preceding cue or start time of the next cue.
- Render error mentioning ASS or H.264: install a full FFmpeg build containing libass and libx264.
- Preview works but exported style looks different: install the selected font and review the rendered MP4; the browser preview is a close approximation, not the rendering engine.
