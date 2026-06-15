"""
ClearVoice Transcription Service
---------------------------------
FastAPI microservice that:
  1. Receives a transcription job (file_id, storage_key) via POST /transcribe
  2. Downloads the audio from S3 / MinIO
  3. Runs OpenAI Whisper for speech-to-text
  4. Runs pyannote.audio for speaker diarization
  5. Merges the two outputs into speaker-labelled segments
  6. POSTs the result back to the ClearVoice .NET API

CPU / GPU switch
-----------------
Set the DEVICE environment variable:
  DEVICE=cpu        → runs on CPU (default, works everywhere)
  DEVICE=cuda:0     → runs on the first NVIDIA GPU
  DEVICE=mps        → runs on Apple Silicon GPU (experimental)

Model:
  Whisper medium (244M params) — good balance of accuracy and speed.
  Models are baked into the Docker image via COPY models/ at build time.
  Run download_models.py before building.
"""

import os
import logging
import tempfile
import json
import time
from pathlib import Path

import boto3
import requests
import torch
import whisper
from pyannote.audio import Pipeline
from fastapi import FastAPI, HTTPException, BackgroundTasks
from fastapi.responses import JSONResponse
from pydantic import BaseModel

# ── Logging ───────────────────────────────────────────────────────────────────
logging.basicConfig(
    level=logging.INFO,
    format='{"time":"%(asctime)s","level":"%(levelname)s","msg":"%(message)s"}',
)
log = logging.getLogger("transcription")

# ── Configuration ──────────────────────────────────────────────────────────────
DEVICE            = os.environ.get("DEVICE", "cpu")
WHISPER_MODEL     = os.environ.get("WHISPER_MODEL", "medium")  # tiny/base/small/medium/large
HF_TOKEN          = os.environ.get("HF_TOKEN", "")            # Hugging Face token for pyannote
API_CALLBACK_URL  = os.environ.get("API_CALLBACK_URL", "http://api:5000")
API_INTERNAL_KEY  = os.environ.get("API_INTERNAL_KEY", "dev-internal-key")

# S3 / MinIO config
S3_ENDPOINT   = os.environ.get("S3_ENDPOINT", "")             # empty = real AWS
S3_BUCKET     = os.environ.get("S3_BUCKET", "clearvoice-recordings")
S3_REGION     = os.environ.get("S3_REGION", "us-east-1")
AWS_ACCESS_KEY = os.environ.get("AWS_ACCESS_KEY_ID", "")
AWS_SECRET_KEY = os.environ.get("AWS_SECRET_ACCESS_KEY", "")

log.info(f"Starting transcription service: device={DEVICE} model={WHISPER_MODEL}")

# ── Model loading ──────────────────────────────────────────────────────────────
# Models are loaded once at startup so they're warm for every request.
# On CPU this takes ~10–30 s; on GPU ~5 s.

log.info("Loading Whisper model…")
# WHISPER_CACHE_DIR is set to /app/models/whisper in the Docker image.
# whisper.load_model() checks this directory before attempting any download.
# Locally (outside Docker) it falls back to ~/.cache/whisper as usual.
_whisper_cache = os.environ.get("WHISPER_CACHE_DIR", "")
_whisper_model = whisper.load_model(
    WHISPER_MODEL,
    device=DEVICE,
    download_root=_whisper_cache if _whisper_cache else None,
)
log.info(f"Whisper '{WHISPER_MODEL}' loaded on {DEVICE}")

_diarization_pipeline = None
if HF_TOKEN:
    try:
        log.info("Loading pyannote speaker diarization pipeline…")
        # HF_HOME / HUGGINGFACE_HUB_CACHE point at /app/models/huggingface in
        # the Docker image. TRANSFORMERS_OFFLINE=1 prevents any network calls.
        # use_auth_token is still accepted for local dev runs outside Docker
        # where the model isn't pre-downloaded.
        _diarization_pipeline = Pipeline.from_pretrained(
            "pyannote/speaker-diarization-3.1",
            use_auth_token=HF_TOKEN if HF_TOKEN else True,
        )
        _diarization_pipeline = _diarization_pipeline.to(torch.device(DEVICE))
        log.info("pyannote pipeline loaded")
    except Exception as e:
        log.error(f"Failed to load pyannote pipeline: {e}. Diarization disabled.")
else:
    log.warning("HF_TOKEN not set — speaker diarization disabled. Transcription will run without speaker labels.")

# ── S3 client ─────────────────────────────────────────────────────────────────
_s3_kwargs: dict = {
    "region_name": S3_REGION,
}
if S3_ENDPOINT:
    _s3_kwargs["endpoint_url"] = S3_ENDPOINT
if AWS_ACCESS_KEY and AWS_SECRET_KEY:
    _s3_kwargs["aws_access_key_id"] = AWS_ACCESS_KEY
    _s3_kwargs["aws_secret_access_key"] = AWS_SECRET_KEY

_s3 = boto3.client("s3", **_s3_kwargs)

# ── FastAPI app ────────────────────────────────────────────────────────────────
app = FastAPI(title="ClearVoice Transcription Service", version="1.0.0")


class TranscribeRequest(BaseModel):
    file_id: str        # UUID of the AudioFile record
    storage_key: str    # S3 key, e.g. MCH-00142/uuid_filename.mp3
    language: str = "en"


class TranscriptSegment(BaseModel):
    start_seconds: float
    end_seconds: float
    speaker: str        # "Speaker 1", "Speaker 2", … or "Unknown"
    text: str


