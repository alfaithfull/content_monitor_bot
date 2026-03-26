import re
from youtube_transcript_api import YouTubeTranscriptApi, TranscriptsDisabled, NoTranscriptFound

# Keywords that signal high-clip-value moments by category
_SIGNALS = {
    "Hook": [
        "you need", "most people", "secret", "here's why", "stop", "wait",
        "today i", "one thing", "what if", "did you know", "never do",
        "always do", "the truth", "this is why",
    ],
    "Key insight": [
        "the key", "actually", "most important", "realize", "understand",
        "that means", "the reason", "in other words", "essentially",
        "the problem is", "the solution", "what i learned", "remember",
    ],
    "Emotional moment": [
        "amazing", "incredible", "shocking", "unbelievable", "can't believe",
        "changed my", "it worked", "insane", "crazy", "love this", "hate",
        "frustrated", "so excited", "this blew",
    ],
}

_MIN_GAP_SECONDS = 30    # minimum seconds between two recommended clips
_CLIP_DURATION = 23      # target clip length in seconds
_PRE_BUFFER = 3          # seconds before the signal to include as context


def _detect_label(text: str) -> str | None:
    t = text.lower()
    for label, keywords in _SIGNALS.items():
        for kw in keywords:
            if kw in t:
                return label
    return None


def _fmt(seconds: float) -> str:
    s = int(seconds)
    return f"{s // 60:02d}:{s % 60:02d}"


_TS_PATTERN = re.compile(r'\b(?:\d+:)?\d{1,2}:\d{2}\b')


def get_comment_timestamps(video_id: str, yt_client, max_comments: int = 100) -> list[dict]:
    """
    Fetch public YouTube comments for a video and extract timestamp patterns.
    Returns up to 5 timestamps ranked by mention frequency and comment likes.
    Each result: {timestamp, comment}
    """
    try:
        resp = yt_client._get("commentThreads", {
            "part": "snippet",
            "videoId": video_id,
            "maxResults": max_comments,
            "order": "relevance",
            "textFormat": "plainText",
        })
    except Exception:
        return []

    scores = {}   # ts_str -> {"count": int, "likes": int, "comment": str}

    for item in resp.get("items", []):
        snippet = item.get("snippet", {}).get("topLevelComment", {}).get("snippet", {})
        text = snippet.get("textDisplay", "")
        likes = snippet.get("likeCount", 0)

        for ts in _TS_PATTERN.findall(text):
            if ts not in scores:
                scores[ts] = {"count": 0, "likes": 0, "comment": text}
            scores[ts]["count"] += 1
            scores[ts]["likes"] += likes

    if not scores:
        return []

    ranked = sorted(
        scores.items(),
        key=lambda x: x[1]["count"] * 2 + min(x[1]["likes"], 10),
        reverse=True,
    )[:5]

    results = []
    for ts, data in ranked:
        preview = data["comment"][:60].strip()
        if len(data["comment"]) > 60:
            preview += "..."
        results.append({"timestamp": ts, "comment": preview})

    return results


def get_recommended_clips(video_id: str, max_clips: int = 3) -> list[dict]:
    """
    Fetch the public transcript for a YouTube video and return up to
    max_clips timestamp ranges that are likely worth clipping.

    Returns a list of dicts: {start_fmt, end_fmt, label}
    Returns [] if transcript is unavailable or no signals are found.
    """
    try:
        transcript = YouTubeTranscriptApi.get_transcript(video_id)
    except (TranscriptsDisabled, NoTranscriptFound, Exception):
        return []

    clips = []
    last_clip_start = -(_MIN_GAP_SECONDS + 1)

    for entry in transcript:
        label = _detect_label(entry["text"])
        if label is None:
            continue

        clip_start = max(0.0, entry["start"] - _PRE_BUFFER)
        if clip_start - last_clip_start < _MIN_GAP_SECONDS:
            continue  # too close to the previous clip

        clip_end = clip_start + _CLIP_DURATION
        clips.append({
            "start_fmt": _fmt(clip_start),
            "end_fmt": _fmt(clip_end),
            "label": label,
        })
        last_clip_start = clip_start

        if len(clips) >= max_clips:
            break

    return clips
