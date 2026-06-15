#!/usr/bin/env python3
"""
download_models.py — run once before `docker compose build transcription`
Downloads faster-whisper and pyannote model weights into models/

Usage (via setup_venv.sh — recommended):
    bash setup_venv.sh

Or manually from within the venv:
    python download_models.py --hf-token <your_token>

Models downloaded (~3.0 GB total):
    models/whisper/          ~1.5 GB  faster-whisper medium (CTranslate2 format)
    models/huggingface/hub/  ~1.5 GB  pyannote speaker-diarization-3.1 + dependencies
"""

import argparse
import os
import sys
from pathlib import Path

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
    print("  Pass it via --hf-token, set HF_TOKEN in ../.env, or use --skip-pyannote")
    sys.exit(1)

SCRIPT_DIR  = Path(__file__).parent
MODELS_DIR  = SCRIPT_DIR / "models"
WHISPER_DIR = MODELS_DIR / "whisper"
HF_DIR      = MODELS_DIR / "huggingface"

WHISPER_DIR.mkdir(parents=True, exist_ok=True)
HF_DIR.mkdir(parents=True, exist_ok=True)

print(f"Output directory: {MODELS_DIR.resolve()}")
print()

# ── 1. Download faster-whisper model ─────────────────────────────────────────
print(f"[1/2] Downloading faster-whisper '{args.whisper_model}' model (~1.5 GB)…")
try:
    from faster_whisper import WhisperModel

    model_dir = WHISPER_DIR / args.whisper_model
    if model_dir.exists() and any(model_dir.iterdir()):
        print(f"      Already exists at {model_dir} — skipping.")
    else:
        print(f"      Downloading to {model_dir}…")
        # WhisperModel downloads the CTranslate2-format model on first load.
        # We load it on CPU with int8 just to trigger the download, then discard it.
        # download_root tells it where to save.
        _ = WhisperModel(
            args.whisper_model,
            device="cpu",
            compute_type="int8",
            download_root=str(WHISPER_DIR),
        )
        size_mb = sum(f.stat().st_size for f in model_dir.rglob("*") if f.is_file()) / 1e6
        print(f"      ✓ faster-whisper {args.whisper_model} saved ({size_mb:.0f} MB)")

except ImportError:
    print("ERROR: faster-whisper not installed.")
    print("  Run: pip install faster-whisper")
    sys.exit(1)
except Exception as e:
    print(f"ERROR: {e}")
    sys.exit(1)

print()

# ── 2. Download pyannote diarization models ───────────────────────────────────
if args.skip_pyannote:
    print("[2/2] Skipping pyannote — diarization disabled at runtime.")
else:
    print("[2/2] Downloading pyannote speaker diarization (~1.5 GB)…")
    print("      This pulls pyannote/speaker-diarization-3.1,")
    print("      pyannote/segmentation-3.0, and speechbrain embeddings.")
    try:
        import torch
        from pyannote.audio import Pipeline

        os.environ["HF_HOME"]               = str(HF_DIR)
        os.environ["HUGGINGFACE_HUB_CACHE"] = str(HF_DIR / "hub")

        pipeline = Pipeline.from_pretrained(
            "pyannote/speaker-diarization-3.1",
            use_auth_token=args.hf_token,
        )
        print("      ✓ pyannote/speaker-diarization-3.1")

        # Pre-warm to pull any lazy sub-models
        try:
            import numpy as np
            dummy = {"waveform": torch.zeros(1, 16000), "sample_rate": 16000}
            pipeline(dummy)
        except Exception:
            pass  # errors fine — just warming caches

        print("      ✓ pyannote models ready")

    except ImportError:
        print("ERROR: pyannote.audio not installed. Run: pip install pyannote.audio torch")
        sys.exit(1)
    except Exception as e:
        print(f"ERROR: {e}")
        print()
        print("Common causes:")
        print("  • Invalid HF token — check https://huggingface.co/settings/tokens")
        print("  • Licence not accepted — visit:")
        print("    https://huggingface.co/pyannote/speaker-diarization-3.1")
        sys.exit(1)

# ── Summary ───────────────────────────────────────────────────────────────────
print()
total_mb = sum(f.stat().st_size for f in MODELS_DIR.rglob("*") if f.is_file()) / 1e6
print("=" * 60)
print(f"✓ Models ready  ({total_mb:.0f} MB total)")
print()
print("Top-level model directories:")
for d in sorted(MODELS_DIR.rglob("*")):
    if d.is_dir() and d.parent == MODELS_DIR or d.parent.parent == MODELS_DIR:
        size = sum(f.stat().st_size for f in d.rglob("*") if f.is_file()) / 1e6
        if size > 10:
            print(f"  {d.relative_to(MODELS_DIR)}  ({size:.0f} MB)")
print()
print("Next step:")
print("  cd .. && docker compose build transcription")
print("=" * 60)
