"""
ClearVoice Transcription Service
---------------------------------
FastAPI microservice using faster-whisper (CTranslate2 engine) + pyannote.audio.

Why faster-whisper instead of openai-whisper:
  - Pre-built wheels for Mac ARM64 and Linux — no Rust compiler needed
  - 4x faster on CPU with int8 quantisation, identical accuracy
  - Same model sizes (tiny / base / small / medium / large)

Flow:
  1. Receives POST /transcribe (file_id, storage_key)
  2. Downloads audio from S3 / MinIO
  3. Runs faster-whisper for speech-to-text with word timestamps
  4. Runs pyannote.audio for speaker diarization
  5. Merges outputs into speaker-labelled segments
  6. POSTs result back to the .NET API callback endpoint

CPU / GPU switch
-----------------
  DEVICE=cpu        → CPU with int8 quantisation (default)
  DEVICE=cuda:0     → NVIDIA GPU with float16
  DEVICE=mps        → Apple Silicon GPU (experimental, float32 only)

Models are baked into the Docker image — no download on container start.
Run setup_venv.sh (or download_models.py) before `docker compose build`.
"""

import os
import logging
import tempfile
import time
from pathlib import Path

import boto3
import requests
import torch
from faster_whisper import WhisperModel
from pyannote.audio import Pipeline
from fastapi import FastAPI, BackgroundTasks
from pydantic import BaseModel

# ── Logging ───────────────────────────────────────────────────────────────────
logging.basicConfig(
    level=logging.INFO,
    format='{"time":"%(asctime)s","level":"%(levelname)s","msg":"%(message)s"}',
)
log = logging.getLogger("transcription")

# ── Configuration ──────────────────────────────────────────────────────────────
DEVICE            = os.environ.get("DEVICE", "cpu")
WHISPER_MODEL     = os.environ.get("WHISPER_MODEL", "medium")
HF_TOKEN          = os.environ.get("HF_TOKEN", "")
API_CALLBACK_URL  = os.environ.get("API_CALLBACK_URL", "http://api:5000")
API_INTERNAL_KEY  = os.environ.get("API_INTERNAL_KEY", "dev-internal-key")

# Baked-in model paths (set as ENV in Dockerfile)
WHISPER_CACHE_DIR = os.environ.get("WHISPER_CACHE_DIR", "")
HF_HOME           = os.environ.get("HF_HOME", "")

# S3 / MinIO
S3_ENDPOINT    = os.environ.get("S3_ENDPOINT", "")
S3_BUCKET      = os.environ.get("S3_BUCKET", "clearvoice-recordings")
S3_REGION      = os.environ.get("S3_REGION", "us-east-1")
AWS_ACCESS_KEY = os.environ.get("AWS_ACCESS_KEY_ID", "")
AWS_SECRET_KEY = os.environ.get("AWS_SECRET_ACCESS_KEY", "")

log.info(f"Starting: device={DEVICE} model={WHISPER_MODEL}")

# ── Compute type by device ────────────────────────────────────────────────────
# int8 on CPU gives 4x speedup with negligible accuracy loss.
# float16 on GPU is the standard high-accuracy setting.
# mps (Apple Silicon GPU) only supports float32.
def _compute_type() -> str:
    if DEVICE.startswith("cuda"):
        return "float16"
    if DEVICE == "mps":
        return "float32"
    return "int8"

# ── Load faster-whisper ───────────────────────────────────────────────────────
log.info(f"Loading faster-whisper '{WHISPER_MODEL}' model (compute={_compute_type()})…")
_whisper_model = WhisperModel(
    WHISPER_MODEL,
    device=DEVICE if DEVICE != "mps" else "cpu",  # faster-whisper doesn't support mps natively
    compute_type=_compute_type(),
    # When WHISPER_CACHE_DIR is set (baked-in Docker image), load from there.
    # Otherwise faster-whisper downloads to ~/.cache/huggingface/hub automatically.
    download_root=WHISPER_CACHE_DIR if WHISPER_CACHE_DIR else None,
)
log.info(f"faster-whisper '{WHISPER_MODEL}' loaded on {DEVICE}")

