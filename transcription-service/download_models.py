#!/usr/bin/env python3
"""
download_models.py — run once before `docker compose build transcription`

Usage (recommended — uses the venv created by setup_venv.sh):
    cd transcription-service
    bash setup_venv.sh          # creates venv AND runs this script

Or manually from within the activated venv:
    source .venv/bin/activate
    python download_models.py --hf-token <your_token>

Models downloaded (~3.0 GB total):
    models/whisper/         ~1.5 GB   faster-whisper medium (CTranslate2 format)
    models/huggingface/     ~1.5 GB   pyannote speaker-diarization-3.1 + sub-models
"""

import argparse
import os
import sys
from pathlib import Path

# ── Venv guard ────────────────────────────────────────────────────────────────
# Warn loudly if run with system Python — faster-whisper almost certainly won't
# be importable and the download will silently produce empty directories.
_in_venv = (
    hasattr(sys, "real_prefix")                          # virtualenv
    or (hasattr(sys, "base_prefix") and sys.base_prefix != sys.prefix)  # venv / conda
)
if not _in_venv:
    print("WARNING: You are not inside a virtual environment.")
    print("  This script requires faster-whisper and pyannote to be installed.")
    print("  Run via setup_venv.sh instead:")
    print()
    print("    bash setup_venv.sh")
    print()
    print("  Or activate the venv first:")
    print("    source .venv/bin/activate")
    print("    python download_models.py --hf-token <token>")
    print()
    response = input("Continue anyway? [y/N] ").strip().lower()
    if response != "y":
        sys.exit(1)

# ── Args ──────────────────────────────────────────────────────────────────────
parser = argparse.ArgumentParser(description="Download ClearVoice transcription models")
parser.add_argument("--hf-token",      default=os.environ.get("HF_TOKEN", ""),
                    help="Hugging Face token (or set HF_TOKEN env var)")
parser.add_argument("--whisper-model", default="medium",
                    choices=["tiny", "base", "small", "medium", "large-v2", "large-v3"],
                    help="Whisper model size (default: medium)")
parser.add_argument("--skip-pyannote", action="store_true",
                    help="Skip pyannote — transcription works but without speaker labels")
args = parser.parse_args()

if not args.hf_token and not args.skip_pyannote:
    print("ERROR: --hf-token required for pyannote speaker diarization.")
    print("  Pass via --hf-token, set HF_TOKEN in ../.env, or use --skip-pyannote")
    sys.exit(1)

# ── Paths ─────────────────────────────────────────────────────────────────────
SCRIPT_DIR  = Path(__file__).parent
MODELS_DIR  = SCRIPT_DIR / "models"
WHISPER_DIR = MODELS_DIR / "whisper"
HF_DIR      = MODELS_DIR / "huggingface"

WHISPER_DIR.mkdir(parents=True, exist_ok=True)
HF_DIR.mkdir(parents=True, exist_ok=True)

# Point HF libraries at our local cache before any imports that trigger downloads
os.environ["HF_HOME"]               = str(HF_DIR)
os.environ["HUGGINGFACE_HUB_CACHE"] = str(HF_DIR / "hub")

print(f"Output directory: {MODELS_DIR.resolve()}")
print()

# ── 1. Download faster-whisper model ─────────────────────────────────────────
print(f"[1/2] Downloading faster-whisper '{args.whisper_model}' model (~1.5 GB)…")
try:
    from faster_whisper import WhisperModel
except ImportError:
    print("ERROR: faster-whisper is not installed in the current Python environment.")
    print("  Run this script via setup_venv.sh, or activate the venv first:")
    print("    source .venv/bin/activate")
    sys.exit(1)

try:
    # faster-whisper downloads into: <download_root>/models--Systran--faster-whisper-<name>/
    # Check if that specific directory already has content.
    hf_model_dir = WHISPER_DIR / f"models--Systran--faster-whisper-{args.whisper_model}"
    if hf_model_dir.exists() and any(hf_model_dir.rglob("*.bin")):
        size_mb = sum(f.stat().st_size for f in hf_model_dir.rglob("*") if f.is_file()) / 1e6
        print(f"      Already exists ({size_mb:.0f} MB) — skipping.")
    else:
        print(f"      Saving to {WHISPER_DIR}…")
        # Loading the model triggers the download into download_root
        _ = WhisperModel(
            args.whisper_model,
            device="cpu",
            compute_type="int8",
            download_root=str(WHISPER_DIR),
        )
        size_mb = sum(f.stat().st_size for f in hf_model_dir.rglob("*") if f.is_file()) / 1e6
        if size_mb < 100:
            print(f"ERROR: Model downloaded but appears incomplete ({size_mb:.0f} MB).")
            print("  Delete models/whisper/ and try again.")
            sys.exit(1)
        print(f"      ✓ faster-whisper {args.whisper_model} saved ({size_mb:.0f} MB)")
except Exception as e:
    print(f"ERROR downloading Whisper: {e}")
    sys.exit(1)

print()

# ── 2. Download pyannote diarization models ───────────────────────────────────
if args.skip_pyannote:
    print("[2/2] Skipping pyannote — diarization will be disabled at runtime.")
else:
    print("[2/2] Downloading pyannote speaker diarization (~1.5 GB)…")
    print("      This pulls pyannote/speaker-diarization-3.1,")
    print("      pyannote/segmentation-3.0, and speaker embeddings.")
    try:
        import torch
        from huggingface_hub import login as hf_login
        from pyannote.audio import Pipeline

        # Log in via huggingface_hub — this works with all versions of both
        # huggingface_hub and pyannote regardless of whether they expect
        # 'token' or 'use_auth_token' in from_pretrained().
        print("      Authenticating with Hugging Face…")
        hf_login(token=args.hf_token, add_to_git_credential=False)

        print("      Downloading pipeline (this may take several minutes)…")
        pipeline = Pipeline.from_pretrained("pyannote/speaker-diarization-3.1")
        print("      ✓ pyannote/speaker-diarization-3.1")

        # Pre-warm: run on a silent dummy clip to pull any lazily-loaded sub-models
        try:
            dummy = {"waveform": torch.zeros(1, 16000), "sample_rate": 16000}
            pipeline(dummy)
        except Exception:
            pass  # expected to raise — we just want cache population

        pyannote_mb = sum(
            f.stat().st_size for f in HF_DIR.rglob("*") if f.is_file()
        ) / 1e6
        print(f"      ✓ pyannote models ready ({pyannote_mb:.0f} MB)")

    except ImportError as e:
        print(f"ERROR: Missing package — {e}")
        print("  Run via setup_venv.sh to ensure all dependencies are installed.")
        sys.exit(1)
    except Exception as e:
        print(f"ERROR: {e}")
        print()
        print("Common causes:")
        print("  • Token invalid — check https://huggingface.co/settings/tokens")
        print("  • Licence not accepted for pyannote/speaker-diarization-3.1")
        print("    Visit: https://huggingface.co/pyannote/speaker-diarization-3.1")
        print("  • Licence not accepted for pyannote/segmentation-3.0")
        print("    Visit: https://huggingface.co/pyannote/segmentation-3.0")
        sys.exit(1)

# ── Summary ───────────────────────────────────────────────────────────────────
print()
total_mb = sum(f.stat().st_size for f in MODELS_DIR.rglob("*") if f.is_file()) / 1e6
print("=" * 60)
print(f"✓ Models ready  ({total_mb:.0f} MB total)")
print()
print("Next step:")
print("  cd .. && docker compose build transcription")
print("=" * 60)
