#!/usr/bin/env python3
"""
download_models.py — downloads model weights into transcription-service/models/

Model files are tracked in Git LFS so they can be committed and transferred
between machines with a simple `git lfs pull`. Run this script only when you
need to fetch fresh models from Hugging Face (first time, or to update them).

Normal workflow after cloning the repo on a new machine:
    git lfs install
    git lfs pull          ← pulls the committed model binaries, no HF token needed

Only run this script if you need to re-download from Hugging Face:
    cd transcription-service
    bash setup_venv.sh    ← creates venv AND runs this script

Or manually from within the activated venv:
    source .venv/bin/activate
    python download_models.py --hf-token <your_token>

Does NOT import pyannote.audio or torchaudio — uses huggingface_hub directly
so there are no version compatibility issues during download.

What gets downloaded (~3.0 GB total):
    models/whisper/              ~1.5 GB  faster-whisper medium (CTranslate2)
    models/huggingface/hub/      ~1.5 GB  pyannote diarization models
        pyannote/speaker-diarization-3.1
        pyannote/segmentation-3.0
        speechbrain/spkrec-ecapa-voxceleb
"""

import argparse
import os
import sys
from pathlib import Path

# ── Venv guard ────────────────────────────────────────────────────────────────
_in_venv = (
    hasattr(sys, "real_prefix")
    or (hasattr(sys, "base_prefix") and sys.base_prefix != sys.prefix)
)
if not _in_venv:
    print("WARNING: You are not inside a virtual environment.")
    print("  Run via setup_venv.sh instead:")
    print()
    print("    bash setup_venv.sh")
    print()
    print("  Or activate the venv first:")
    print("    source .venv/bin/activate")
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
HF_CACHE    = HF_DIR / "hub"

WHISPER_DIR.mkdir(parents=True, exist_ok=True)
HF_CACHE.mkdir(parents=True, exist_ok=True)

# Set HF cache dirs BEFORE importing anything from huggingface_hub
os.environ["HF_HOME"]               = str(HF_DIR)
os.environ["HUGGINGFACE_HUB_CACHE"] = str(HF_CACHE)

print(f"Output directory: {MODELS_DIR.resolve()}")
print()

# ── 1. Download faster-whisper model ─────────────────────────────────────────
print(f"[1/2] Downloading faster-whisper '{args.whisper_model}' model (~1.5 GB)…")

try:
    from faster_whisper import WhisperModel
except ImportError:
    print("ERROR: faster-whisper is not installed.")
    print("  Activate the venv first:  source .venv/bin/activate")
    sys.exit(1)

try:
    # faster-whisper saves to: <download_root>/models--Systran--faster-whisper-<name>/
    hf_model_dir = WHISPER_DIR / f"models--Systran--faster-whisper-{args.whisper_model}"
    if hf_model_dir.exists() and any(hf_model_dir.rglob("*.bin")):
        size_mb = sum(f.stat().st_size for f in hf_model_dir.rglob("*") if f.is_file()) / 1e6
        print(f"      Already exists ({size_mb:.0f} MB) — skipping.")
    else:
        print(f"      Saving to {WHISPER_DIR} …")
        _ = WhisperModel(
            args.whisper_model,
            device="cpu",
            compute_type="int8",
            download_root=str(WHISPER_DIR),
        )
        size_mb = sum(f.stat().st_size for f in hf_model_dir.rglob("*") if f.is_file()) / 1e6
        if size_mb < 100:
            print(f"ERROR: Download appears incomplete ({size_mb:.0f} MB). Delete models/whisper/ and retry.")
            sys.exit(1)
        print(f"      ✓ faster-whisper {args.whisper_model} saved ({size_mb:.0f} MB)")
except Exception as e:
    print(f"ERROR downloading Whisper: {e}")
    sys.exit(1)

print()

# ── 2. Download pyannote models via huggingface_hub ───────────────────────────
# We use snapshot_download directly — no pyannote or torchaudio import needed.
# This avoids ALL version compatibility issues with those libraries.
if args.skip_pyannote:
    print("[2/2] Skipping pyannote — diarization will be disabled at runtime.")
else:
    print("[2/2] Downloading pyannote speaker diarization models (~1.5 GB)…")

    try:
        from huggingface_hub import snapshot_download, login as hf_login
    except ImportError:
        print("ERROR: huggingface_hub is not installed.")
        print("  Activate the venv first:  source .venv/bin/activate")
        sys.exit(1)

    # Authenticate — stores token in session so snapshot_download can use it
    print("      Authenticating with Hugging Face…")
    try:
        hf_login(token=args.hf_token, add_to_git_credential=False)
    except Exception as e:
        print(f"ERROR authenticating: {e}")
        print("  Check your token at https://huggingface.co/settings/tokens")
        sys.exit(1)

    # Three repos required by pyannote/speaker-diarization-3.1
    repos = [
        ("pyannote/speaker-diarization-3.1", "Pipeline config and weights"),
        ("pyannote/segmentation-3.0",        "Segmentation model"),
        ("speechbrain/spkrec-ecapa-voxceleb", "Speaker embedding model"),
    ]

    for repo_id, description in repos:
        cache_dir = HF_CACHE / f"models--{repo_id.replace('/', '--')}"
        if cache_dir.exists() and any(cache_dir.rglob("*.bin")) or \
           cache_dir.exists() and any(cache_dir.rglob("*.ckpt")):
            size_mb = sum(f.stat().st_size for f in cache_dir.rglob("*") if f.is_file()) / 1e6
            print(f"      ✓ {repo_id} — already cached ({size_mb:.0f} MB)")
            continue

        print(f"      Downloading {repo_id} ({description})…")
        try:
            snapshot_download(
                repo_id=repo_id,
                cache_dir=str(HF_CACHE),
                token=args.hf_token,
            )
            size_mb = sum(f.stat().st_size for f in cache_dir.rglob("*") if f.is_file()) / 1e6
            print(f"      ✓ {repo_id} ({size_mb:.0f} MB)")
        except Exception as e:
            print(f"      ERROR downloading {repo_id}: {e}")
            if "401" in str(e) or "403" in str(e) or "gated" in str(e).lower():
                print()
                print("      This model requires licence acceptance.")
                print(f"      Visit: https://huggingface.co/{repo_id}")
                print("      Sign in and click Accept on the model page, then retry.")
            sys.exit(1)

# ── Summary ───────────────────────────────────────────────────────────────────
print()
total_mb = sum(f.stat().st_size for f in MODELS_DIR.rglob("*") if f.is_file()) / 1e6
print("=" * 60)
print(f"✓ All models downloaded ({total_mb:.0f} MB total)")
print()
print("Next step:")
print("  cd .. && docker compose build transcription")
print("=" * 60)
