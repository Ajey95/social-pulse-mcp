import re
from collections import defaultdict

from common import Problem, actor, expanded, url_parts
from video_extractor import enrich_posts


def links(row):
    entities = row.get("extendedEntities") or row.get("entities") or {}
    urls = []
    for item in entities.get("media") or []:
        variants = (item.get("video_info") or {}).get("variants") or []
        candidates = [item.get("media_url_https") or item.get("mediaUrl")]
        videos = [v for v in variants if v.get("content_type") == "video/mp4"]
        if videos:
            candidates.append(max(videos, key=lambda v: v.get("bitrate") or 0).get("url"))
        for value in candidates:
            if isinstance(value, str) and value.startswith("https://"):
                urls.append(value)
    return urls[:10]


def search(queries, limit, sort, query=None):
    terms = expanded(queries, query)
    query = terms[0]
    target = None
    if "://" in query and query.startswith(("http:", "https:")):
        parts = url_parts(query)
        match = re.fullmatch(
            r"/(?:[A-Za-z0-9_]{1,15}|i/web)/status/(\d{1,22})(?:/(?:photo|video)/\d+)?/?",
            parts.path,
        )
        if (
            parts.hostname
            not in (
                "x.com",
                "www.x.com",
                "twitter.com",
                "www.twitter.com",
                "mobile.twitter.com",
                "mobile.x.com",
            )
            or not match
        ):
            raise Problem("Expected an X/Twitter status link or a search query.")
        target = match[1]
        payload = {
            "startUrls": ["https://x.com" + parts.path.split("/status/")[0] + "/status/" + target]
        }
        if limit > 1:
            payload["conversationIds"] = [target]
    else:
        payload = {"searchTerms": terms}
    rows = actor("apidojo/tweet-scraper", {**payload, "sort": sort, "maxItems": limit}, limit)
    posts = {}
    threads = defaultdict(list)
    for row in rows:
        key = str(row.get("id", ""))
        if not key.isdigit() or key in posts or not row.get("text"):
            continue
        author = row.get("author") or {}
        handle = author.get("userName") or author.get("username")
        user = handle if isinstance(handle, str) and re.fullmatch(r"\w{1,15}", handle) else "i/web"
        conversation = str(row.get("conversationId") or row.get("conversationIdStr") or key)
        posts[key] = {
            "id": key,
            "url": f"https://x.com/{user}/status/{key}",
            "author": handle,
            "text": row["text"],
            "timestamp": row.get("createdAt"),
            "conversation_id": conversation,
            "reply_to": row.get("inReplyToId"),
            "media": links(row),
            "likes": row.get("likeCount"),
            "reposts": row.get("retweetCount"),
            "replies": row.get("replyCount"),
            "quotes": row.get("quoteCount"),
            "views": row.get("viewCount"),
            "bookmarks": row.get("bookmarkCount"),
        }
        threads[conversation].append(key)
    warnings = []
    if target and target not in posts:
        warnings.append("Requested post unavailable. Other results may be replies only.")
    return {
        "items": enrich_posts(list(posts.values()), "video.twimg.com"),
        "threads": [
            {"conversation_id": key, "post_ids_in_order": sorted(ids, key=int)}
            for key, ids in threads.items()
            if len(ids) > 1
        ],
        "warnings": warnings,
        "coverage": "Only returned posts are included. Threads may be partial.",
    }
