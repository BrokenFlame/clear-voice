# ── ClearVoice Transcription Service ─────────────────────────────────────────
#
# BEFORE building, download the models:
#   cd transcription-service
#   bash setup_venv.sh          (recommended — creates venv + downloads)
#   # or: python download_models.py --hf-token <token>
#
# CPU build (default):
#   docker compose build transcription
#
# GPU build (NVIDIA CUDA 12.1):
#   docker compose build transcription \
#     --build-arg TORCH_INDEX_URL=https://download.pytorch.org/whl/cu121
#
# Switch CPU → GPU at runtime: set DEVICE=cuda:0 (no rebuild needed if you
# used the GPU TORCH_INDEX_URL above).
# ─────────────────────────────────────────────────────────────────────────────

# ══ Stage 1: deps ════════════════════════════════════════════════════════════
FROM python:3.11-slim AS deps

# CPU by default. For GPU pass:
#   --build-arg TORCH_INDEX_URL=https://download.pytorch.org/whl/cu121
ARG TORCH_INDEX_URL=https://download.pytorch.org/whl/cpu

RUN apt-get update && apt-get install -y --no-install-recommends \
      ffmpeg \
      curl \
      build-essential \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /install

# PyTorch — installed from the official wheel index so the correct CPU or GPU
# variant is fetched. No version pin: pip picks the latest compatible with
# Python 3.11. Separate RUN layer so it caches independently of requirements.txt.
RUN pip install --no-cache-dir torch torchaudio \
      --index-url ${TORCH_INDEX_URL}

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# ══ Stage 2: runtime ══════════════════════════════════════════════════════════
FROM python:3.11-slim AS runtime

RUN apt-get update && apt-get install -y --no-install-recommends \
      ffmpeg \
      curl \
    && rm -rf /var/lib/apt/lists/*

COPY --from=deps /usr/local/lib/python3.11 /usr/local/lib/python3.11
COPY --from=deps /usr/local/bin            /usr/local/bin

WORKDIR /app

# ── Bake model weights into the image ─────────────────────────────────────────
# faster-whisper stores models as a directory (CTranslate2 format).
# pyannote stores models under huggingface/hub/.
#
# Expected layout after setup_venv.sh / download_models.py:
#   models/whisper/medium/            ← CTranslate2 model files
#     model.bin, config.json, tokenizer.json, vocabulary.json, ...
#   models/huggingface/hub/           ← pyannote + speechbrain weights
#     models--pyannote--speaker-diarization-3.1/
#     models--pyannote--segmentation-3.0/
#     models--speechbrain--spkrec-ecapa-voxceleb/
#
# The build will fail with a clear error if models/ is missing or empty.
COPY models/ /app/models/

# Point both libraries at the baked-in paths
ENV WHISPER_CACHE_DIR=/app/models/whisper
ENV HF_HOME=/app/models/huggingface
ENV HUGGINGFACE_HUB_CACHE=/app/models/huggingface/hub
# Prevent any outbound network calls for model metadata at runtime
ENV TRANSFORMERS_OFFLINE=1
ENV HF_DATASETS_OFFLINE=1

# ── Application ───────────────────────────────────────────────────────────────
COPY main.py .

RUN useradd --system --uid 1001 --no-create-home transcription \
 && chown transcription:transcription /app
USER transcription

EXPOSE 8001

# DEVICE=cpu (default) | cuda:0 | mps (Apple Silicon, experimental)
# WHISPER_MODEL must match the model fetched by setup_venv.sh
ENV DEVICE=cpu
ENV WHISPER_MODEL=medium

# HF_TOKEN must NOT be set here — models are offline in the baked image
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8001", "--workers", "1"]
