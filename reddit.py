import os
import re

import httpx

from common import Problem, actor, checked, expanded, iso_timestamp, query_text, token, url_parts
from video_extractor import enrich_posts

BASE = "https://www.reddit.com"
SUB = r"[A-Za-z0-9_]{2,21}"
POST = r"[a-z0-9]{2,12}"


def target(query, subreddit):
    query = query_text(query, allow_empty=True)
    sub = (subreddit or "").strip().removeprefix("r/")
    if query.startswith("r/") and not sub:
        sub, query = query[2:].rstrip("/"), ""
    if query.startswith(("http://", "https://")):
        parts = url_parts(query)
        if parts.hostname == "redd.it":
            return "", None, checked(parts.path.strip("/"), POST, "Invalid Reddit short link.")
        if parts.hostname not in (
            "reddit.com",
            "www.reddit.com",
            "old.reddit.com",
            "new.reddit.com",
        ):
            raise Problem("Use a Reddit post URL or a text query.")
        match = re.fullmatch(rf"(?:/r/({SUB}))?/comments/({POST})(?:/.*)?", parts.path)
        if match:
            return "", match[1], match[2]
        community = re.fullmatch(rf"/r/({SUB})/?", parts.path)
        if not community:
            raise Problem("Use a Reddit /comments/ permalink or subreddit URL.")
        sub, query = community[1], ""
    if sub:
        checked(sub, SUB, "Invalid subreddit name.")
    if not query and not sub:
        raise Problem("Provide a search query, subreddit or Reddit thread link.")
    return query, sub, None


def fetch(client, path, **params):
    try:
        response = client.get(path, params={"raw_json": 1, **params})
        if response.status_code in (401, 403, 429):
            raise Problem(
                f"Reddit public JSON blocked or rate limited (HTTP {response.status_code})."
            )
        if response.status_code == 404:
            raise Problem("Reddit could not find that community or thread.")
        response.raise_for_status()
        return response.json()
    except (httpx.HTTPError, ValueError):
        raise Problem("Reddit is unavailable or returned invalid JSON.") from None


def children(listing, kind):
    try:
        return [row["data"] for row in listing["data"]["children"] if row["kind"] == kind]
    except (KeyError, TypeError):
        raise Problem("Reddit returned an unexpected listing.") from None


def thread(client, key):
    data = fetch(client, f"/comments/{key}.json", sort="top", limit=5, depth=1)
    if not isinstance(data, list) or len(data) != 2:
        raise Problem("Reddit thread unavailable.")
    return children(data[0], "t3"), children(data[1], "t1")[:5]


def post(row, key):
    media = row.get("secure_media") or row.get("media") or {}
    video = (
        (media.get("reddit_video") or {}).get("fallback_url") if isinstance(media, dict) else None
    )
    link = row.get("link") or row.get("url_overridden_by_dest")
    return {
        "media": [
            v
            for v in (video, row.get("videoUrl"), link)
            if isinstance(v, str) and v.startswith("https://")
        ],
        "id": key,
        "title": row.get("title"),
        "url": f"{BASE}/comments/{key}/",
        "author": row.get("author"),
        "subreddit": row.get("subreddit"),
        "text": row.get("selftext") or row.get("selfText") or "",
        "timestamp": iso_timestamp(row.get("created_utc") or row.get("createdAt")),
        "score": row.get("score"),
        "comment_count": row.get(
            "num_comments", row.get("sourceCommentCount", row.get("numComments"))
        ),
        "comments": [],
    }


def comment(row, key):
    cid = str(row.get("id") or row.get("commentId") or "").removeprefix("t1_")
    return {
        "author": row.get("author"),
        "text": row.get("body"),
        "score": row.get("score"),
        "url": f"{BASE}/comments/{key}/_/{cid}/" if re.fullmatch(POST, cid) else None,
        "timestamp": iso_timestamp(row.get("created_utc") or row.get("createdAt")),
    }


