#!/usr/bin/env bash
# =============================================================================
#  ClearVoice transcription-service — venv setup + model download
#
#  Run this ONCE before your first `docker build`.
#  After the models are downloaded, the venv is no longer needed for runtime
#  (everything runs inside Docker), but it stays available for local debugging.
#
#  Usage:
#    cd transcription-service
#    bash setup_venv.sh
#
#  With an explicit HF token (overrides .env):
#    bash setup_venv.sh --hf-token hf_xxxxxxxxxxxx
#
#  Skip pyannote (Whisper-only, no speaker diarization):
#    bash setup_venv.sh --skip-pyannote
#
#  Requires:
#    • Python 3.11 — install via https://www.python.org or:
#        brew install python@3.11      (Mac)
#        sudo apt install python3.11   (Ubuntu/Debian)
#    • ffmpeg — required by Whisper for audio decoding:
#        brew install ffmpeg           (Mac)
#        sudo apt install ffmpeg       (Ubuntu/Debian)
# =============================================================================

set -euo pipefail

# ── Parse arguments ────────────────────────────────────────────────────────────
HF_TOKEN_ARG=""
SKIP_PYANNOTE=0

while [[ $# -gt 0 ]]; do
  case "$1" in
    --hf-token)
      HF_TOKEN_ARG="$2"; shift 2 ;;
    --hf-token=*)
      HF_TOKEN_ARG="${1#*=}"; shift ;;
    --skip-pyannote)
      SKIP_PYANNOTE=1; shift ;;
    *)
      echo "Unknown argument: $1"; exit 1 ;;
  esac
done

# ── Resolve HF token ──────────────────────────────────────────────────────────
# Priority: --hf-token arg → $HF_TOKEN env var → ../.env file
if [[ -z "$HF_TOKEN_ARG" ]]; then
  # Try to source from ../.env if it exists and HF_TOKEN not already set
  if [[ -z "${HF_TOKEN:-}" ]] && [[ -f "../.env" ]]; then
    # Extract HF_TOKEN line without sourcing the whole file
    HF_TOKEN_FROM_FILE=$(grep -E '^HF_TOKEN=' "../.env" | cut -d= -f2- | tr -d '"' | tr -d "'")
    if [[ -n "$HF_TOKEN_FROM_FILE" ]] && [[ "$HF_TOKEN_FROM_FILE" != "your_hugging_face_token_here" ]]; then
      HF_TOKEN_ARG="$HF_TOKEN_FROM_FILE"
    fi
  elif [[ -n "${HF_TOKEN:-}" ]]; then
    HF_TOKEN_ARG="$HF_TOKEN"
  fi
fi

if [[ -z "$HF_TOKEN_ARG" ]] && [[ "$SKIP_PYANNOTE" -eq 0 ]]; then
  echo ""
  echo "ERROR: Hugging Face token required for speaker diarization model download."
  echo ""
  echo "Options:"
  echo "  1. Set HF_TOKEN in ../.env and re-run"
  echo "  2. Pass it directly:  bash setup_venv.sh --hf-token hf_xxxx"
  echo "  3. Skip diarization:  bash setup_venv.sh --skip-pyannote"
  echo ""
  echo "Get a free token at: https://huggingface.co/settings/tokens"
  echo "Accept the licence:  https://huggingface.co/pyannote/speaker-diarization-3.1"
  exit 1
fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VENV_DIR="$SCRIPT_DIR/.venv"

echo ""
echo "╔══════════════════════════════════════════════════════════════╗"
echo "║   ClearVoice transcription-service — venv setup             ║"
echo "╚══════════════════════════════════════════════════════════════╝"
echo ""

