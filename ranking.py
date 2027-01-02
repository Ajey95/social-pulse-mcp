"""Deterministic lexical evidence for the agent's final contextual review."""

import re

from video_extractor import normalize

FIELDS = ("caption", "spoken_transcript", "on_screen_text")
STOP = {
    "a",
    "an",
    "and",
    "or",
    "is",
    "that",
    "this",
    "i",
    "my",
    "about",
    "after",
    "with",
    "where",
    "who",
    "the",
    "we",
    "they",
    "to",
    "find",
    "show",
    "me",
    "reels",
    "reel",
    "video",
    "videos",
    "viral",
    "talk",
    "talking",
    "says",
    "saying",
    "text",
    "on",
    "screen",
    "of",
    "for",
    "in",
    "from",
    "it",
    "their",
    "like",
    "one",
}


def rank(item, intent, queries):
    text = {field: normalize(item.get(field) or "") for field in FIELDS}
    quoted = re.findall(r"""["“‘']([^"”’'\n]{4,})["”’']""", intent)
    phrases = [normalize(q) for q in [*quoted, intent, *queries] if not q.startswith("@")]
    # A requested result count ("find 3 Reels") is not evidence in a Reel.
    subject = re.sub(
        r"\b\d+\s+(?=(?:instagram\s+)?(?:reels?|videos?)\b)", "", intent, flags=re.IGNORECASE
    )
    terms = set(normalize(subject).split()) - STOP
    expansions = [set(p.split()) - STOP for p in phrases]
    all_words = set(" ".join(text.values()).split())
    hits = sorted(terms & all_words)
    matches = {}
    for field, value in text.items():
        exact = list(dict.fromkeys(p for p in phrases if p and f" {p} " in f" {value} "))
        overlap = sorted(set(value.split()) & terms)
        if exact or overlap:
            matches[field] = {"normalized_phrases": exact, "intent_terms": overlap}
    phrase_bonus = max(
        (
            min(4, len(phrase.split()))
            for m in matches.values()
            for phrase in m["normalized_phrases"]
        ),
        default=0,
    )
    coverage = len(hits) / max(1, len(terms))
    expanded = max(
        (len(words & all_words) / len(words) for words in expansions if words), default=0
    )
    quote_bonus = any(
        normalize(q) in m["normalized_phrases"] for q in quoted for m in matches.values()
    )
    score = round(50 * coverage + 20 * expanded + 5 * phrase_bonus + 10 * quote_bonus, 2)
    return {"relevance_score": score, "matches": matches}
