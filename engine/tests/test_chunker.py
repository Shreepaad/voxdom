from voxdom.speech.tts import ClauseChunker


def test_sentence_split_streaming():
    c = ClauseChunker()
    out = []
    for ch in "Opening your inbox. Then I will reply, if that's okay with you, right away!":
        out += c.feed(ch)
    out += c.flush()
    assert out[0] == "Opening your inbox."
    assert out[-1].endswith("right away!")


def test_short_comma_not_split():
    c = ClauseChunker()
    assert c.feed("Yes, done") == []
    assert c.flush() == ["Yes, done"]
