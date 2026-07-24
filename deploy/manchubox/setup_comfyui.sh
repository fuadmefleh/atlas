#!/usr/bin/env bash
# Idempotent ComfyUI + WAN 2.2 S2V setup for manchubox (RTX A6000).
#
# The box ships Python 3.14, which has no stable PyTorch/ComfyUI wheels, so we
# use `uv` to provision a standalone Python 3.12 and a venv — no sudo, no
# system packages. Run ON the box:  bash setup_comfyui.sh
set -euo pipefail

COMFY_ROOT="${COMFY_ROOT:-$HOME/comfy}"
COMFY_DIR="$COMFY_ROOT/ComfyUI"
VENV_DIR="$COMFY_ROOT/venv"

# 1. uv (installs to ~/.local/bin)
if ! command -v uv >/dev/null 2>&1 && [ ! -x "$HOME/.local/bin/uv" ]; then
  curl -LsSf https://astral.sh/uv/install.sh | sh
fi
export PATH="$HOME/.local/bin:$PATH"

# 2. Python 3.12
uv python install 3.12

# 3. ComfyUI (nightly = latest main)
mkdir -p "$COMFY_ROOT"
if [ ! -d "$COMFY_DIR/.git" ]; then
  git clone --depth 1 https://github.com/comfyanonymous/ComfyUI "$COMFY_DIR"
else
  git -C "$COMFY_DIR" pull --ff-only
fi

# 4. venv + deps
[ -d "$VENV_DIR" ] || uv venv --python 3.12 "$VENV_DIR"
# shellcheck disable=SC1091
source "$VENV_DIR/bin/activate"
uv pip install torch torchvision torchaudio --index-url https://download.pytorch.org/whl/cu124
uv pip install -r "$COMFY_DIR/requirements.txt"
# The launcher daemon needs fastapi + uvicorn (ComfyUI itself uses aiohttp).
uv pip install fastapi uvicorn

# 5. Models (~30 GB) from the Comfy-Org repackaged repo.
cd "$COMFY_DIR/models"
mkdir -p diffusion_models text_encoders audio_encoders vae loras
BASE=https://huggingface.co/Comfy-Org/Wan_2.2_ComfyUI_Repackaged/resolve/main/split_files
dl() { # dl <relpath under split_files and under models/>
  if [ ! -s "$1" ]; then
    echo "Downloading $1 ..."
    curl -L --fail --retry 8 --retry-delay 5 -C - -o "$1" "$BASE/$1"
  fi
}
dl diffusion_models/wan2.2_s2v_14B_fp8_scaled.safetensors
dl text_encoders/umt5_xxl_fp8_e4m3fn_scaled.safetensors
dl audio_encoders/wav2vec2_large_english_fp16.safetensors
dl vae/wan_2.1_vae.safetensors
# LightX2V 4-step speed LoRA — the S2V template samples in only 4 steps and
# references this LoRA (node LoraLoaderModelOnly); without it /prompt fails
# validation with "lora_name ... not in []".
dl loras/wan2.2_t2v_lightx2v_4steps_lora_v1.1_high_noise.safetensors

echo "Done. ComfyUI + WAN 2.2 S2V models installed under $COMFY_DIR."
echo "The comfy-launcher daemon owns ComfyUI's lifecycle — see README.md."
