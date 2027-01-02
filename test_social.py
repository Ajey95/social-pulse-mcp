import time
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest

import common
import instagram
import instagram_public
import reddit
import server
import transcriber
import video_extractor
import x_posts
from common import Problem

REEL = "https://www.instagram.com/reel/Abc_12/"
VIDEO = "https://test.cdninstagram.com/media.mp4"


@pytest.fixture(autouse=True)
def no_spend(monkeypatch):
    monkeypatch.setenv("APIFY_API_TOKEN", "")
    monkeypatch.setenv("REEL_MODE", "auto")
    monkeypatch.setenv("REDDIT_APIFY_FALLBACK", "true")
    monkeypatch.setenv("APIFY_MAX_USD", "0.10")


@pytest.mark.parametrize(
    "link",
    [
        "http://www.instagram.com/reel/test123/",
        "https://instagram.com.evil.example/reel/test123/",
        "https://instagram.com@localhost/reel/test123/",
        "https://www.instagram.com/reel/../",
        "file:///tmp/out",
    ],
)
def test_reject_link(link):
    with pytest.raises(Problem):
        instagram.inspect(link)


def test_local_link(monkeypatch):
    monkeypatch.setenv("REEL_MODE", "local")
    monkeypatch.setattr(instagram, "token", lambda: "configured")
    monkeypatch.setattr(
        instagram,
        "local_metadata",
        lambda url: {
            "videoUrl": VIDEO,
            "description": "My hook",
            "like_count": 0,
            "_audio": "audio",
        },
    )
    worker = Mock(return_value={"transcript": "spoken words", "on_screen_text": "burned in"})
    monkeypatch.setattr(instagram, "extract", worker)
    item = instagram.inspect(REEL + "?igsh=tracking")["items"][0]
    assert item["url"] == REEL and item["source"] == "yt-dlp"
    assert item["likes"] == 0 and item["views"] is None
    assert worker.call_args.args[:3] == (VIDEO, "audio", True)
    assert item["searchable_text"] == "My hook\nspoken words\nburned in"


def test_unreliable_audio_keeps_visual_evidence(monkeypatch):
    monkeypatch.setattr(
        instagram,
        "local_metadata",
        Mock(
            return_value={
                "videoUrl": VIDEO,
                "description": "Video caption",
            }
        ),
    )
    monkeypatch.setattr(
        instagram,
        "extract",
        Mock(
            return_value={
                "transcript_status": "unreliable",
                "transcript_error": "Spoken language was uncertain.",
                "on_screen_text": "Website title",
            }
        ),
    )
    item = instagram.inspect(REEL)["items"][0]
    assert item["transcript_status"] == "unreliable" and item["spoken_transcript"] is None
    assert item["searchable_text"] == "Video caption\nWebsite title"


def test_fallback_on_provider_error(monkeypatch):
    monkeypatch.setattr(instagram, "token", lambda: "configured")
    monkeypatch.setattr(instagram, "actor", Mock(side_effect=Problem("rate limited")))
    monkeypatch.setattr(instagram, "local_metadata", Mock(return_value={"description": "caption"}))
    result = instagram.inspect(REEL)
    assert result["warnings"] == ["rate limited"]
    assert result["items"][0]["caption"] == "caption" and result["items"][0]["ocr_error"]


def test_rank_dedupe_and_reuse(monkeypatch):
    calls = []

    def fake_actor(name, body, limit):
        calls.append((name, body, limit))
        key = body.get("hashtags", [""])[0]
        if key == "AI trick":
            return [
                {
                    "shortCode": "First01",
                    "caption": "trick",
                    "videoViewCount": 9999,
                    "videoUrl": VIDEO,
                    "transcript": "other",
                }
            ]
        return [
            {
                "shortCode": "Second02",
                "ownerUsername": "robot",
                "caption": "demo",
                "videoUrl": VIDEO + "?2",
                "transcript": "my voice",
            }
        ]

    def fake_extract(url, audio, need_speech, deadline):
        assert not need_speech
        return {"on_screen_text": "Nobody talks about this AI trick!" if url.endswith("?2") else ""}

    monkeypatch.setattr(instagram, "actor", fake_actor)
    monkeypatch.setattr(instagram, "extract", fake_extract)
    result = instagram.discover(
        "find a video saying 'nobody talks about this AI trick'",
        ["AI trick", "#aitips", "hidden tools"],
        6,
        1,
        "apify",
    )
    assert len(calls) == 4 and sum(c[-1] for c in calls) == 6
    assert calls[1][1]["keywordSearch"] is False and calls[-1][1]["username"] == ["robot"]
    assert result["candidate_count"] == 2 and len(result["items"]) == 1
    item = result["items"][0]
    assert item["spoken_transcript"] == "my voice"
    assert (
        item["matches"]["on_screen_text"]["normalized_phrases"][0]
        == "nobody talks about this ai trick"
    )
    assert "Second02" in item["url"]


