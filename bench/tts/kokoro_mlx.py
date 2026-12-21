"""Kokoro on the GPU (MLX), the engine's old voice path. Usage: kokoro_mlx.py phrases.txt"""
import sys, time
from voxdom.speech.tts import TTS
t = TTS(); t.warm()
for line in open(sys.argv[1]).read().splitlines():
    s = time.perf_counter(); a = t.synth(line); ms = (time.perf_counter() - s) * 1000
    print(f"{ms:.0f}\t{a.size / t.sample_rate:.2f}\t{line}")
