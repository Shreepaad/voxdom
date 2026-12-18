"""Speech-to-text with Parakeet TDT (MLX). Call from the MLX worker thread.

Parakeet matches Whisper large-v3-turbo on spoken commands and is ~7x faster
(~57 ms vs ~415 ms per command; see bench/stt_compare.py).
"""
from __future__ import annotations

import os
import time

import numpy as np

DEFAULT_STT = os.environ.get("VOXDOM_STT", "mlx-community/parakeet-tdt-0.6b-v3")


class STT:
    def __init__(self, model_id: str = DEFAULT_STT):
        self.model_id = model_id
        self._model = None

    def _load(self):
        if self._model is None:
            from parakeet_mlx import from_pretrained
            self._model = from_pretrained(self.model_id)
        return self._model

    def _run(self, audio: np.ndarray) -> str:
        import mlx.core as mx
        from parakeet_mlx.audio import get_logmel
        model = self._load()
        mel = get_logmel(mx.array(audio.astype(np.float32)), model.preprocessor_config)
        return model.generate(mel)[0].text.strip()

    def warm(self) -> float:
        t0 = time.perf_counter()
        # Straight to the model: transcribe() would skip silence and leave it cold.
        tone = (0.05 * np.sin(2 * np.pi * 220 * np.arange(16000) / 16000)).astype(np.float32)
        self._run(tone)
        return time.perf_counter() - t0

    def transcribe(self, audio: np.ndarray) -> str:
        """audio: float32 mono 16 kHz in [-1, 1]. Returns "" unless someone actually spoke."""
        if audio.size < 1600 or not has_speech(audio):
            return ""  # silence: never let the model "hear" anything
        text = self._run(audio)
        return "" if _is_filler(text) else text


SPEECH_RMS = 0.012       # ~ -38 dBFS: quieter than this is room noise
MIN_SPEECH_S = 0.15      # need at least this much voiced audio


def has_speech(audio: np.ndarray) -> bool:
    """Cheap energy VAD: enough 30 ms frames clearly above the noise floor."""
    win = 480
    n = audio.size // win
    if n == 0:
        return False
    rms = np.sqrt(np.mean(np.square(audio[: n * win].reshape(n, win)), axis=1))
    floor = float(np.percentile(rms, 20))
    voiced = rms > max(SPEECH_RMS, floor * 3)
    return voiced.sum() * win / 16000 >= MIN_SPEECH_S


# Never include yes/no words here: "okay" or "yeah" can be the answer to a confirmation.
_FILLER = {"", "you", "thank you", "thanks for watching", "bye", "um", "uh", "hmm", "mm", "and", "so", "the", "a", "oh"}


def _is_filler(text: str) -> bool:
    """A cough or breath transcribed as a filler word is not a command."""
    return text.lower().strip(" .!?,") in _FILLER


def pcm16_to_float(data: bytes) -> np.ndarray:
    return np.frombuffer(data, dtype="<i2").astype(np.float32) / 32768.0