def test_caption_only(monkeypatch):
    monkeypatch.setattr(instagram, "actor", Mock(return_value=[{"url": REEL, "caption": "only"}]))
    monkeypatch.setattr(instagram, "extract", Mock(side_effect=AssertionError))
    result = instagram.search("@demo", "profile", 1, False, "apify")
    assert result["items"][0]["searchable_text"] == "only"


def test_public_card_parsing():
    source, pages = instagram_public.page_targets("Claude + Blender", "keyword")
    base = "https://www.instagram.com/popular/"
    assert pages == [base + "claude-blender/", base + "claudeblender/"]
    card = {
        "href": REEL + "?igsh=ignored",
        "caption": "Water shader",
        "creator": "demo",
        "view_labels": ["Water shader", "2.4M"],
        "text": "",
    }
    offsite = {**card, "href": "https://example.org/reel/Abc_12/"}
    plain = {**card, "href": "/reel/Other_1/", "view_labels": []}
    rows = instagram_public.parse_cards([card, offsite, plain], source, pages[0])
    assert [(row["url"], row["videoViewCount"]) for row in rows] == [
        (REEL, 2400000),
        ("https://www.instagram.com/reel/Other_1/", None),
    ]
    assert rows[0]["public_views_display"] == "2.4M"


def test_public_discovery_uses_local_media_with_token(monkeypatch):
    monkeypatch.setenv("APIFY_API_TOKEN", "never-send")
    card = {
        "url": REEL,
        "caption": "Water shader",
        "ownerUsername": "demo",
        "videoViewCount": 1200,
        "public_views_display": "1.2K",
        "public_page": "https://www.instagram.com/popular/water/",
    }
    source = instagram_public.TOPIC
    monkeypatch.setattr(instagram, "actor", Mock(side_effect=AssertionError("Apify invoked")))
    monkeypatch.setattr(
        instagram,
        "read_pages",
        Mock(
            return_value=(
                [("water shader", source, card), ("#blender", source, card.copy())],
                ["No visible public Reel cards for 'fog'."],
            )
        ),
    )
    resolve = Mock(return_value={"videoUrl": VIDEO, "view_count": None})
    monkeypatch.setattr(instagram, "local_metadata", resolve)
    monkeypatch.setattr(
        instagram,
        "extract",
        Mock(return_value={"on_screen_text": "Water shader", "transcript": "Look at the water"}),
    )
    result = instagram.discover("water shader", ["water shader", "#blender", "fog"], 3, 2, "public")
    resolve.assert_called_once_with(REEL)
    (item,) = result["items"]
    assert result["provider"] == "public" and result["listed_count"] == 1
    assert item["found_by"] == ["water shader", "#blender"] and item["views"] == 1200
    assert item["on_screen_text"] == "Water shader" and item["matches"]["spoken_transcript"]
    assert result["warnings"]


def test_public_media_failure_keeps_card(monkeypatch):
    row = {
        "url": REEL,
        "caption": "Procedural rocks",
        "public_views_display": None,
        "public_page": "https://www.instagram.com/popular/rocks/",
    }
    monkeypatch.setattr(
        instagram, "read_pages", Mock(return_value=([("rocks", instagram_public.TOPIC, row)], []))
    )
    resolve = Mock(side_effect=Problem("This Reel requires a login."))
    monkeypatch.setattr(instagram, "local_metadata", resolve)
    result = instagram.search("rocks", "keyword", 1, False)
    resolve.assert_not_called()
    assert result["provider"] == "public"
    result = instagram.search("rocks", "keyword", 1, True)
    assert result["incomplete_count"] == 1
    assert result["items"][0]["caption"] == "Procedural rocks"
    assert "login" in result["items"][0]["media_error"]


