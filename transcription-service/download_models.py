#!/usr/bin/env python3
"""
download_models.py — run this ONCE on your local machine before building
the transcription Docker image. It downloads all required model weights into
transcription-service/models/ so they get baked into the image at build time.

Usage:
    cd transcription-service
    pip install openai-whisper pyannote.audio torch
    python download_models.py --hf-token <your_hugging_face_token>

What gets downloaded (~3.5 GB total):
    models/whisper/medium.pt           ~1.5 GB   Whisper medium model
    models/huggingface/hub/...         ~2.0 GB   pyannote speaker diarization
        pyannote/speaker-diarization-3.1
        pyannote/segmentation-3.0
        speechbrain/spkrec-ecapa-voxceleb  (speaker embeddings)

Requirements:
    - A Hugging Face account (free): https://huggingface.co
    - Accept the pyannote licence (one-time, free):
      https://huggingface.co/pyannote/speaker-diarization-3.1

Estimated time:
    - CPU with fast broadband: 5–10 minutes
"""

import argparse
import os
import sys
from pathlib import Path

# ── Parse args ────────────────────────────────────────────────────────────────

parser = argparse.ArgumentParser(description="Download ClearVoice transcription models")
parser.add_argument(
    "--hf-token",
    default=os.environ.get("HF_TOKEN", ""),
    help="Hugging Face access token (or set HF_TOKEN env var)",
)
parser.add_argument(
    "--whisper-model",
    default="medium",
    choices=["tiny", "base", "small", "medium", "large"],
    help="Whisper model to download (default: medium)",
)
parser.add_argument(
    "--skip-pyannote",
    action="store_true",
    help="Skip pyannote download (transcription will run without speaker diarization)",
)
args = parser.parse_args()

if not args.hf_token and not args.skip_pyannote:
    print("ERROR: --hf-token is required for pyannote download.")
    print("       Use --skip-pyannote to download Whisper only.")
    sys.exit(1)

# ── Paths ─────────────────────────────────────────────────────────────────────

script_dir   = Path(__file__).parent
models_dir   = script_dir / "models"
whisper_dir  = models_dir / "whisper"
hf_dir       = models_dir / "huggingface"

whisper_dir.mkdir(parents=True, exist_ok=True)
hf_dir.mkdir(parents=True, exist_ok=True)

print(f"Model output directory: {models_dir.resolve()}")
print()

# ── Download Whisper ──────────────────────────────────────────────────────────

print(f"[1/2] Downloading Whisper '{args.whisper_model}' model…")
try:
    import whisper

    # Tell Whisper to save into our models/whisper directory
    os.environ["XDG_CACHE_HOME"] = str(whisper_dir.parent)

    model_path = whisper_dir / f"{args.whisper_model}.pt"
    if model_path.exists():
        print(f"      Already exists: {model_path} — skipping download.")
    else:
        print(f"      Downloading to {model_path}…")
        # whisper.load_model downloads and caches automatically
        whisper.load_model(args.whisper_model, download_root=str(whisper_dir))
        print(f"      ✓ Whisper {args.whisper_model} saved ({model_path.stat().st_size / 1e6:.0f} MB)")

except ImportError:
    print("ERROR: openai-whisper not installed. Run: pip install openai-whisper")
    sys.exit(1)
except Exception as e:
    print(f"ERROR downloading Whisper: {e}")
    sys.exit(1)

print()

# ── Download pyannote ─────────────────────────────────────────────────────────

if args.skip_pyannote:
    print("[2/2] Skipping pyannote download (--skip-pyannote flag set).")
    print("      Speaker diarization will be disabled at runtime.")
else:
    print("[2/2] Downloading pyannote speaker diarization pipeline…")
    print("      This downloads ~2 GB of model weights.")
    try:
        import torch
        from pyannote.audio import Pipeline

        # Point HF cache to our models directory
        os.environ["HF_HOME"] = str(hf_dir)
        os.environ["HUGGINGFACE_HUB_CACHE"] = str(hf_dir / "hub")

        pipeline = Pipeline.from_pretrained(
            "pyannote/speaker-diarization-3.1",
            use_auth_token=args.hf_token,
        )
        print("      ✓ pyannote/speaker-diarization-3.1 downloaded")

        # Also pre-warm the segmentation model which gets pulled separately
        print("      Warming segmentation model…")
        # Run a tiny silent audio through to trigger any lazy model loads
        import numpy as np
        dummy = {"waveform": torch.zeros(1, 16000), "sample_rate": 16000}
        try:
            pipeline(dummy)
        except Exception:
            pass  # errors are fine — we just want the model files cached

        print("      ✓ pyannote models ready")

    except ImportError:
        print("ERROR: pyannote.audio not installed. Run: pip install pyannote.audio torch")
        sys.exit(1)
    except Exception as e:
        print(f"ERROR downloading pyannote: {e}")
        print()
        print("Common causes:")
        print("  • Invalid HF token — check https://huggingface.co/settings/tokens")
        print("  • Licence not accepted — visit:")
        print("    https://huggingface.co/pyannote/speaker-diarization-3.1")
        sys.exit(1)

# ── Summary ───────────────────────────────────────────────────────────────────

print()
print("=" * 60)
print("✓ Models downloaded successfully.")
print()
print("Directory contents:")
for f in sorted(models_dir.rglob("*")):
    if f.is_file():
        size_mb = f.stat().st_size / 1e6
        rel = f.relative_to(models_dir)
        print(f"  {rel}  ({size_mb:.0f} MB)")
print()
print("Next steps:")
print("  docker build -t clearvoice/transcription:1.0.0 .")
print("  (The models/ directory will be baked into the image)")
print("=" * 60)
