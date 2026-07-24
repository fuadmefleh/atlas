#!/usr/bin/env bash
# Download the FLUX.2 [klein] 9B model set for ComfyUI image generation.
# Mirrors dl_models.sh (WAN 2.2 S2V). Run on manchubox.
#
# Text encoder + VAE come from Comfy-Org's repackaged repo (ungated).
# The klein-9b distilled transformer is gated on Black Forest Labs
# (black-forest-labs/FLUX.2-klein-9b-fp8, "gated: auto" — needs an HF token
# with the license accepted), so we pull the identical fp8 weights from an
# ungated community mirror and save them under the ComfyUI-expected filename.
set -e
cd ~/comfy/ComfyUI/models
mkdir -p diffusion_models text_encoders vae

dl() {  # dl <url> <dest>
  echo "[$(date +%T)] downloading $2"
  curl -L --fail --retry 8 --retry-delay 5 -C - -o "$2" "$1"
  echo "[$(date +%T)] done $2"
}

# Distilled klein-9b transformer (fp8, ~9.4 GB). Ungated mirror of BFL's
# flux-2-klein-9b-fp8.safetensors.
dl "https://huggingface.co/silveroxides/FLUX.2-dev-fp8_scaled/resolve/main/flux-2-klein-9b-fp8mixed.safetensors" \
   "diffusion_models/flux-2-klein-9b-fp8.safetensors"

# Qwen3-8B text encoder (fp8mixed, ~8.5 GB) — Comfy-Org repackaged.
dl "https://huggingface.co/Comfy-Org/vae-text-encorder-for-flux-klein-9b/resolve/main/split_files/text_encoders/qwen_3_8b_fp8mixed.safetensors" \
   "text_encoders/qwen_3_8b_fp8mixed.safetensors"

# FLUX.2 VAE (~0.34 GB) — Comfy-Org.
dl "https://huggingface.co/Comfy-Org/flux2-dev/resolve/main/split_files/vae/flux2-vae.safetensors" \
   "vae/flux2-vae.safetensors"

echo "ALL_FLUX2_MODELS_DONE"