@pytest.mark.parametrize("fail", ["download", "whisper", "ocr", "none"])
def test_cleanup_and_partial_results(monkeypatch, fail):
    paths = []

    def download(url, path, deadline):
        paths.append(path)
        path.write_bytes(b"stub")
        if fail == "download":
            raise Problem("test")

    monkeypatch.setattr(video_extractor, "download", download)
    for name, field in [("whisper", "transcript"), ("ocr", "on_screen_text")]:
        monkeypatch.setattr(
            video_extractor,
            name,
            Mock(
                side_effect=Problem("test") if fail == name else None, return_value={field: "test"}
            ),
        )
    if fail == "download":
        with pytest.raises(Problem):
            video_extractor.extract(VIDEO, None, True, time.monotonic() + 60)
    else:
        data = video_extractor.extract(VIDEO, VIDEO, True, time.monotonic() + 60)
        assert ("transcript" in data) == (fail != "whisper")
        assert ("on_screen_text" in data) == (fail != "ocr")
    assert paths and all(
        not p.parent.exists() and p.parent.parent == transcriber.TEMP_ROOT for p in paths
    )


def test_ocr_dedupe():
    lines, seen = [], []
    for line in ["Founder burnout!", "Founder burnout", "Seed funding"]:
        video_extractor.add_line(lines, seen, line, 0.91, 1.5)
    assert len(lines) == 2 and lines[0]["at_seconds"] == 1.5


def test_signed_urls_and_limits(monkeypatch):
    assert transcriber.media_url("https://localhost/video") is None
    assert transcriber.media_url("https://cdninstagram.com.example.org/") is None
    monkeypatch.setattr(transcriber, "MAX_BYTES", 1)
    resp = httpx.Response(200, content=b"too big", request=httpx.Request("GET", VIDEO))
    from contextlib import nullcontext

    monkeypatch.setattr(httpx, "stream", lambda *a, **kw: nullcontext(resp))
    with pytest.raises(Problem, match="96 MiB"):
        video_extractor.extract(VIDEO, None, True, time.monotonic() + 30)


def test_reddit(monkeypatch):
    def fake(client, path, **params):
        row = {"kind": "t3", "data": {"id": "abc12", "title": "seed", "score": 0}}
        listing = {"data": {"children": [row, row]}}
        if "search" in path:
            assert path == "/r/startups/search.json" and params["q"] == "(seed) OR (founder)"
            return listing
        assert params["sort"] == "top"
        return [
            listing,
            {"data": {"children": [{"kind": "t1", "data": {"body": str(i)}} for i in range(8)]}},
        ]

    monkeypatch.setattr(reddit, "fetch", fake)
    posts = reddit.search(["seed", "founder"], "r/startups", "relevance", 5)["items"]
    assert len(posts) == 1 and len(posts[0]["comments"]) == 5
    assert reddit.target("https://redd.it/abc12", None)[2] == "abc12"


def test_reddit_fallback(monkeypatch):
    monkeypatch.setattr(reddit, "public", Mock(side_effect=Problem("403")))
    monkeypatch.setattr(reddit, "token", lambda: "configured")
    fake = Mock(return_value=[{"id": "t3_abc", "title": "seed"}, {"postId": "abc", "body": "top"}])
    monkeypatch.setattr(reddit, "actor", fake)
    post = reddit.search(["seed", "founder"], None, "top", 1)["items"][0]
    assert post["comments"][0]["text"] == "top" and fake.call_args.args[1]["searchQueries"] == [
        "founder"
    ]


