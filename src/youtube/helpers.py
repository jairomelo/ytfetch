from __future__ import annotations

from datetime import datetime, timezone
import html
import json
import os
from pathlib import Path
import re
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

from dotenv import load_dotenv
from googleapiclient.discovery import build

load_dotenv()

_DURATION_RE = re.compile(
    r"^P(?:(?P<days>\d+)D)?(?:T(?:(?P<hours>\d+)H)?(?:(?P<minutes>\d+)M)?(?:(?P<seconds>\d+)S)?)?$"
)
_CHANNEL_ID_RE = re.compile(r"^UC[A-Za-z0-9_-]{20,}$")
_VIDEO_ID_RE = re.compile(r"^[A-Za-z0-9_-]+$")
_WHITESPACE_LINE_RE = re.compile(r"[ \t\u00a0]+")
_MULTI_NEWLINE_RE = re.compile(r"\n{3,}")
_SAFE_NAME_RE = re.compile(r"[^A-Za-z0-9._-]+")


def get_youtube_service() -> Any:
    api_key = os.getenv("YOUTUBE_API_KEY")
    if not api_key:
        raise ValueError("YOUTUBE_API_KEY not found in environment variables.")
    return build("youtube", "v3", developerKey=api_key)


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def parse_iso_datetime(value: str | None) -> datetime | None:
    if not value:
        return None
    normalized = value.strip()
    if normalized.endswith("Z"):
        normalized = normalized[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(normalized)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def safe_int(value: Any) -> int | None:
    if value is None or value == "":
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def strip_url(url: str, id_type: str | None = None) -> str:
    """Extract a YouTube video ID, playlist ID, channel ID, or handle.

    If no type is specified, prefer the video ID when a URL contains both a
    video and a playlist. Return the cleaned input if no matching ID is found.
    """
    raw = (url or "").strip()
    if not raw:
        return raw

    if raw.startswith("@") and "/" not in raw and "?" not in raw:
        return raw

    parsed_url = urlparse(raw if "://" in raw or raw.startswith("//") else "//" + raw)
    host = (parsed_url.hostname or "").lower()
    if not (
        host == "youtu.be"
        or host == "youtube.com"
        or host.endswith(".youtube.com")
        or host == "youtube-nocookie.com"
        or host.endswith(".youtube-nocookie.com")
    ):
        return raw

    params = parse_qs(parsed_url.query)
    parts = [unquote(p) for p in parsed_url.path.strip("/").split("/") if p]

    video_id = params.get("v", [None])[0]
    if not video_id:
        if host == "youtu.be" and parts:
            video_id = parts[0]
        elif len(parts) > 1 and parts[0] in ("shorts", "embed", "live", "v"):
            video_id = parts[1]

    playlist_id = params.get("list", [None])[0]
    channel_id = None
    if parts:
        if parts[0].startswith("@"):
            channel_id = parts[0]
        elif len(parts) > 1 and parts[0] in ("channel", "c", "user"):
            channel_id = parts[1]

    if id_type == "video":
        return video_id or raw
    if id_type == "playlist":
        return playlist_id or raw
    if id_type == "channel":
        return channel_id or raw
    if id_type is None:
        return video_id or playlist_id or channel_id or raw
    return raw


def resolve_channel_identifier(value: str) -> tuple[str | None, str | None]:
    """Return (channel_id, channel_handle) from a URL, handle, or channel ID."""
    extracted = strip_url(value, id_type="channel").strip()
    if extracted.startswith("@"):
        return None, extracted
    if _CHANNEL_ID_RE.match(extracted):
        return extracted, None
    return None, extracted if extracted.startswith("@") else f"@{extracted}"


def resolve_video_id(value: str) -> str:
    """Return a normalized YouTube video ID from a URL or raw ID."""
    raw = (value or "").strip()
    if not raw:
        raise ValueError("Video URL or ID cannot be empty.")
    extracted = strip_url(raw, id_type="video").strip()
    if not extracted or not _VIDEO_ID_RE.match(extracted):
        raise ValueError(f"Could not extract a YouTube video ID from '{value}'.")
    return extracted


def video_url(video_id: str) -> str:
    return f"https://www.youtube.com/watch?v={video_id}"


def playlist_url(playlist_id: str) -> str:
    return f"https://www.youtube.com/playlist?list={playlist_id}"


def channel_url(channel_id: str, slug: str | None = None) -> str:
    if slug and slug.startswith("@"):
        return f"https://www.youtube.com/{slug}"
    if slug:
        return f"https://www.youtube.com/{slug.lstrip('/')}"
    return f"https://www.youtube.com/channel/{channel_id}"


def parse_iso8601_duration(duration_str: str | None) -> int | None:
    if not duration_str:
        return None
    match = _DURATION_RE.match(duration_str.strip())
    if not match:
        return None
    days = int(match.group("days") or 0)
    hours = int(match.group("hours") or 0)
    minutes = int(match.group("minutes") or 0)
    seconds = int(match.group("seconds") or 0)
    return days * 86400 + hours * 3600 + minutes * 60 + seconds


def normalize_line_separators(text: str | None) -> str:
    """Convert Unicode line/paragraph separators to standard newlines."""
    if not text:
        return ""
    return text.replace("\u2028", "\n").replace("\u0085", "\n").replace("\u2029", "\n\n")


def escape_json_line_separators(serialized: str) -> str:
    """Escape literal U+2028/U+2029 in a serialized JSON string."""
    return serialized.replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")


def dump_json(data: Any, **kwargs: Any) -> str:
    kwargs.setdefault("ensure_ascii", False)
    return escape_json_line_separators(json.dumps(data, **kwargs))


def normalize_comment_text(text: str | None) -> str:
    """Lightly normalize comment text for NLP/embeddings without losing casing or punctuation."""
    if not text:
        return ""
    unescaped = html.unescape(text)
    normalized = unescaped.replace("\r\n", "\n").replace("\r", "\n")
    normalized = normalize_line_separators(normalized)
    lines = [_WHITESPACE_LINE_RE.sub(" ", line).strip() for line in normalized.split("\n")]
    joined = "\n".join(lines)
    return _MULTI_NEWLINE_RE.sub("\n\n", joined).strip()


def count_words(text: str | None) -> int:
    if not text:
        return 0
    return len(text.split())


def sanitize_filename(value: str) -> str:
    cleaned = _SAFE_NAME_RE.sub("_", value.strip())
    return cleaned.strip("._-") or "target"


def save_to_json(data: Any, folder: str | Path, filename: str) -> Path:
    out_dir = Path(folder)
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / filename
    with open(out_path, "w", encoding="utf-8") as f:
        f.write(dump_json(data, indent=2))
    return out_path
