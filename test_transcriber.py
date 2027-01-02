import wave
from types import SimpleNamespace
from unittest.mock import Mock

import faster_whisper
import pytest

import transcriber


def segment(text, *, start=0.0, end=2.0, logprob=-0.4, no_speech=0.1, compression=1.1):
    return SimpleNamespace(
        text=text,
        start=start,
        end=end,
        avg_logprob=logprob,
        no_speech_prob=no_speech,
        compression_ratio=compression,
    )


@pytest.fixture
def recognition(monkeypatch, tmp_path):
    # Exercise the real PyAV probe while making Whisper's evidence deterministic.
    path = tmp_path / "input.wav"
    with wave.open(str(path), "wb") as wav:
        wav.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
        wav.writeframes(bytes(16000 * 2))

    def recognize(segments, *, language="en", probability=0.97, hint=""):
        info = SimpleNamespace(
            language=language,
            language_probability=probability,
        )
        model = Mock(supported_languages=["en", "hi", "zh"])
        model.transcribe.return_value = iter(segments), info
        monkeypatch.setattr(faster_whisper, "WhisperModel", Mock(return_value=model))
        monkeypatch.setenv("WHISPER_LANGUAGE", hint)
        return transcriber.recognize("base", path), model

    return recognize


def test_low_language_confidence_is_not_reported_as_speech(recognition):
    result, _ = recognition(
        [segment("Unrelated speech-like text")], language="zh", probability=0.34
    )
    assert not result.get("transcript")
    assert result["transcript_status"] == "unreliable"


def test_high_no_speech_score_overrides_plausible_decoder_text(recognition):
    result, _ = recognition([segment("Plausible but unsupported text", no_speech=0.78)])
    assert not result.get("transcript")
    assert result["transcript_status"] == "unreliable"


def test_mixed_audio_keeps_reliable_segments_only(recognition):
    result, _ = recognition(
        [
            segment("The renderer animates the captions."),
            segment("Repeated hallucinated phrase", start=14, end=17, compression=3.0),
        ]
    )
    assert result["transcript"] == "The renderer animates the captions."
    assert result["transcript_status"] == "partial"
    assert result["language_probability"] == 0.97


def test_confident_brief_speech_is_preserved(recognition):
    result, _ = recognition([segment("Hello.", end=0.4)])
    assert result["transcript"] == "Hello."
    assert result["transcript_status"] == "available"


def test_vad_can_return_no_speech(recognition):
    result, _ = recognition([])
    assert not result.get("transcript")
    assert result["transcript_status"] == "no_speech"


def test_supported_language_hint_still_requires_speech_evidence(recognition):
    result, model = recognition(
        [segment("Unrelated text", no_speech=0.88)], language="hi", hint="HI"
    )
    assert model.transcribe.call_args.kwargs["language"] == "hi"
    assert result["language_probability"] is None
    assert result["transcript_status"] == "unreliable"
    assert not result.get("transcript")
