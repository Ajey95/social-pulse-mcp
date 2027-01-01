"""Shared provider boundaries. Only user-safe errors reach MCP."""

import os
import re
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from urllib.parse import urlsplit

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent
load_dotenv(ROOT / ".env", interpolate=False, encoding="utf-8-sig")


class Problem(Exception):
    pass


def checked(value, pattern, message):
    if not isinstance(value, str) or not re.fullmatch(pattern, value):
        raise Problem(message)
    return value


def query_text(value, *, allow_empty=False):
    value = value.strip()
    if (not value and not allow_empty) or len(value) > 500 or not value.isprintable():
        raise Problem("Use a nonempty, single-line query of at most 500 characters.")
    return value


def url_parts(url):
    try:
        parts = urlsplit(url)
        if (
            parts.scheme == "https"
            and parts.hostname
            and parts.netloc.lower() == parts.hostname
            and not re.search(r"[\s\\\x00-\x1f]", url)
        ):
            return parts
    except (ValueError, TypeError):
        pass
    raise Problem("Use a valid HTTPS link without credentials or a port.")


def iso_timestamp(value):
    if isinstance(value, (int, float)):
        try:
            return datetime.fromtimestamp(value, UTC).isoformat()
        except (ValueError, OverflowError, OSError):
            return None
    return value if isinstance(value, str) else None


def token():
    return os.getenv("APIFY_API_TOKEN", "").strip()


def actor(name, payload, limit):
    if not token():
        raise Problem(
            "Set APIFY_API_TOKEN in the server .env and restart for this search. Direct Reel links work without a token."
        )
    try:
        cap = Decimal(os.getenv("APIFY_MAX_USD", "0.10"))
        if not Decimal(0) < cap <= Decimal(1):
            raise InvalidOperation
    except InvalidOperation:
        raise Problem("Set APIFY_MAX_USD to a positive USD amount up to 1.") from None
    from apify_client import ApifyClient
    from apify_client.errors import ApifyClientError
    from impit import HTTPError

    try:
        client = ApifyClient(token=token(), max_retries=0)
        run = client.actor(name).call(
            run_input=payload,
            max_items=limit,
            max_total_charge_usd=cap,
            run_timeout=timedelta(seconds=100),
            wait_duration=timedelta(seconds=110),
            timeout=timedelta(seconds=45),
            logger=None,
            restart_on_error=False,
        )
        if not run or run.status != "SUCCEEDED":
            if run and run.status in ("READY", "RUNNING"):
                client.run(run.id).abort()
            raise Problem(f"Apify {name} did not complete. Check the run, quota and charge limit.")
        page = client.dataset(run.default_dataset_id).list_items(
            limit=limit, clean=True, timeout="medium"
        )
        rows = [
            r
            for r in page.items[:limit]
            if isinstance(r, dict) and not r.get("error") and not r.get("noResults")
        ]
        if (
            page.items
            and not rows
            and any(isinstance(r, dict) and r.get("error") for r in page.items)
        ):
            raise Problem(
                f"Apify {name} returned no usable data. Content may be private, unavailable or restricted."
            )
        return rows
    except Problem:
        raise
    except (ApifyClientError, HTTPError, OSError, RuntimeError, ValueError) as exc:
        status = getattr(exc, "status_code", None)
        reason = {
            401: "check APIFY_API_TOKEN",
            403: "check actor access",
            402: "check credits",
            429: "rate limited, retry later",
        }.get(status, "check connectivity, actor access and credits")
        raise Problem(f"Apify {name} failed, {reason}.") from None


def expanded(queries, query, allow_empty=False):
    if queries is not None and query is not None:
        raise Problem("Specify either queries or query.")
    terms = list(
        dict.fromkeys(query_text(q, allow_empty=allow_empty) for q in (queries or [query or ""]))
    )
    if len(terms) > 1 and any(not t or t.startswith(("https://", "http://", "r/")) for t in terms):
        raise Problem("Inspect each link or subreddit separately from phrase searches.")
    return terms
