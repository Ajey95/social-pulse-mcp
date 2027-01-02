"""Sample video frames in memory. Run OCR and speech sequentially to limit peak RAM."""

import json
import os
import re
import subprocess
import sys
import tempfile
import time
from difflib import SequenceMatcher
from pathlib import Path

from common import ROOT, Problem, url_parts
from transcriber import MAX_SECONDS, TEMP_ROOT, MediaUnavailable, download, whisper


def normalize(text):
    return " ".join(re.findall(r"\w+", text.casefold()))


def review_frames(video_url, seconds):
    """Return bounded JPEGs with actual presentation times. Never write stills to disk."""
    import av
    import cv2

    pending = sorted(set(seconds), reverse=True)
    items = []
    try:
        TEMP_ROOT.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="social-pulse-", dir=TEMP_ROOT) as folder:
            path = Path(folder) / "video.mp4"
            download(video_url, path, time.monotonic() + 45)
            end = time.monotonic() + 45
            with av.open(str(path)) as video:
                if video.streams.audio or not video.streams.video:
                    raise Problem("Expected a video-only stream.")
                stream = video.streams.video[0]
                if stream.width * stream.height > 4096 * 4096:
                    raise Problem("Video resolution exceeds the decoding limit.")
                stream.thread_count = 2
                origin = None
                for frame in video.decode(video=0):
                    if time.monotonic() >= end:
                        break
                    if frame.time is None:
                        continue
                    if origin is None:
                        origin = frame.time
                    elapsed = frame.time - origin
                    if elapsed > MAX_SECONDS:
                        break
                    if elapsed + 1e-6 < pending[-1]:
                        continue
                    requested = []
                    while pending and pending[-1] <= elapsed + 1e-6:
                        requested.append(pending.pop())
                    image = frame.to_ndarray(format="bgr24")
                    if max(image.shape[:2]) > 1280:
                        scale = 1280 / max(image.shape[:2])
                        image = cv2.resize(
                            image, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA
                        )
                    ok, jpeg = cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, 87])
                    if not ok:
                        raise Problem("Cannot encode review frame.")
                    items.append(
                        {
                            "at_seconds": round(elapsed, 3),
                            "requested": requested,
                            "jpeg": jpeg.tobytes(),
                        }
                    )
                    if not pending:
                        break
    except (OSError, ValueError, av.error.FFmpegError, cv2.error):
        raise Problem("Cannot read this Reel for frame review.") from None
    return {"items": items, "missing_seconds": sorted(pending)}


def add_line(lines, seen, text, score, seconds):
    key = normalize(text)
    if len(key) < 2 or score < 0.60 or key in seen:
        return
    if len(key) >= 14 and any(
        SequenceMatcher(None, key, prev).ratio() >= 0.94 for prev in seen[-24:]
    ):
        return
    seen.append(key)
    lines.append(
        {
            "at_seconds": round(seconds, 2),
            "text": text.strip(),
            "confidence": round(float(score), 3),
        }
    )


def read_frames(path, budget):
    import av
    import cv2
    from rapidocr_onnxruntime import RapidOCR

    end = time.monotonic() + budget
    cv2.setNumThreads(1)
    lines, seen = [], []
    sampled = processed = 0
    previous = None
    next_time = 0
    truncated = False
    with av.open(path) as video:
        if not video.streams.video:
            return {"ocr_error": "No video track found."}
        stream = video.streams.video[0]
        if stream.width * stream.height > 4096 * 4096:
            return {"ocr_error": "Video resolution exceeds the decoding limit."}
        stream.thread_count = 2
        engine = RapidOCR(
            intra_op_num_threads=2,
            inter_op_num_threads=1,
            det_limit_type="max",
            det_limit_side_len=960,
            use_cls=False,
        )
        origin = None
        for index, frame in enumerate(video.decode(video=0)):
            ts = frame.time if frame.time is not None else index / float(stream.average_rate or 30)
            if origin is None:
                origin = ts
            elapsed = ts - origin
            if time.monotonic() > end or elapsed >= MAX_SECONDS or len(lines) >= 600:
                truncated = True
                break
            if elapsed < next_time:
                continue
            sampled += 1
            next_time += 1.5
            image = frame.to_ndarray(format="bgr24")
            gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
            thumb = cv2.resize(gray, (96, 160), interpolation=cv2.INTER_AREA)
            if previous is not None:
                diff = cv2.absdiff(thumb, previous)
                if diff.mean() < 1.4 and (diff > 20).mean() < 0.002:
                    continue
            previous = thumb
            processed += 1
            hits, _ = engine(image)
            for _, text, score in hits or []:
                add_line(lines, seen, text, float(score), elapsed)
    result = {
        "on_screen_text": "\n".join(line["text"] for line in lines),
        "ocr_lines": lines,
        "sampled_frames": sampled,
        "ocr_frames": processed,
    }
    if truncated:
        result["ocr_error"] = "Partial OCR. Reached the processing time, duration or line limit."
    elif not sampled:
        result["ocr_error"] = "No readable frames."
    return result


