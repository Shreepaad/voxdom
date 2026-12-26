# What's downloaded, and where

Everything Voxdom (and its tests) put on this Mac outside the repo. Sizes as of 2026-12-21.

## Models

| What | Used for | Where | Size |
|---|---|---|---|
| Qwen3.6-35B-A3B 4-bit (`mlx-community/Qwen3.6-35B-A3B-4bit`) | the agent's model (GPU, Splash) | Hugging Face cache, see below | ~20 GB |
| Qwen3.5-4B 4-bit (`mlx-community/Qwen3.5-4B-4bit`) | vision (screenshots), loaded on first use | Hugging Face cache | ~2.5 GB |
| Kokoro-82M, Core ML (FluidAudio, legacy chain) | spoken replies, **Neural Engine**, in the app | `~/.cache/fluidaudio/Models/kokoro-82m-coreml/ANE` (+ `…/Models/kokoro`, 15 MB) | 128 MB |
| Kokoro-82M bf16 (`mlx-community/Kokoro-82M-bf16`) | **not used any more** (old GPU voice path, removed 2026-12-21); safe to delete | Hugging Face cache | ~0.3 GB |
| Parakeet TDT 0.6B v3, Core ML (FluidAudio) | speech to text, **Neural Engine**, in the app | `~/Library/Application Support/FluidAudio/Models/parakeet-tdt-0.6b-v3` | 469 MB |
| Parakeet CTC 110M, Core ML (FluidAudio) | checks names on screen against what was said, **Neural Engine**, in the app | `~/Library/Application Support/FluidAudio/Models/parakeet-ctc-110m-coreml` | 98 MB |
| Parakeet TDT 0.6B v3, MLX (`mlx-community/parakeet-tdt-0.6b-v3`) | **not used any more** (old GPU speech path, removed 2026-12-21); safe to delete | Hugging Face cache | 2.3 GB |
| Qwen4-35B-A3B 3-bit (`unsloth/Qwen4-35B-A3B-GGUF` UD-IQ3_XXS, draft `incoai/Qwen4-35B-A3B-DFlash2`) | **not used**: tested 2026-12-25, close, kept until decided | Hugging Face cache | 29.5 GB |

Hugging Face cache: `~/.cache/huggingface/hub`. The `models--…` folders hold small files and
links; the weights themselves are in the shared store `~/.cache/huggingface/hub/blobs` (about
27 GB). Delete a model with
`hf cache rm model/<name>` (removing only its `models--…` folder leaves the weights behind).

Deleted after testing (no longer on disk): Nex-N2.5-mini, Holo4, Ornith 1.5, Nemotron 3.5 Lightning, GLM-4.7-Flash, Muse Glimmer 1.5
(`bench/model-comparison-2026-12-21.md`), Agents-A1, Qwen4 (and its SSD lookup table;
again on Splash, with Agent-Venus-35BA3B: `bench/splash-2026-12-24.md`),
Qwen3.6-35B-A3B 3-bit (UD-IQ3_XXS and UD-Q3_K_XL) and Muse Glimmer 1.5 INT4-Q4_K (`bench/model-comparison-2026-12-25.md`),
Parakeet v2 (MLX), Kokoro Core ML "v3" chain (973 MB), earlier Ollama models. Results: `bench/model-comparison-2026-12-18.md`,
`bench/stt/RESULTS.md`, `bench/tts/RESULTS.md`.

## Other files

| What | Where | Size |
|---|---|---|
| Engine install (Python venv + code) | `~/.voxdom/engine` | ~1 GB |
| Logs and step traces (timings, no screen text) | `~/.voxdom/logs` | small |
| Settings | `~/.voxdom/config.json` | — |
| Splash 1.9.1 and its draft model (`incoai/Qwen3.6-35B-A3B-DFlash2`): runs the agent's model. `scripts/get-splash.sh` gets it (`install.sh` runs that) | `~/.voxdom/splash` | ~1.4 GB |
| Test browser profile (`scripts/chrome-debug.sh --headless`) | `~/.voxdom/chrome-eval` | ~850 MB |
| Everyday debug browser profile (`scripts/chrome-debug.sh`) | `~/.voxdom/chrome-profile` | not created yet |
| The app | `~/Applications/Voxdom.app` | — |
| Swift packages (FluidAudio source, build) | `daemon/.build` (git-ignored) | — |
| Speech and voice tests | `bench/stt`, `bench/tts` (clips, audio and raw outputs git-ignored) | 4 MB |
| Qwen4 experiment (git worktree, branch `qwen4-mlx-vlm`) | `~/Documents/voxdom-qwen4` | — |

Offline: the engine runs with `HF_HUB_OFFLINE=1`. FluidAudio downloads its models only if they
aren't on disk yet; after the first launch it never goes online.
