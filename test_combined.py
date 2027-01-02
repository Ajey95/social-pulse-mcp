import json
from unittest.mock import Mock

import pytest

import instagram
import reddit
import server
import video_extractor
from common import Problem

URL = "https://www.instagram.com/reel/Alpha_9/"
OTHER = "https://www.instagram.com/reel/Beta_8/"
VIDEO = "https://test.cdninstagram.com/silent.mp4"
QUERIES = ["water", "lighting", "materials"]


@pytest.fixture(autouse=True)
def guard(monkeypatch):
    monkeypatch.setenv("APIFY_API_TOKEN", "configured")
    monkeypatch.setenv("REEL_MODE", "auto")
    monkeypatch.setenv("REDDIT_APIFY_FALLBACK", "true")
    for module in [instagram, reddit]:
        monkeypatch.setattr(module, "actor", Mock(side_effect=AssertionError("Apify invoked")))


def test_merge_before_extraction_and_rank_only_real_evidence(monkeypatch):
    rows = [
        ("water", "topic", {"url": URL, "caption": "water"}),
        ("lighting", "topic", {"url": OTHER, "caption": "lighting"}),
    ]
    monkeypatch.setattr(instagram, "read_pages", lambda requests: (rows, []))
    resolve = Mock(side_effect=[{"videoUrl": VIDEO}, {"videoUrl": VIDEO}])
    monkeypatch.setattr(instagram, "local_metadata", resolve)
    monkeypatch.setattr(
        instagram,
        "extract",
        Mock(
            side_effect=[
                {"on_screen_text": "unrelated"},
                {"transcript": "water materials", "on_screen_text": "water"},
            ]
        ),
    )
    result = instagram.discover(
        "water lighting materials",
        QUERIES,
        2,
        2,
        web_urls=["https://instagram.com/artist/p/Alpha_9/?igsh=x", URL],
    )
    assert result["web_count"] == result["overlap_count"] == 1
    assert result["public_count"] == result["listed_count"] == 2
    assert [call.args[0] for call in resolve.call_args_list] == [URL, OTHER]
    first, second = result["items"]
    assert first["url"] == OTHER and not first["found_on_web"]
    assert first["matches"]["spoken_transcript"]
    assert second["found_on_web"] and second["found_by"] == ["water"]


def test_web_lead_survives_browser_failure(monkeypatch):
    monkeypatch.setattr(instagram, "read_pages", Mock(side_effect=Problem("browser unavailable")))
    monkeypatch.setattr(instagram, "local_metadata", Mock(side_effect=Problem("private")))
    result = instagram.discover("water", QUERIES, 2, 2, "public", [URL])
    assert result["incomplete_count"] == 1 and "browser unavailable" in result["warnings"]
    item = result["items"][0]
    assert item["media_error"] == "private" and item["discovery_source"] == "web"
    assert item["relevance_score"] == 0 and not item["searchable_text"]


def test_metadata_only_resolves_empty_profile_and_web_captions(monkeypatch):
    monkeypatch.setattr(
        instagram, "read_pages", lambda req: ([("artist", "profile", {"url": URL})], [])
    )
    monkeypatch.setattr(
        instagram, "local_metadata", lambda url: {"description": "water", "videoUrl": VIDEO}
    )
    monkeypatch.setattr(instagram, "extract", Mock(side_effect=AssertionError("media downloaded")))
    result = instagram.search("artist", "username", 1, True, metadata_only=True)
    assert result["media_mode"] == "metadata" and result["items"][0]["caption"] == "water"
    result = instagram.discover("water", QUERIES, 2, 2, web_urls=[OTHER], media_mode="metadata")
    assert [item["caption"] for item in result["items"]] == ["water", "water"]
    assert result["provider"] == "public"


def test_explicit_empty_web_search_is_public_and_invalid_links_fail_early(monkeypatch):
    browser = Mock(return_value=([], []))
    monkeypatch.setattr(instagram, "read_pages", browser)
    with pytest.raises(Problem, match="Instagram"):
        instagram.discover(
            "water", QUERIES, 3, 3, web_urls=[URL, "https://evil.example/reel/test1/"]
        )
    with pytest.raises(Problem, match="public"):
        instagram.discover("water", QUERIES, 3, 3, provider="apify", web_urls=[URL])
    browser.assert_not_called()
    assert instagram.discover("water", QUERIES, 3, 3, web_urls=[])["provider"] == "public"


