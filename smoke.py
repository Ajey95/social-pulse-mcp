"""Exercise a child server through real MCP stdio, with paid providers disabled."""

import argparse
import asyncio
import json
import sys
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


async def main(reel=None, public=False):
    server = StdioServerParameters(
        command=sys.executable,
        args=[str(Path(__file__).with_name("server.py").resolve())],
        env={
            "APIFY_API_TOKEN": "",
            "REEL_MODE": "local",
            "WHISPER_MODEL": "base",
            "REDDIT_APIFY_FALLBACK": "false",
        },
    )
    cases = {
        "discover_instagram_reels": (
            {
                "intent_description": "robot demonstration",
                "search_queries": ["robotics", "robot demo", "robotics"],
            },
            "distinct search queries",
        ),
        "search_instagram_reels": ({"query": "robots", "provider": "apify"}, "REEL_MODE=local"),
        "search_x_posts": ({"queries": ["robotics", "demos"]}, "APIFY_API_TOKEN"),
        "inspect_instagram_reel": ({"url": "https://example.org/reel/abcde/"}, "Instagram"),
        "search_reddit": ({"queries": ["a", "b"], "subreddit": "../bad"}, "subreddit"),
    }
    async with stdio_client(server) as (reader, writer), ClientSession(reader, writer) as client:
        await client.initialize()
        names = {tool.name for tool in (await client.list_tools()).tools}
        assert names == cases.keys() | {"review_instagram_frames"}, names
        for name, (args, expected) in cases.items():
            response = await client.call_tool(name, args)
            data = response.structuredContent
            assert not response.isError and data and not data["ok"] and expected in data["error"], (
                name
            )
        bad = await client.call_tool("search_x_posts", {"query": "a", "limit": 11})
        assert bad.isError
        frames = await client.call_tool(
            "review_instagram_frames", {"url": "https://example.org/reel/abcde/", "seconds": [1]}
        )
        assert not frames.isError and not json.loads(frames.content[0].text)["ok"]
        invalid = await client.call_tool(
            "review_instagram_frames", {"url": "unused", "seconds": [-1]}
        )
        assert invalid.isError
        wrong_host = await client.call_tool(
            "discover_instagram_reels",
            {
                "intent_description": "water",
                "search_queries": ["water", "lighting", "materials"],
                "web_urls": ["https://example.org/reel/abcde/"],
                "provider": "public",
            },
        )
        assert "Instagram" in wrong_host.structuredContent["error"]
        print("PASS: stdio initialization, six tools, missing credentials, input validation")
        if public:
            response = await client.call_tool(
                "discover_instagram_reels",
                {
                    "intent_description": "Claude Code Banaras ghat PBR materials water shader",
                    "search_queries": [
                        "claude animation",
                        "claude blender",
                        "claude motion graphics",
                    ],
                    "candidate_limit": 1,
                    "top_k": 1,
                },
            )
            data = response.structuredContent
            assert data and data["ok"] and data["provider"] == "public", data
            assert data["listed_count"] >= 1 and len(data["items"]) == 1, data["warnings"]
            row = data["items"][0]
            assert row["discovery_source"].startswith("instagram-public"), row["discovery_source"]
            assert row["url"].startswith("https://www.instagram.com/reel/"), row["url"]
            assert row["spoken_transcript"] and row["ocr_lines"], (
                row.get("media_error"),
                row.get("transcript_error"),
                row.get("ocr_error"),
            )
            print(
                "PASS: public discovery",
                data["listed_count"],
                "cards, analyzed",
                row["url"],
                "views",
                row["public_views_display"],
                "speech chars",
                len(row["spoken_transcript"]),
                "OCR lines",
                len(row["ocr_lines"]),
            )
        if reel:
            response = await client.call_tool("inspect_instagram_reel", {"url": reel})
            data = response.structuredContent
            assert data and data["ok"], data.get("error") if data else "MCP error"
            row = data["items"][0]
            assert row["source"] == "yt-dlp" and row["transcript"], row.get("transcript_error")
            assert row["on_screen_text"] and row["ocr_lines"], row.get("ocr_error")
            print("PASS OCR:", len(row["ocr_lines"]), "lines")
            print(
                "PASS:",
                row["url"],
                row["transcript_source"],
                row["language"],
                len(row["transcript"]),
                "characters",
            )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--reel", help="Optional public Reel with speech. Makes live network requests."
    )
    parser.add_argument(
        "--public", action="store_true", help="Live account-free discovery and local extraction."
    )
    args = parser.parse_args()
    asyncio.run(main(args.reel, args.public))
