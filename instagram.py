import os
import re
import time

from common import Problem, actor, checked, iso_timestamp, query_text, token, url_parts
from instagram_public import read_pages
from ranking import FIELDS, rank
from transcriber import MediaUnavailable, local_metadata, media_url
from video_extractor import extract, review_frames

REELS = "apify/instagram-reel-scraper"
TAGS = "apify/instagram-hashtag-scraper"


def reel_url(value):
    parts = url_parts(value)
    match = re.fullmatch(
        r"/(?:[A-Za-z0-9._]{1,30}/)?(?:reels?|p)/([A-Za-z0-9_-]{5,32})/?", parts.path
    )
    if parts.hostname not in ("instagram.com", "www.instagram.com", "m.instagram.com") or not match:
        raise Problem("Expected a public Instagram /reel/CODE/ or /p/CODE/ link.")
    return "https://www.instagram.com/reel/" + match[1] + "/"


def metadata(row, url, source):
    def count(*keys):
        return next(
            (row[k] for k in keys if isinstance(row.get(k), (int, float)) and row[k] >= 0), None
        )

    text = row.get("transcript")
    if isinstance(text, dict):
        text = text.get("text")
    transcript = text.strip() if isinstance(text, str) and text.strip() else None
    handle = row.get("ownerUsername") or row.get("channel")
    if not handle and not str(row.get("uploader_id", "")).isdigit():
        handle = row.get("uploader_id")
    return {
        "url": url,
        "source": source,
        "video_url": media_url(row.get("videoUrl")),
        "caption": row.get("caption") or row.get("description"),
        "creator": handle,
        "timestamp": iso_timestamp(row.get("timestamp")),
        "duration_seconds": count("duration", "videoDuration"),
        "views": count("videoViewCount", "view_count"),
        "plays": count("videoPlayCount"),
        "likes": count("likesCount", "like_count"),
        "comments": count("commentsCount", "comment_count"),
        "shares": count("sharesCount", "reshareCount"),
        "transcript": transcript,
        "transcript_source": source if transcript else None,
    }


def complete(row, url, source, wanted, deadline, *, visual_only=False):
    result = metadata(row, url, source)
    result["on_screen_text"] = None
    need_speech = not visual_only and not result["transcript"]
    if visual_only:
        result["transcript_status"] = "skipped"
    if wanted:
        try:
            if source == "yt-dlp":
                data = extract(result["video_url"], row.get("_audio"), need_speech, deadline)
                data.pop("_refresh_audio", None)
                result.update(data)
            else:
                refresh_ocr = True
                if result["video_url"]:
                    try:
                        data = extract(result["video_url"], None, need_speech, deadline)
                        refresh_ocr = False
                        need_speech = data.pop("_refresh_audio", False)
                        result.update(data)
                    except MediaUnavailable:
                        pass
                if refresh_ocr or need_speech:
                    fresh = local_metadata(url)
                    result["video_url"] = fresh.get("videoUrl") or result["video_url"]
                    data = extract(
                        fresh.get("videoUrl"),
                        fresh.get("_audio"),
                        need_speech,
                        deadline,
                        need_ocr=refresh_ocr,
                    )
                    data.pop("_refresh_audio", None)
                    if data.get("transcript"):
                        result.pop("transcript_error", None)
                    result.update(data)
        except Problem as exc:
            if not visual_only and not result.get("transcript"):
                result["transcript_error"] = str(exc)
            if result["on_screen_text"] is None:
                result["ocr_error"] = str(exc)
    result["spoken_transcript"] = result["transcript"]
    result["searchable_text"] = "\n".join(str(result[k]) for k in FIELDS if result.get(k))
    return result


def resolve(url, visual_only):
    row = local_metadata(url)
    if not visual_only:
        return row
    video = next(
        (
            f["url"]
            for f in reversed(row.get("formats", []))
            if f.get("acodec") == "none"
            and f.get("vcodec") not in (None, "none")
            and media_url(f.get("url"))
        ),
        None,
    )
    if not video:
        raise Problem("No separate video-only stream available for visual review.")
    return {**row, "videoUrl": video, "_audio": None}


def frames(url, seconds):
    canonical = reel_url(query_text(url))
    row = resolve(canonical, True)
    return {"url": canonical, **review_frames(row["videoUrl"], seconds)}