def public(query, sub, direct, sort, limit, *, include_media=True):
    items = []
    with httpx.Client(
        base_url=BASE,
        timeout=8,
        headers={
            "User-Agent": os.getenv("REDDIT_USER_AGENT") or "social-pulse-mcp/0.1 (local research)"
        },
    ) as client:
        if direct:
            rows, comments = thread(client, direct)
            if not rows:
                raise Problem("Reddit thread is private or unavailable.")
        else:
            prefix = f"/r/{sub}" if sub else ""
            if query:
                listing = fetch(
                    client,
                    prefix + "/search.json",
                    q=query,
                    sort=sort,
                    restrict_sr=int(bool(sub)),
                    limit=limit,
                )
            else:
                listing = fetch(client, prefix + f"/{sort}.json", limit=limit)
            rows = children(listing, "t3")
        failed = None
        seen = set()
        for row in rows[:limit]:
            key = checked(row.get("id"), POST, "Invalid Reddit post ID.")
            if key in seen:
                continue
            seen.add(key)
            item = post(row, key)
            if not direct and not failed:
                try:
                    _, comments = thread(client, key)
                except Problem as exc:
                    failed = str(exc)
            if failed:
                item["comments_error"] = failed
            else:
                item["comments"] = [comment(c, key) for c in comments]
            items.append(item)
    return {
        "items": enrich_posts(items, "v.redd.it") if include_media else items,
        "source": "reddit.json",
    }


def fallback(query, sub, direct, sort, limit, terms):
    settings = {
        "sort": sort,
        "maxPostsPerSource": limit,
        "timeFilter": "all",
        "includeComments": True,
        "commentSort": "top",
        "commentDepth": 1,
        "maxCommentsPerPost": 5,
    }
    if query:
        settings["searchQuery"] = terms[0]
        settings["searchQueries"] = terms[1:]
        if sub:
            settings["searchSubreddit"] = sub
    else:
        settings["urls"] = [BASE + (f"/comments/{direct}/" if direct else f"/r/{sub}/")]
    rows = actor("automation-lab/reddit-scraper", settings, limit * 6)
    posts = {}
    for row in rows:
        if not row.get("title") or "body" in row:
            continue
        key = str(row.get("id") or row.get("postId") or "").removeprefix("t3_")
        if not re.fullmatch(POST, key):
            match = re.search(rf"/comments/({POST})/", str(row.get("url", "")))
            if not match:
                continue
            key = match[1]
        if len(posts) < limit:
            posts[key] = post(row, key)
    for row in rows:
        key = str(row.get("postId", "")).removeprefix("t3_")
        if row.get("body") and key in posts and len(posts[key]["comments"]) < 5:
            posts[key]["comments"].append(comment(row, key))
    return {
        "items": enrich_posts(list(posts.values()), "v.redd.it"),
        "source": "automation-lab/reddit-scraper",
        "warnings": [
            "Public Reddit JSON unavailable. Apify scores and thread coverage are best effort."
        ],
    }


def search(queries, subreddit, sort, limit, query=None, provider="auto", include_media=True):
    terms = expanded(queries, query, allow_empty=True)
    query = terms[0] if len(terms) == 1 else " OR ".join("(" + t + ")" for t in terms)

    query, sub, direct = target(query, subreddit)
    if not query and sort in ("relevance", "comments"):
        sort = "top"
    if direct:
        limit = 1
    args = query, sub, direct, sort, limit
    try:
        return public(*args, include_media=include_media)
    except Problem as exc:
        if provider == "public" or not include_media or "could not find" in str(exc):
            raise
        if token() and os.getenv("REDDIT_APIFY_FALLBACK", "true").lower() == "true":
            return fallback(*args, terms=terms)
        raise Problem(
            f"{exc} Apify fallback requires APIFY_API_TOKEN and REDDIT_APIFY_FALLBACK=true."
        ) from None