class TranscriptResult(BaseModel):
    file_id: str
    status: str         # "completed" | "failed"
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
        "diarization": _diarization_pipeline is not None,
    }


@app.post("/transcribe", status_code=202)
async def transcribe(req: TranscribeRequest, background_tasks: BackgroundTasks):
    """
    Accept a transcription request and process it asynchronously.
    The result is POSTed back to the .NET API via the callback URL.
    Returns 202 Accepted immediately.
    """
    log.info(f"Queued transcription: file_id={req.file_id} key={req.storage_key}")
    background_tasks.add_task(_run_transcription, req)
    return {"accepted": True, "file_id": req.file_id}


# ── Core transcription logic ───────────────────────────────────────────────────

def _run_transcription(req: TranscribeRequest) -> None:
    """Download, transcribe, diarize, and POST result back to the API."""
    started = time.time()
    log.info(f"Transcription started: file_id={req.file_id}")

    with tempfile.TemporaryDirectory() as tmpdir:
        audio_path = Path(tmpdir) / "audio.mp3"

        # 1. Download from S3 / MinIO
        try:
            _s3.download_file(S3_BUCKET, req.storage_key, str(audio_path))
            log.info(f"Downloaded {req.storage_key} → {audio_path} ({audio_path.stat().st_size} bytes)")
        except Exception as e:
            log.error(f"Download failed for {req.storage_key}: {e}")
            _post_callback(TranscriptResult(
                file_id=req.file_id, status="failed",
                full_text="", segments=[], model=WHISPER_MODEL,
                device=DEVICE, duration_seconds=0, error=f"Download failed: {e}",
            ))
            return

        # 2. Whisper transcription
        try:
            log.info("Running Whisper…")
            whisper_result = _whisper_model.transcribe(
                str(audio_path),
                language=req.language,
                verbose=False,
                word_timestamps=True,
            )
            whisper_segments = whisper_result.get("segments", [])
            log.info(f"Whisper produced {len(whisper_segments)} segments")
        except Exception as e:
            log.error(f"Whisper failed: {e}")
            _post_callback(TranscriptResult(
                file_id=req.file_id, status="failed",
                full_text="", segments=[], model=WHISPER_MODEL,
                device=DEVICE, duration_seconds=time.time() - started,
                error=f"Transcription failed: {e}",
            ))
            return

        # 3. Speaker diarization (optional — skipped when HF_TOKEN not set)
        speaker_map: dict[tuple[float, float], str] = {}
        if _diarization_pipeline is not None:
            try:
                log.info("Running speaker diarization…")
                diarization = _diarization_pipeline(str(audio_path))
                for turn, _, speaker in diarization.itertracks(yield_label=True):
                    speaker_map[(round(turn.start, 2), round(turn.end, 2))] = _label(speaker)
                log.info(f"Diarization found {len(set(speaker_map.values()))} speakers")
            except Exception as e:
                log.warning(f"Diarization failed (transcription will continue without speaker labels): {e}")

        # 4. Merge Whisper segments with speaker labels
        segments: list[TranscriptSegment] = []
        full_text_parts: list[str] = []

        for seg in whisper_segments:
            start = float(seg["start"])
            end   = float(seg["end"])
            text  = seg["text"].strip()
            speaker = _find_speaker(start, end, speaker_map)

            segments.append(TranscriptSegment(
                start_seconds=start,
                end_seconds=end,
                speaker=speaker,
                text=text,
            ))
            full_text_parts.append(f"[{_fmt_time(start)}] {speaker}: {text}")

        duration = time.time() - started
        log.info(f"Transcription complete: {len(segments)} segments in {duration:.1f}s")

        _post_callback(TranscriptResult(
            file_id=req.file_id,
            status="completed",
            full_text="\n".join(full_text_parts),
            segments=segments,
            model=WHISPER_MODEL,
            device=DEVICE,
            duration_seconds=duration,
        ))


def _find_speaker(start: float, end: float, speaker_map: dict) -> str:
    """Find the speaker whose diarization turn has the most overlap with this segment."""
    if not speaker_map:
        return "Unknown"
    mid = (start + end) / 2
    best_speaker = "Unknown"
    best_overlap = 0.0
    for (s, e), spk in speaker_map.items():
        overlap = max(0.0, min(end, e) - max(start, s))
        if overlap > best_overlap:
            best_overlap = overlap
            best_speaker = spk
    return best_speaker


def _label(raw: str) -> str:
    """Convert pyannote speaker ID (SPEAKER_00) to human-readable label."""
    try:
        idx = int(raw.split("_")[-1]) + 1
        return f"Speaker {idx}"
    except (ValueError, IndexError):
        return raw


def _fmt_time(seconds: float) -> str:
    """Format seconds as MM:SS."""
    m, s = divmod(int(seconds), 60)
    return f"{m:02d}:{s:02d}"


def _post_callback(result: TranscriptResult) -> None:
    """POST the transcript result back to the .NET API."""
    url = f"{API_CALLBACK_URL}/api/internal/transcription/callback"
    headers = {
        "Content-Type": "application/json",
        "X-Internal-Key": API_INTERNAL_KEY,
    }
    try:
        resp = requests.post(url, json=result.model_dump(), headers=headers, timeout=30)
        resp.raise_for_status()
        log.info(f"Callback delivered: file_id={result.file_id} status={result.status}")
    except Exception as e:
        log.error(f"Callback failed for file_id={result.file_id}: {e}")
