"""Text-to-speech with Kokoro (mlx-audio). Call `synth` from the MLX worker thread."""
from __future__ import annotations

import os
import re
import time

import numpy as np

DEFAULT_TTS = os.environ.get("VOXDOM_TTS", "mlx-community/Kokoro-82M-bf16")
DEFAULT_VOICE = os.environ.get("VOXDOM_VOICE", "af_heart")
SAMPLE_RATE = 24000


class TTS:
    def __init__(self, model_id: str = DEFAULT_TTS, voice: str = DEFAULT_VOICE, speed: float = 1.1):
        from mlx_audio.tts.utils import load_model
        self.model = load_model(model_id)
        self.voice = voice
        self.speed = speed
        self.sample_rate = getattr(getattr(self.model, "config", None), "sample_rate", SAMPLE_RATE)

    def warm(self) -> float:
        t0 = time.perf_counter()
        self.synth("Ready.")
        return time.perf_counter() - t0

    def synth(self, text: str) -> np.ndarray:
        text = text.strip()
        if not text:
            return np.zeros(0, dtype=np.float32)
        chunks = []
        for r in self.model.generate(text=text, voice=self.voice, speed=self.speed, lang_code="a",
                                     split_pattern=r"\n+"):
            chunks.append(np.array(r.audio, dtype=np.float32))
        return np.concatenate(chunks) if chunks else np.zeros(0, dtype=np.float32)


_BOUNDARY = re.compile(r"([.!?;:])(\s|$)|(,)\s")


class ClauseChunker:
    """Split streaming text into speakable pieces at sentence/clause ends."""

    def __init__(self, min_comma_len: int = 28):
        self.buf = ""
        self.min_comma_len = min_comma_len

    def feed(self, delta: str) -> list[str]:
        self.buf += delta
        out = []
        while True:
            cut = -1
            for m in _BOUNDARY.finditer(self.buf):
                if m.group(1) or (m.group(3) and m.start() >= self.min_comma_len):
                    cut = m.end()
                    break
            if cut < 0:
                break
            piece, self.buf = self.buf[:cut].strip(), self.buf[cut:]
            if piece:
                out.append(piece)
        return out

    def flush(self) -> list[str]:
        piece, self.buf = self.buf.strip(), ""
        return [piece] if piece else []