def test_x(monkeypatch):
    fake = Mock(
        return_value=[
            {"id": "121", "text": "two", "conversationId": "120"},
            {"id": "120", "text": "one", "author": {"userName": "test"}},
            {"id": "120", "text": "one"},
        ]
    )
    monkeypatch.setattr(x_posts, "actor", fake)
    result = x_posts.search(["founder", "seed", "seed"], 5, "Top")
    assert fake.call_args.args[1]["searchTerms"] == ["founder", "seed"]
    assert len(result["items"]) == 2 and result["threads"][0]["post_ids_in_order"] == ["120", "121"]
    x_posts.search(["https://twitter.com/test/status/120?s=2"], 2, "Latest")
    assert fake.call_args.args[1]["conversationIds"] == ["120"]


def test_apify_contract(monkeypatch):
    import apify_client

    client = Mock()
    monkeypatch.setattr(apify_client, "ApifyClient", Mock(return_value=client))
    monkeypatch.setattr(common, "token", lambda: "configured")
    call = client.actor.return_value.call
    call.return_value = SimpleNamespace(status="SUCCEEDED", default_dataset_id="test")
    client.dataset.return_value.list_items.return_value = SimpleNamespace(
        items=[{"id": "1"}, {"id": "2"}]
    )
    assert common.actor("demo", {}, 1) == [{"id": "1"}]
    assert (
        call.call_args.kwargs["max_items"] == 1
        and str(call.call_args.kwargs["max_total_charge_usd"]) == "0.10"
    )
    call.side_effect = RuntimeError("private message")
    with pytest.raises(Problem) as exc:
        common.actor("demo", {}, 1)
    assert "private message" not in str(exc.value)


def test_busy():
    with server.busy:
        assert not server.run(dict)["ok"]


def test_native_hosts_and_separate_audio(monkeypatch):
    worker = Mock(
        side_effect=[
            {"on_screen_text": "Hook", "_refresh_audio": True, "transcript_error": "no track"},
            {"transcript": "voice"},
        ]
    )
    monkeypatch.setattr(video_extractor, "extract", worker)
    rows = [
        {
            "text": "title",
            "media": [
                "https://example.org/other.mp4",
                "https://v.redd.it/abcd/DASH_720.mp4?source=web",
            ],
        }
    ]
    result = video_extractor.enrich_posts(rows, "v.redd.it")[0]
    assert worker.call_count == 2
    assert result["searchable_text"] == "title\nvoice\nHook"
    assert worker.call_args.args[1] == "https://v.redd.it/abcd/DASH_AUDIO_128.mp4"


def test_no_external_video_download(monkeypatch):
    worker = Mock(side_effect=AssertionError)
    monkeypatch.setattr(video_extractor, "extract", worker)
    rows = [
        {"media": ["https://example.org/photo.mp4", "https://video.twimg.com.evil.org/video.mp4"]}
    ]
    assert video_extractor.enrich_posts(rows, "video.twimg.com") == rows
    worker.assert_not_called()


def test_timeout(monkeypatch):
    import subprocess

    monkeypatch.setattr(
        subprocess, "run", Mock(side_effect=subprocess.TimeoutExpired("yt-dlp", 40))
    )
    with pytest.raises(Problem, match="timed out"):
        transcriber.local_metadata(REEL)


def test_ocr_real_frames():
    """Generate silent known text, including identical samples, entirely under /tmp."""
    import tempfile
    from pathlib import Path

    import cv2
    import numpy as np

    transcriber.TEMP_ROOT.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(
        dir=transcriber.TEMP_ROOT, prefix="social-pulse-test-"
    ) as folder:
        path = Path(folder) / "sample.mp4"
        writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), 10, (800, 480))
        try:
            assert writer.isOpened()
            for line, duration in [("FOUNDER BURNOUT", 30), ("SEED FUNDING", 16)]:
                frame = np.full((480, 800, 3), 255, dtype=np.uint8)
                cv2.putText(
                    frame, line, (50, 240), cv2.FONT_HERSHEY_SIMPLEX, 2, (0, 0, 0), 4, cv2.LINE_AA
                )
                for _ in range(duration):
                    writer.write(frame)
        finally:
            writer.release()
        result = video_extractor.ocr(path, 60)
    assert result["sampled_frames"] == 4 and result["ocr_frames"] == 2
    assert (
        video_extractor.normalize(result["on_screen_text"]).replace(" ", "")
        == "founderburnoutseedfunding"
    )
    assert result["ocr_lines"][-1]["at_seconds"] == 3
