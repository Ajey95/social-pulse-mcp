"""Resolve public Reels and transcribe without sending media to a speech API."""

import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import httpx

from common import ROOT, Problem, checked, url_parts

MAX_BYTES = 96 * 1024 * 1024
MAX_SECONDS = 900
MIN_LANGUAGE_PROBABILITY = 0.5
MAX_NO_SPEECH_PROBABILITY = 0.6
MIN_SEGMENT_LOG_PROBABILITY = -1.0
MAX_COMPRESSION_RATIO = 2.4
TEMP_ROOT = (
    Path(
        os.getenv("SOCIAL_PULSE_TEMP_DIR") or (tempfile.gettempdir() if os.name == "nt" else "/tmp")
    )
    .expanduser()
    .resolve()
)


class MediaUnavailable(Problem):
    """Metadata may have a stale link or separate audio and video tracks."""


def media_url(value, *, native=False):
    if not isinstance(value, str):
        return None
    try:
        parts = url_parts(value)
    except Problem:
        return None
    if native and parts.hostname in {"video.twimg.com", "v.redd.it"}:
        return value
    if parts.hostname.endswith((".cdninstagram.com", ".fbcdn.net", ".instagram.com")):
        return value
    return None


def local_metadata(url):
    # A child process keeps diagnostics off the MCP protocol and allows a hard timeout.
    command = [
        sys.executable,
        "-I",
        "-m",
        "yt_dlp",
        "--ignore-config",
        "--no-cache-dir",
        "--no-playlist",
        "--no-warnings",
        "--socket-timeout",
        "10",
        "--retries",
        "0",
        "--extractor-retries",
        "0",
        "--skip-download",
        "-J",
        "-f",
        "best*",
        "--",
        url,
    ]
    try:
        data = json.loads(
            subprocess.run(
                command, stdin=subprocess.DEVNULL, capture_output=True, timeout=40, check=True
            ).stdout
        )
        if data.get("_type") in ("playlist", "multi_video"):
            raise ValueError
        formats = [f for f in data.get("formats", []) if media_url(f.get("url"))]
        video = next((f["url"] for f in reversed(formats) if f.get("vcodec") != "none"), None)
        audio = next(
            (
                f["url"]
                for f in reversed(formats)
                if f.get("vcodec") == "none" and f.get("acodec") != "none"
            ),
            None,
        )
        return {**data, "videoUrl": video or media_url(data.get("url")), "_audio": audio}
    except subprocess.TimeoutExpired:
        raise Problem("yt-dlp timed out retrieving Reel metadata after 40 seconds.") from None
    except (subprocess.SubprocessError, OSError, ValueError, AttributeError):
        raise Problem(
            "yt-dlp could not read this public Reel. It may be private, removed, login-gated or rate limited."
        ) from None


def download(url, path, deadline):
    if not media_url(url, native=True):
        raise Problem("No supported media URL was returned.")
    if time.monotonic() >= deadline:
        raise Problem("Media download time exhausted.")
    headers = (
        {}
        if url_parts(url).hostname in {"video.twimg.com", "v.redd.it"}
        else {"Referer": "https://www.instagram.com/"}
    )
    try:
        with httpx.stream(
            "GET",
            url,
            headers=headers,
            timeout=12,
            follow_redirects=False,
        ) as response:
            response.raise_for_status()
            if int(response.headers.get("content-length", 0)) > MAX_BYTES:
                raise Problem("Media exceeds the 96 MiB limit.")
            with path.open("xb") as output:
                for chunk in response.iter_bytes(65536):
                    if output.tell() + len(chunk) > MAX_BYTES or time.monotonic() >= deadline:
                        raise Problem("Media exceeded the download size or time limit.")
                    output.write(chunk)
    except (ValueError, httpx.HTTPError, OSError):
        raise MediaUnavailable(
            "Media download failed. The link may have expired or been restricted."
        ) from None


def whisper(path, timeout):
    model = checked(
        os.getenv("WHISPER_MODEL", "base"),
        r"(?:base|small)(?:\.en)?",
        "Set WHISPER_MODEL to base, small, base.en or small.en.",
    )
    try:
        result = subprocess.run(
            [sys.executable, str(ROOT / "transcriber.py"), model, str(path)],
            env={**os.environ, "OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "2"},
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=timeout,
            check=True,
        )
        data = json.loads(result.stdout)
    except subprocess.TimeoutExpired:
        raise Problem("Local transcription timed out.") from None
    except subprocess.CalledProcessError as exc:
        if b"memory" in exc.stderr.lower() or b"alloc" in exc.stderr.lower():
            raise Problem(
                "Insufficient memory for local Whisper. Free RAM or use the base model."
            ) from None
        raise Problem(
            "Local transcription failed. Check model availability and the media format."
        ) from None
    except (ValueError, OSError):
        raise Problem(
            "Local transcription failed. Check model availability, disk space and the audio track."
        ) from None
    if data.get("no_audio"):
        raise MediaUnavailable("The media has no audio track.")
    if "error" in data:
        raise Problem(data["error"])
    return data


def recognize(model_name, path):
    import av
    from faster_whisper import WhisperModel

    with av.open(path) as container:
        if not container.streams.audio:
            return {"no_audio": True}
        if not container.duration or container.duration > MAX_SECONDS * av.time_base:
            return {"error": "Unknown audio duration or longer than 15 minutes."}
    opts = {
        "device": "cpu",
        "compute_type": "int8",
        "download_root": str(ROOT / ".models"),
        "cpu_threads": 4,
    }
    try:
        model = WhisperModel(model_name, local_files_only=True, **opts)
    except (OSError, ValueError):
        model = WhisperModel(model_name, **opts)
    language = os.getenv("WHISPER_LANGUAGE", "").strip().lower() or None
    if language and language not in model.supported_languages:
        return {"error": "WHISPER_LANGUAGE is unsupported by the configured Whisper model."}
    segments, info = model.transcribe(
        str(path),
        language=language,
        language_detection_segments=3,
        vad_filter=True,
        beam_size=3,
        condition_on_previous_text=False,
    )
    candidates = [segment for segment in segments if segment.text.strip()]
    if not candidates:
        return {
            "transcript_status": "no_speech",
            "transcript_error": "No clear speech detected in the audio.",
        }
    diagnostics = {
        "language_source": "configured" if language else "auto",
        "language_probability": None if language else round(info.language_probability, 3),
    }
    if not language and not info.language_probability >= MIN_LANGUAGE_PROBABILITY:
        return {
            **diagnostics,
            "transcript_status": "unreliable",
            "transcript_error": "Spoken language was uncertain. Use the on-screen text or set WHISPER_LANGUAGE if the speech language is known.",
        }
    accepted = [
        segment.text.strip()
        for segment in candidates
        if segment.no_speech_prob < MAX_NO_SPEECH_PROBABILITY
        and segment.avg_logprob >= MIN_SEGMENT_LOG_PROBABILITY
        and segment.compression_ratio <= MAX_COMPRESSION_RATIO
    ]
    if not accepted:
        return {
            **diagnostics,
            "transcript_status": "unreliable",
            "transcript_error": "Whisper produced text, but no segment passed the speech quality checks.",
        }
    return {
        **diagnostics,
        "transcript": " ".join(accepted),
        "transcript_status": "partial" if len(accepted) < len(candidates) else "available",
        "language": info.language,
        "transcript_source": f"faster-whisper/{model_name}",
    }


if __name__ == "__main__":
    print(json.dumps(recognize(sys.argv[1], sys.argv[2])))