# ── Load pyannote speaker diarization ─────────────────────────────────────────
_diarization_pipeline = None
if HF_TOKEN or os.environ.get("TRANSFORMERS_OFFLINE", "") == "1":
    try:
        log.info("Loading pyannote speaker diarization pipeline…")
        # Use huggingface_hub login so from_pretrained() needs no token kwarg.
        # This avoids the use_auth_token vs token incompatibility across versions.
        # In Docker (TRANSFORMERS_OFFLINE=1) no network call is made — models
        # are loaded from the baked-in /app/models/huggingface directory.
        if HF_TOKEN:
            from huggingface_hub import login as hf_login
            hf_login(token=HF_TOKEN, add_to_git_credential=False)
        _diarization_pipeline = Pipeline.from_pretrained(
            "pyannote/speaker-diarization-3.1",
        )
        _diarization_pipeline = _diarization_pipeline.to(torch.device(
            "cpu" if DEVICE == "mps" else DEVICE
        ))
        log.info("pyannote pipeline loaded")
    except Exception as e:
        log.warning(f"pyannote load failed — diarization disabled: {e}")
else:
    log.warning("HF_TOKEN not set and not in offline mode — diarization disabled.")

# ── S3 client ─────────────────────────────────────────────────────────────────
_s3_kwargs: dict = {"region_name": S3_REGION}
if S3_ENDPOINT:
    _s3_kwargs["endpoint_url"] = S3_ENDPOINT
if AWS_ACCESS_KEY and AWS_SECRET_KEY:
    _s3_kwargs["aws_access_key_id"]     = AWS_ACCESS_KEY
    _s3_kwargs["aws_secret_access_key"] = AWS_SECRET_KEY
_s3 = boto3.client("s3", **_s3_kwargs)

# ── FastAPI ───────────────────────────────────────────────────────────────────
app = FastAPI(title="ClearVoice Transcription Service", version="1.0.0")


class TranscribeRequest(BaseModel):
    file_id: str
    storage_key: str
    language: str = "en"


class TranscriptSegment(BaseModel):
    start_seconds: float
    end_seconds: float
    speaker: str
    text: str


class TranscriptResult(BaseModel):
    file_id: str
    status: str
    full_text: str
    segments: list[TranscriptSegment]
    model: str
    device: str
    duration_seconds: float
    error: str | None = None


@app.get("/health")
def health():
    return {
        "status": "healthy",
        "device": DEVICE,
        "whisper_model": WHISPER_MODEL,
        "compute_type": _compute_type(),
        "diarization": _diarization_pipeline is not None,
    }


@app.post("/transcribe", status_code=202)
async def transcribe(req: TranscribeRequest, background_tasks: BackgroundTasks):
    """Accept a transcription job and process it asynchronously (returns 202 immediately)."""
    log.info(f"Queued: file_id={req.file_id} key={req.storage_key}")
    background_tasks.add_task(_run_transcription, req)
    return {"accepted": True, "file_id": req.file_id}


# ── Core transcription logic ───────────────────────────────────────────────────

