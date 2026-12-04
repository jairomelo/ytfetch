from dotenv import load_dotenv
import os
from pathlib import Path
import json
from urllib.parse import urlparse, parse_qs
from googleapiclient.discovery import build

load_dotenv()

def get_youtube_service():
    api_key = os.getenv("YOUTUBE_API_KEY")
    if not api_key:
        raise ValueError("YOUTUBE_API_KEY not found in environment variables.")
    return build("youtube", "v3", developerKey=api_key)


def strip_url(url, id_type=None):
    """Extract a YouTube video ID, playlist ID, channel ID, or handle.

    If no type is specified, prefer the video ID when a URL contains both a
    video and a playlist. Return the original input if no matching ID is found.
    """
    parsed_url = urlparse(url if "://" in url or url.startswith("//") else "//" + url)
    host = (parsed_url.hostname or "").lower()
    if not (host == "youtu.be" or host == "youtube.com" or host.endswith(".youtube.com")
            or host == "youtube-nocookie.com" or host.endswith(".youtube-nocookie.com")):
        return url

    params = parse_qs(parsed_url.query)
    parts = parsed_url.path.strip("/").split("/")
    video_id = params.get("v", [None])[0]
    if not video_id:
        if host == "youtu.be" and parts[0]:
            video_id = parts[0]
        elif len(parts) > 1 and parts[0] in ("shorts", "embed", "live", "v"):
            video_id = parts[1]

    playlist_id = params.get("list", [None])[0]
    channel_id = None
    if parts[0].startswith("@"):
        channel_id = parts[0]
    elif len(parts) > 1 and parts[0] in ("channel", "c", "user"):
        channel_id = parts[1]

    if id_type == "video":
        return video_id or url
    if id_type == "playlist":
        return playlist_id or url
    if id_type == "channel":
        return channel_id or url
    if id_type is None:
        return video_id or playlist_id or channel_id or url
    return url

def save_to_json(data, folder, filename):
    Path(folder).mkdir(parents=True, exist_ok=True)
    with open(Path(folder) / filename, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=4)