def test_shortlist_diversity_and_listing_skips_media(monkeypatch):
    monkeypatch.setattr(instagram, "local_metadata", Mock(side_effect=AssertionError))
    monkeypatch.setattr(
        instagram,
        "read_pages",
        lambda req: (
            [
                ("water", "topic", {"url": OTHER, "caption": "water lighting materials"}),
                (
                    "water",
                    "topic",
                    {"url": URL.replace("Alpha", "Gamma"), "caption": "water lighting"},
                ),
                ("materials", "topic", {"url": URL.replace("Alpha", "Delta"), "caption": "bricks"}),
            ],
            [],
        ),
    )
    data = instagram.discover("water lighting materials", QUERIES, 3, 3, "public", [URL], "listing")
    assert {i["url"] for i in data["items"]} == {URL, OTHER, URL.replace("Alpha", "Delta")}
    assert data["listed_count"] == 4 and data["candidate_count"] == 3


def test_public_inspect_and_silent_mode(monkeypatch):
    row = {
        "videoUrl": VIDEO + "?mixed",
        "_audio": "speech",
        "formats": [
            {"vcodec": "avc1", "acodec": "none", "url": VIDEO},
            {"vcodec": "avc1", "acodec": "aac", "url": VIDEO + "?mixed"},
        ],
    }
    monkeypatch.setattr(instagram, "local_metadata", lambda url: row)
    extract = Mock(side_effect=lambda *args: {"on_screen_text": "lighting"})
    monkeypatch.setattr(instagram, "extract", extract)
    instagram.inspect(URL, "public")
    assert extract.call_args.args[:3] == (VIDEO + "?mixed", "speech", True)
    result = instagram.inspect(URL, "public", True)
    assert extract.call_args.args[:3] == (VIDEO, None, False)
    assert result["items"][0]["transcript_status"] == "skipped"
    row["formats"].pop(0)
    with pytest.raises(Problem, match="video-only"):
        instagram.inspect(URL, "public", True)
    assert extract.call_count == 2


def test_reddit_public_never_falls_back(monkeypatch):
    monkeypatch.setattr(reddit, "public", Mock(side_effect=Problem("HTTP 403")))
    with pytest.raises(Problem, match="403"):
        reddit.search(["water"], None, "top", 1, provider="public")
    with pytest.raises(Problem, match="403"):
        reddit.search(["water"], None, "top", 1, include_media=False)


def test_real_frame_times_images_and_cleanup(tmp_path, monkeypatch):
    import asyncio

    import cv2
    import numpy as np

    def download(url, path, deadline):
        assert url == VIDEO
        writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), 10, (160, 100))
        try:
            assert writer.isOpened()
            for i in range(10):
                writer.write(np.full((100, 160, 3), 20 * i, dtype=np.uint8))
        finally:
            writer.release()

    monkeypatch.setattr(video_extractor, "TEMP_ROOT", tmp_path)
    monkeypatch.setattr(video_extractor, "download", download)
    monkeypatch.setattr(instagram, "resolve", lambda url, visual: {"videoUrl": VIDEO})
    result = asyncio.run(
        server.mcp.call_tool("review_instagram_frames", {"url": URL, "seconds": [0.13, 0, 2, 0.14]})
    )
    assert json.loads(result[0].text)["missing_seconds"] == [2]
    assert [json.loads(result[i].text)["at_seconds"] for i in [1, 3]] == [0, 0.2]
    assert result[2].mimeType == "image/jpeg" and result[2].data != result[4].data
    assert not list(tmp_path.iterdir())
    monkeypatch.setattr(video_extractor, "download", Mock(side_effect=Problem("expired")))
    with pytest.raises(Problem, match="expired"):
        video_extractor.review_frames(VIDEO, [0])
    assert not list(tmp_path.iterdir())