def _run_transcription(req: TranscribeRequest) -> None:
    started = time.time()
    log.info(f"Transcription started: file_id={req.file_id}")

    with tempfile.TemporaryDirectory() as tmpdir:
        audio_path = Path(tmpdir) / "audio.mp3"

        # 1. Download from S3 / MinIO
        try:
            _s3.download_file(S3_BUCKET, req.storage_key, str(audio_path))
            log.info(f"Downloaded {req.storage_key} ({audio_path.stat().st_size:,} bytes)")
        except Exception as e:
            log.error(f"Download failed: {e}")
            _post_callback(TranscriptResult(
                file_id=req.file_id, status="failed",
                full_text="", segments=[], model=WHISPER_MODEL,
                device=DEVICE, duration_seconds=0, error=f"Download failed: {e}",
            ))
            return

        # 2. Transcribe with faster-whisper
        # Returns a generator of Segment objects with word-level timestamps.
        try:
            log.info("Running faster-whisper…")
            segments_gen, info = _whisper_model.transcribe(
                str(audio_path),
                language=req.language,
                beam_size=5,
                word_timestamps=True,
                vad_filter=True,          # skip silent sections — speeds up processing
                vad_parameters={"min_silence_duration_ms": 500},
            )
            # Materialise the generator (lazy — must consume to get segments)
            whisper_segments = list(segments_gen)
            log.info(f"faster-whisper: {len(whisper_segments)} segments, "
                     f"language={info.language} ({info.language_probability:.0%})")
        except Exception as e:
            log.error(f"Transcription failed: {e}")
            _post_callback(TranscriptResult(
                file_id=req.file_id, status="failed",
                full_text="", segments=[], model=WHISPER_MODEL,
                device=DEVICE, duration_seconds=time.time() - started,
                error=f"Transcription failed: {e}",
            ))
            return

        # 3. Speaker diarization
        speaker_map: dict[tuple[float, float], str] = {}
        if _diarization_pipeline is not None:
            try:
                log.info("Running speaker diarization…")
                diarization = _diarization_pipeline(str(audio_path))
                for turn, _, speaker in diarization.itertracks(yield_label=True):
                    speaker_map[(round(turn.start, 2), round(turn.end, 2))] = _label(speaker)
                log.info(f"Diarization: {len(set(speaker_map.values()))} speaker(s)")
            except Exception as e:
                log.warning(f"Diarization failed (continuing without speaker labels): {e}")

        # 4. Merge: assign speaker to each Whisper segment by overlap
        result_segments: list[TranscriptSegment] = []
        full_text_parts: list[str] = []

        for seg in whisper_segments:
            text    = seg.text.strip()
            start   = float(seg.start)
            end     = float(seg.end)
            speaker = _find_speaker(start, end, speaker_map)

            result_segments.append(TranscriptSegment(
                start_seconds=start,
                end_seconds=end,
                speaker=speaker,
                text=text,
            ))
            full_text_parts.append(f"[{_fmt_time(start)}] {speaker}: {text}")

        duration = time.time() - started
        log.info(f"Complete: {len(result_segments)} segments in {duration:.1f}s")

        _post_callback(TranscriptResult(
            file_id=req.file_id,
            status="completed",
            full_text="\n".join(full_text_parts),
            segments=result_segments,
            model=WHISPER_MODEL,
            device=DEVICE,
            duration_seconds=duration,
        ))


def _find_speaker(start: float, end: float, speaker_map: dict) -> str:
    if not speaker_map:
        return "Unknown"
    best_speaker, best_overlap = "Unknown", 0.0
    for (s, e), spk in speaker_map.items():
        overlap = max(0.0, min(end, e) - max(start, s))
        if overlap > best_overlap:
            best_overlap, best_speaker = overlap, spk
    return best_speaker


def _label(raw: str) -> str:
    try:
        return f"Speaker {int(raw.split('_')[-1]) + 1}"
    except (ValueError, IndexError):
        return raw


def _fmt_time(seconds: float) -> str:
    m, s = divmod(int(seconds), 60)
    return f"{m:02d}:{s:02d}"


def _post_callback(result: TranscriptResult) -> None:
    url     = f"{API_CALLBACK_URL}/api/internal/transcription/callback"
    headers = {"Content-Type": "application/json", "X-Internal-Key": API_INTERNAL_KEY}
    try:
        resp = requests.post(url, json=result.model_dump(), headers=headers, timeout=30)
        resp.raise_for_status()
        log.info(f"Callback delivered: file_id={result.file_id} status={result.status}")
    except Exception as e:
        log.error(f"Callback failed for file_id={result.file_id}: {e}")
