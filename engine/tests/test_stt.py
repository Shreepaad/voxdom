import numpy as np

from voxdom.speech.stt import _is_filler, has_speech


def test_silence_and_noise_are_not_speech():
    rng = np.random.default_rng(0)
    assert not has_speech(np.zeros(16000, dtype=np.float32))
    assert not has_speech((rng.standard_normal(16000) * 0.003).astype(np.float32))  # room noise


def test_voice_is_speech():
    t = np.arange(16000) / 16000
    tone = (0.1 * np.sin(2 * np.pi * 220 * t)).astype(np.float32)
    audio = np.concatenate([np.zeros(8000, np.float32), tone[:8000], np.zeros(8000, np.float32)])
    assert has_speech(audio)


def test_fillers_are_dropped_but_confirmations_are_kept():
    assert _is_filler("Um.") and _is_filler("Thanks for watching!") and _is_filler("you")
    for answer in ("Yeah.", "Okay", "ok", "Yes", "No."):
        assert not _is_filler(answer)
    assert not _is_filler("Scroll down a bit")