def inspect(url, provider="auto", visual_only=False):
    canonical = reel_url(query_text(url))
    mode = checked(os.getenv("REEL_MODE", "auto"), "auto|local", "Set REEL_MODE to auto or local.")
    warnings = []
    if not visual_only and provider == "auto" and mode == "auto" and token():
        try:
            rows = actor(
                REELS, {"username": [canonical], "resultsLimit": 1, "includeTranscript": False}, 1
            )
            if rows:
                return {
                    "items": [complete(rows[0], canonical, REELS, True, time.monotonic() + 200)]
                }
            warnings.append("Apify returned no Reel.")
        except Problem as exc:
            warnings.append(str(exc))
    try:
        row = resolve(canonical, visual_only)
    except Problem as exc:
        raise Problem(" ".join([*warnings, str(exc)])) from None
    return {
        "items": [
            complete(
                row, canonical, "yt-dlp", True, time.monotonic() + 200, visual_only=visual_only
            )
        ],
        "warnings": warnings,
    }


def candidates(query, search_type, limit):
    query = query_text(query)
    if search_type in ("username", "profile"):
        username = checked(
            query.removeprefix("@"), r"[A-Za-z0-9._]{1,30}", "Invalid Instagram username."
        )
        name, payload = REELS, {"username": [username], "includeTranscript": False}
    else:
        name = TAGS
        term = query.removeprefix("#").strip()
        if search_type == "hashtag":
            checked(term, r"\w{1,100}", "Provide one hashtag without spaces or use keyword mode.")
        payload = {
            "hashtags": [query_text(term)],
            "keywordSearch": search_type == "keyword",
            "resultsType": "reels",
        }
    rows = actor(name, {**payload, "resultsLimit": limit}, limit)
    for row in rows:
        try:
            url = reel_url(
                row.get("url") or f"https://www.instagram.com/reel/{row.get('shortCode', '')}/"
            )
        except Problem:
            continue
        yield url, (row, name)


def discovery_provider(provider):
    local_only = os.getenv("REEL_MODE", "auto") == "local"
    if provider == "apify" and local_only:
        raise Problem("Apify discovery is disabled by REEL_MODE=local.")
    if provider == "auto":
        return "apify" if token() and not local_only else "public"
    return provider