# ── Python version check ──────────────────────────────────────────────────────
PYTHON_BIN=""
for candidate in python3.11 python3.12 python3.10 python3; do
  if command -v "$candidate" &>/dev/null; then
    PY_VERSION=$("$candidate" -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')")
    PY_MAJOR=$(echo "$PY_VERSION" | cut -d. -f1)
    PY_MINOR=$(echo "$PY_VERSION" | cut -d. -f2)
    if [[ "$PY_MAJOR" -eq 3 ]] && [[ "$PY_MINOR" -ge 10 ]]; then
      PYTHON_BIN="$candidate"
      break
    fi
  fi
done

if [[ -z "$PYTHON_BIN" ]]; then
  echo "ERROR: Python 3.10 or higher not found."
  echo "  Mac:    brew install python@3.11"
  echo "  Ubuntu: sudo apt install python3.11"
  exit 1
fi

echo "✓ Python: $("$PYTHON_BIN" --version)"

# ── ffmpeg check ──────────────────────────────────────────────────────────────
if ! command -v ffmpeg &>/dev/null; then
  echo ""
  echo "ERROR: ffmpeg not found. Whisper requires ffmpeg for audio decoding."
  echo "  Mac:    brew install ffmpeg"
  echo "  Ubuntu: sudo apt install ffmpeg"
  exit 1
fi
echo "✓ ffmpeg: $(ffmpeg -version 2>&1 | head -1 | cut -d' ' -f3)"

# ── Create venv ───────────────────────────────────────────────────────────────
echo ""
if [[ -d "$VENV_DIR" ]]; then
  echo "✓ venv already exists at .venv — skipping creation."
else
  echo "Creating Python venv at .venv …"
  "$PYTHON_BIN" -m venv "$VENV_DIR"
  echo "✓ venv created"
fi

# ── Activate ──────────────────────────────────────────────────────────────────
# shellcheck source=/dev/null
source "$VENV_DIR/bin/activate"
echo "✓ venv activated"

# ── Upgrade pip ───────────────────────────────────────────────────────────────
echo ""
echo "Upgrading pip …"
pip install --quiet --upgrade pip

# ── Install PyTorch (CPU) ─────────────────────────────────────────────────────
echo ""
echo "Installing PyTorch (CPU build) …"
echo "  This is ~700 MB — may take a few minutes on first run."
# Install PyTorch — no version pin so pip picks the right wheel for your Python.
# pyannote.audio requires torch>=2.0.0; we just need whatever is compatible.
pip install --quiet torch torchaudio
echo "✓ PyTorch installed"

# ── Install remaining requirements ────────────────────────────────────────────
echo ""
echo "Installing remaining dependencies …"
# Install from requirements.txt but skip torch/torchaudio (already installed)
pip install --quiet \
  faster-whisper==1.2.1 \
  "pyannote.audio==3.1.1" \
  fastapi==0.115.0 \
  "uvicorn[standard]==0.30.6" \
  boto3==1.35.0 \
  pydub==0.25.1 \
  ffmpeg-python==0.2.0
echo "✓ Dependencies installed"

# ── Download models ───────────────────────────────────────────────────────────
echo ""
echo "Downloading models …"
echo "  Whisper medium:  ~1.5 GB"
if [[ "$SKIP_PYANNOTE" -eq 0 ]]; then
  echo "  pyannote:        ~2.0 GB"
  echo "  Total:           ~3.5 GB"
  python download_models.py --hf-token "$HF_TOKEN_ARG" --whisper-model medium
else
  echo "  (pyannote skipped)"
  python download_models.py --skip-pyannote --whisper-model medium
fi

# ── Done ──────────────────────────────────────────────────────────────────────
echo ""
echo "╔══════════════════════════════════════════════════════════════╗"
echo "║   Setup complete!                                            ║"
echo "╚══════════════════════════════════════════════════════════════╝"
echo ""
echo "Next steps:"
echo ""
echo "  Build the Docker image (from the repo root):"
echo "    cd .."
echo "    docker compose build transcription"
echo ""
echo "  Start the full stack:"
echo "    docker compose up -d"
echo ""
echo "  To activate the venv later (for debugging):"
echo "    source transcription-service/.venv/bin/activate"
echo "    uvicorn main:app --host 0.0.0.0 --port 8001 --reload"
echo ""
