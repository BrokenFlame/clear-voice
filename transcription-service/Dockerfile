# ── ClearVoice Transcription Service ─────────────────────────────────────────
#
# PREREQUISITES — run before building:
#   cd transcription-service
#   python download_models.py --hf-token <your_hf_token>
#   # This downloads Whisper medium (~1.5 GB) and pyannote (~2 GB)
#   # into transcription-service/models/ which gets baked into the image.
#
# CPU build (default — works on any machine including Apple Silicon via Rosetta):
#   docker build -t clearvoice/transcription:1.0.0 .
#
# GPU build (NVIDIA CUDA 12.1):
#   docker build \
#     --build-arg TORCH_EXTRA_INDEX=https://download.pytorch.org/whl/cu121 \
#     -t clearvoice/transcription:1.0.0-gpu .
#
# Runtime:
#   DEVICE=cpu        → CPU inference (default)
#   DEVICE=cuda:0     → first NVIDIA GPU
#   WHISPER_MODEL=medium is the default (baked in)
# ─────────────────────────────────────────────────────────────────────────────

# ══ Stage 1: deps ════════════════════════════════════════════════════════════
# Install Python packages in a separate stage so that layer is cached
# independently of the model files (models change rarely; deps even more rarely).
FROM python:3.11-slim AS deps

ARG TORCH_EXTRA_INDEX=https://download.pytorch.org/whl/cpu

# Build tools + ffmpeg (needed at runtime for audio decoding)
RUN apt-get update && apt-get install -y --no-install-recommends \
      ffmpeg \
      curl \
      build-essential \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /install

# PyTorch first — large download, own layer so it caches independently
# CPU:  https://download.pytorch.org/whl/cpu
# GPU:  https://download.pytorch.org/whl/cu121
RUN pip install --no-cache-dir \
      torch==2.3.1 \
      torchaudio==2.3.1 \
      --extra-index-url ${TORCH_EXTRA_INDEX}

# Remaining dependencies (whisper, pyannote, fastapi, boto3…)
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# ══ Stage 2: runtime ══════════════════════════════════════════════════════════
FROM python:3.11-slim AS runtime

# ffmpeg must be present in the runtime image (Whisper calls it as a subprocess)
RUN apt-get update && apt-get install -y --no-install-recommends \
      ffmpeg \
      curl \
    && rm -rf /var/lib/apt/lists/*

# Copy installed Python packages from deps stage
COPY --from=deps /usr/local/lib/python3.11 /usr/local/lib/python3.11
COPY --from=deps /usr/local/bin            /usr/local/bin

WORKDIR /app

# ── Bake models into the image ────────────────────────────────────────────────
# Run download_models.py BEFORE docker build.
# The models/ directory must exist at build time — build will fail clearly if not.
# We copy into /app/models which is set as the cache root for both Whisper and HF.
#
# Expected layout after download_models.py:
#   models/whisper/medium.pt
#   models/huggingface/hub/models--pyannote--speaker-diarization-3.1/...
#   models/huggingface/hub/models--pyannote--segmentation-3.0/...
#   models/huggingface/hub/models--speechbrain--spkrec-ecapa-voxceleb/...
COPY models/ /app/models/

# Tell both libraries to look in /app/models (no network access needed at runtime)
ENV WHISPER_CACHE_DIR=/app/models/whisper
ENV HF_HOME=/app/models/huggingface
ENV HUGGINGFACE_HUB_CACHE=/app/models/huggingface/hub
# Prevent pyannote / HF from attempting network calls for model metadata
ENV TRANSFORMERS_OFFLINE=1
ENV HF_DATASETS_OFFLINE=1

# ── Application code ──────────────────────────────────────────────────────────
COPY main.py .

# Non-root user — owns nothing writable in /app/models (read-only models)
RUN useradd --system --uid 1001 --no-create-home transcription \
 && chown transcription:transcription /app

USER transcription

EXPOSE 8001

# ── Runtime defaults ──────────────────────────────────────────────────────────
# DEVICE=cpu        → CPU (default); DEVICE=cuda:0 → first NVIDIA GPU
# WHISPER_MODEL=medium is baked in and should match what download_models.py fetched.
# If you build with a different model, update this ENV to match.
ENV DEVICE=cpu
ENV WHISPER_MODEL=medium

# HF_TOKEN is NOT needed at runtime — models are baked in.
# It must NOT appear in the final image for security reasons.

CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8001", "--workers", "1"]