def shortlist(candidates, origins, terms, web, limit):
    # Reserve a share for external leads without letting unverified links crowd out topics.
    selected = dict.fromkeys(web[: (limit + 1) // 2])
    for term in terms if web else []:
        if len(selected) >= limit:
            break
        if any(term in origins[url] for url in selected):
            continue
        for item in candidates:
            if term in origins[item["url"]]:
                selected[item["url"]] = None
                break
    for item in candidates:
        if len(selected) >= limit:
            break
        selected[item["url"]] = None
    return list(selected)


def public_results(intent, requests, limit, top_k, media_mode="full", *, web=()):
    visual_only = media_mode == "visual"
    try:
        rows, warnings = read_pages(requests)
    except Problem as exc:
        if not web:
            raise
        rows, warnings = [], [str(exc)]
    unique = {}
    origins = {}
    for term, source, row in rows:
        url = row["url"]
        saved, _ = unique.setdefault(url, (row, source))
        for field, value in row.items():
            if saved.get(field) is None and value is not None:
                saved[field] = value
        terms = origins.setdefault(url, [])
        if term not in terms:
            terms.append(term)

    public_count = len(unique)
    for url in web:
        unique.setdefault(url, ({"url": url}, "web"))
        origins.setdefault(url, [])
    queries = [term for term, _ in requests]

    def rank_key(item):
        return item["relevance_score"], item["views"] or 0

    def score(item):
        # Instagram's Reel-tab order is already useful when browsing a single profile.
        if requests[0][1] in ("profile", "username") and len(requests) == 1:
            return item
        item.update(rank(item, intent, queries))
        return item

    candidates = [
        score({**metadata(row, url, source), "relevance_score": 0})
        for url, (row, source) in unique.items()
    ]
    profile_listing = len(requests) == 1 and requests[0][1] in ("profile", "username")
    if not profile_listing:
        candidates.sort(key=rank_key, reverse=True)
    deadline = time.monotonic() + 700
    items = []
    selected = shortlist(candidates, origins, queries, web, limit)
    for url in selected:
        row, source = unique[url]
        detail = {}
        error = None
        if media_mode != "listing":
            try:
                if time.monotonic() >= deadline:
                    raise Problem("Reached the discovery extraction time limit.")
                detail = resolve(url, visual_only)
            except Problem as exc:
                error = str(exc)
        combined = {**row, **{key: val for key, val in detail.items() if val is not None}}
        item = complete(
            combined,
            url,
            "yt-dlp" if detail else source,
            bool(detail) and media_mode != "metadata",
            deadline,
            visual_only=visual_only,
        )
        item.update(
            relevance_score=0,
            found_by=origins[url],
            discovery_source=source,
            discovery_page=row.get("public_page"),
            public_views_display=row.get("public_views_display"),
            found_on_web=url in web,
        )
        if error:
            item["media_error"] = error
        items.append(score(item))
    if not profile_listing:
        items.sort(key=rank_key, reverse=True)
    if not items:
        warnings.append("Instagram's public pages returned no accessible matching cards.")
    elif not profile_listing and not items[0]["relevance_score"]:
        warnings.append(
            "No lexical evidence found. Verify the match before quoting or summarizing."
        )
    if any(url not in selected for url in web):
        warnings.append("Some web leads exceeded the shortlist budget.")
    return {
        "provider": "public",
        "media_mode": media_mode,
        "public_count": public_count,
        "web_count": len(web),
        "overlap_count": public_count + len(web) - len(unique),
        "items": items[:top_k],
        "listed_count": len(unique),
        "candidate_count": len(items),
        "incomplete_count": sum(
            bool(
                item.get("media_error")
                or item.get("ocr_error")
                or item.get("transcript_error")
                or item.get("transcript_status") == "partial"
            )
            for item in items
        ),
        "warnings": list(dict.fromkeys(warnings)),
    }


def search(query, search_type, limit, transcribe, provider="auto", metadata_only=False):
    if metadata_only:
        if provider == "apify":
            raise Problem("Metadata-only lookup requires public discovery.")
        provider = "public"
    if discovery_provider(provider) == "public":
        query = query_text(query)
        mode = "metadata" if metadata_only else "full" if transcribe else "listing"
        return public_results(query, [(query, search_type)], limit, limit, mode)
    rows = dict(candidates(query, search_type, limit))
    deadline = time.monotonic() + 600
    results = [complete(row, url, name, transcribe, deadline) for url, (row, name) in rows.items()]
    return {
        "provider": "apify",
        "items": results,
        "warnings": [] if results else ["No public Reels returned. Discovery can be incomplete."],
    }


def discover(intent, queries, limit, top_k, provider="auto", web_urls=None, media_mode="full"):
    intent = query_text(intent)
    queries = list(dict.fromkeys(query_text(q) for q in queries))
    if len(queries) < 3:
        raise Problem("Use at least three distinct search queries.")
    if web_urls is not None or media_mode != "full":
        if provider == "apify":
            raise Problem("Web leads and media modes require public discovery.")
        provider = "public"
    web = list(dict.fromkeys(reel_url(query_text(link)) for link in web_urls or []))
    if discovery_provider(provider) == "public":
        requests = [
            (
                term,
                "username"
                if term.startswith("@")
                else "hashtag"
                if term.startswith("#")
                else "keyword",
            )
            for term in queries
        ]
        return public_results(
            intent,
            requests,
            limit,
            top_k,
            media_mode,
            web=web,
        )
    deadline = time.monotonic() + 900
    rows = {}
    origins = {}
    warnings = []
    expand = limit > len(queries) and not any(q.startswith("@") for q in queries)

    def collect(term, count):
        mode = (
            "username" if term.startswith("@") else "hashtag" if term.startswith("#") else "keyword"
        )
        for url, pair in candidates(term, mode, count):
            rows.setdefault(url, pair)
            origins.setdefault(url, []).append(term)

    slots = min(len(queries), limit)
    base, remainder = divmod(limit - int(expand), slots)
    for i, term in enumerate(queries[:slots]):
        try:
            collect(term, base + int(i < remainder))
        except Problem as exc:
            if not rows and ("APIFY_API_TOKEN" in str(exc) or "credits" in str(exc)):
                raise
            warnings.append(str(exc))
    if expand and rows and time.monotonic() < deadline:
        # Use a returned handle, never an invented account name.
        pool = [
            metadata(row, url, name)
            for url, (row, name) in rows.items()
            if re.fullmatch(r"[A-Za-z0-9._]{1,30}", row.get("ownerUsername") or "")
        ]
        if pool:
            best = max(pool, key=lambda item: rank(item, intent, queries)["relevance_score"])
            try:
                collect("@" + best["creator"], 1)
            except Problem as exc:
                warnings.append(str(exc))
    results = []
    for url, (row, name) in list(rows.items())[:limit]:
        item = complete(row, url, name, True, deadline)
        item["found_by"] = origins[url]
        item.update(rank(item, intent, queries))
        results.append(item)
    results.sort(
        key=lambda x: (x["relevance_score"], x.get("views") or x.get("plays") or 0), reverse=True
    )
    if not results:
        warnings.append("No accessible candidates. Discovery may be incomplete.")
    elif not results[0]["relevance_score"]:
        warnings.append(
            "No lexical evidence found. Do not treat these candidates as confirmed matches."
        )
    return {
        "provider": "apify",
        "items": results[:top_k],
        "candidate_count": len(results),
        "incomplete_count": sum(
            bool(
                item.get("ocr_error")
                or item.get("transcript_error")
                or item.get("transcript_status") == "partial"
            )
            for item in results
        ),
        "warnings": list(dict.fromkeys(warnings)),
    }