def ocr(path, timeout):
    if timeout < 5:
        raise Problem("OCR time budget exhausted.")
    try:
        proc = subprocess.run(
            [sys.executable, str(ROOT / "video_extractor.py"), str(path), str(timeout - 4)],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=timeout,
            check=True,
            env={**os.environ, "OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "2"},
        )
        return json.loads(proc.stdout)
    except subprocess.TimeoutExpired:
        raise Problem("Local OCR timed out.") from None
    except (OSError, subprocess.CalledProcessError, ValueError):
        raise Problem("Could not decode video or run local OCR.") from None


def extract(video_url, audio_url, need_speech, deadline, *, need_ocr=True):
    """Keep either modality when its sibling fails. MediaUnavailable permits a fresh URL."""
    if time.monotonic() >= deadline:
        raise Problem("Extraction budget exhausted. Inspect this Reel separately.")
    try:
        TEMP_ROOT.mkdir(parents=True, exist_ok=True)
        folder = tempfile.TemporaryDirectory(prefix="social-pulse-", dir=TEMP_ROOT)
    except OSError:
        raise Problem(f"Cannot create a temporary media folder under {TEMP_ROOT}.") from None
    result = {}
    try:
        video = Path(folder.name) / "video.mp4"
        if need_ocr or (need_speech and not audio_url):
            try:
                download(video_url, video, min(deadline, time.monotonic() + 45))
            except Problem as exc:
                if not (need_speech and audio_url):
                    raise
                result["ocr_error"] = str(exc)
        if need_speech:
            try:
                audio = video
                if audio_url:
                    audio = Path(folder.name) / "audio.m4a"
                    download(audio_url, audio, min(deadline, time.monotonic() + 45))
                result.update(whisper(audio, max(1, min(150, deadline - time.monotonic()))))
            except MediaUnavailable as exc:
                result["transcript_error"] = str(exc)
                result["_refresh_audio"] = True
            except Problem as exc:
                result["transcript_error"] = str(exc)
        if need_ocr and "ocr_error" not in result:
            try:
                result.update(ocr(video, min(150, deadline - time.monotonic())))
            except Problem as exc:
                result["ocr_error"] = str(exc)
        return result
    finally:
        folder.cleanup()


def enrich_posts(items, host):
    """Extract one native MP4 per post. Never fetch arbitrary user-linked websites."""
    deadline = time.monotonic() + 600
    for item in items:
        for link in item.get("media", []):
            try:
                parts = url_parts(link)
            except Problem:
                continue
            if parts.hostname != host or not parts.path.lower().endswith(".mp4"):
                continue
            item["video_url"] = link
            try:
                data = extract(link, None, True, deadline)
                refresh = data.pop("_refresh_audio", False)
                if (
                    refresh
                    and host == "v.redd.it"
                    and re.fullmatch(r"/[A-Za-z0-9]+/DASH_[0-9]+.mp4", parts.path)
                ):
                    # Reddit often publishes the audio as a separate DASH representation.
                    audio = link.rsplit("/", 1)[0] + "/DASH_AUDIO_128.mp4"
                    speech = extract(None, audio, True, deadline, need_ocr=False)
                    if speech.get("transcript"):
                        data.pop("transcript_error", None)
                        data.update(speech)
                item.update(data)
            except Problem as exc:
                item["video_error"] = str(exc)
            item["spoken_transcript"] = item.get("transcript")
            item["searchable_text"] = "\n".join(
                str(item[k])
                for k in ("title", "text", "spoken_transcript", "on_screen_text")
                if item.get(k)
            )
            break
    return items


if __name__ == "__main__":
    print(json.dumps(read_frames(sys.argv[1], float(sys.argv[2]))))
