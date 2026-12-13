from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass
import json
import random
import time
from typing import Any, Callable

from googleapiclient.errors import HttpError

from youtube.db import YouTubeDatabase, is_fresh
from youtube.helpers import (
    count_words,
    normalize_comment_text,
    parse_iso8601_duration,
    resolve_channel_identifier,
    safe_int,
    strip_url,
    utc_now_iso,
)

_RETRYABLE_STATUSES = {429, 500, 502, 503, 504}
_QUOTA_REASONS = {"quotaExceeded", "dailyLimitExceeded", "quotaExceeded402"}


class QuotaExceededError(RuntimeError):
    """Raised when the YouTube Data API reports quota exhaustion."""


class CommentsDisabledError(RuntimeError):
    """Raised when comments are disabled on a video."""


class CacheMissError(RuntimeError):
    """Raised in --cache-only mode when requested metadata is absent from SQLite."""


class ResourceNotFoundError(RuntimeError):
    """Raised when a channel, playlist, or video does not exist."""


@dataclass
class QuotaTracker:
    units_used: int = 0
    api_calls: int = 0
    cache_hits: int = 0


def _parse_http_error(err: HttpError) -> tuple[int, list[str], str]:
    status = getattr(err.resp, "status", None) or 0
    raw = getattr(err, "content", b"")
    if isinstance(raw, bytes):
        text = raw.decode("utf-8", errors="replace")
    else:
        text = str(raw)
    reasons: list[str] = []
    message = text or str(err)
    try:
        payload = json.loads(text)
        err_obj = payload.get("error", {})
        message = err_obj.get("message", message)
        for item in err_obj.get("errors", []):
            reason = item.get("reason")
            if reason:
                reasons.append(reason)
    except (ValueError, TypeError, AttributeError):
        pass
    return int(status), reasons, message


def _execute_with_retry(
    request: Any,
    tracker: QuotaTracker,
    *,
    quota_cost: int = 1,
    max_retries: int = 4,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    for attempt in range(max_retries + 1):
        try:
            tracker.api_calls += 1
            tracker.units_used += quota_cost
            return request.execute()
        except HttpError as err:
            status, reasons, message = _parse_http_error(err)
            if any(r in _QUOTA_REASONS for r in reasons):
                raise QuotaExceededError(f"YouTube API quota exceeded: {message}") from err
            if "commentsDisabled" in reasons:
                raise CommentsDisabledError(message) from err
            if status in _RETRYABLE_STATUSES and attempt < max_retries:
                delay = min(30.0, (2 ** attempt) + random.uniform(0.0, 0.5))
                sleep_fn(delay)
                continue
            raise
    raise RuntimeError("Unreachable retry loop exit.")


def _channel_item_to_record(item: dict[str, Any], fetched_at: str) -> dict[str, Any]:
    snippet = item.get("snippet", {})
    stats = item.get("statistics", {})
    related = item.get("contentDetails", {}).get("relatedPlaylists", {})
    return {
        "channel_id": item["id"],
        "title": snippet.get("title"),
        "slug": snippet.get("customUrl"),
        "description": snippet.get("description"),
        "published_at": snippet.get("publishedAt"),
        "country": snippet.get("country"),
        "uploads_playlist_id": related.get("uploads"),
        "subscriber_count": safe_int(stats.get("subscriberCount")),
        "hidden_subscriber_count": 1 if stats.get("hiddenSubscriberCount") else 0,
        "video_count": safe_int(stats.get("videoCount")),
        "view_count": safe_int(stats.get("viewCount")),
        "raw_json": json.dumps(item, ensure_ascii=False),
        "fetched_at": fetched_at,
    }


def _video_item_to_record(item: dict[str, Any], fetched_at: str) -> dict[str, Any]:
    snippet = item.get("snippet", {})
    content = item.get("contentDetails", {})
    stats = item.get("statistics", {})
    duration_iso = content.get("duration")
    tags = snippet.get("tags") or []
    return {
        "video_id": item["id"],
        "channel_id": snippet.get("channelId"),
        "title": snippet.get("title"),
        "description": snippet.get("description"),
        "published_at": snippet.get("publishedAt"),
        "duration_iso": duration_iso,
        "duration_seconds": parse_iso8601_duration(duration_iso),
        "view_count": safe_int(stats.get("viewCount")),
        "like_count": safe_int(stats.get("likeCount")),
        "comment_count": safe_int(stats.get("commentCount")),
        "default_language": snippet.get("defaultLanguage"),
        "default_audio_language": snippet.get("defaultAudioLanguage"),
        "tags_json": json.dumps(tags, ensure_ascii=False),
        "availability_status": "available",
        "comments_status": "pending",
        "fetched_at": fetched_at,
        "error_message": None,
        "raw_json": json.dumps(item, ensure_ascii=False),
    }


def _unavailable_video_record(video_id: str, fetched_at: str, reason: str) -> dict[str, Any]:
    return {
        "video_id": video_id,
        "channel_id": None,
        "title": None,
        "description": None,
        "published_at": None,
        "duration_iso": None,
        "duration_seconds": None,
        "view_count": None,
        "like_count": None,
        "comment_count": None,
        "default_language": None,
        "default_audio_language": None,
        "tags_json": None,
        "availability_status": "unavailable",
        "comments_status": "unavailable",
        "fetched_at": fetched_at,
        "error_message": reason,
        "raw_json": None,
    }


def _comment_snippet_to_row(
    snippet: dict[str, Any],
    *,
    comment_id: str,
    video_id: str,
    thread_id: str,
    parent_id: str | None,
    is_reply: bool,
    video_channel_id: str | None,
    reply_count: int,
    replies_next_page_token: str | None,
    replies_complete: bool,
    captured_at: str,
) -> dict[str, Any]:
    text_original = snippet.get("textOriginal") or snippet.get("textDisplay") or ""
    text_display = snippet.get("textDisplay") or text_original
    text_clean = normalize_comment_text(text_original)
    author_channel_id = (snippet.get("authorChannelId") or {}).get("value")
    is_owner = bool(
        author_channel_id and video_channel_id and author_channel_id == video_channel_id
    )
    return {
        "comment_id": comment_id,
        "video_id": video_id,
        "thread_id": thread_id,
        "parent_id": parent_id,
        "is_reply": 1 if is_reply else 0,
        "comment_type": "reply" if is_reply else "comment",
        "author_display_name": snippet.get("authorDisplayName"),
        "author_channel_id": author_channel_id,
        "author_channel_url": snippet.get("authorChannelUrl"),
        "is_channel_owner": 1 if is_owner else 0,
        "text_original": text_original,
        "text_display": text_display,
        "text_clean": text_clean,
        "char_count": len(text_clean),
        "word_count": count_words(text_clean),
        "like_count": safe_int(snippet.get("likeCount")) or 0,
        "reply_count": reply_count,
        "published_at": snippet.get("publishedAt"),
        "updated_at": snippet.get("updatedAt"),
        "captured_at": captured_at,
        "replies_next_page_token": replies_next_page_token,
        "replies_complete": 1 if replies_complete else 0,
    }


def fetch_channel(
    db: YouTubeDatabase,
    youtube: Any | None,
    target: str,
    *,
    ttl_hours: float = 24.0,
    refresh: bool = False,
    cache_only: bool = False,
    tracker: QuotaTracker | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    tracker = tracker or QuotaTracker()
    channel_id, channel_handle = resolve_channel_identifier(target)
    cached = db.get_channel(channel_id=channel_id, handle=channel_handle)
    if cached and (cache_only or (not refresh and is_fresh(cached["fetched_at"], ttl_hours))):
        tracker.cache_hits += 1
        return cached
    if cache_only:
        raise CacheMissError(f"Channel '{target}' not found in cache.")
    if youtube is None:
        youtube = get_youtube_service_lazy()

    kwargs: dict[str, Any] = {"part": "snippet,statistics,contentDetails"}
    if channel_id:
        kwargs["id"] = channel_id
    else:
        kwargs["forHandle"] = channel_handle

    response = _execute_with_retry(
        youtube.channels().list(**kwargs),
        tracker,
        sleep_fn=sleep_fn,
    )
    items = response.get("items") or []
    if not items:
        raise ResourceNotFoundError(f"Channel not found: {target}")

    record = _channel_item_to_record(items[0], utc_now_iso())
    db.upsert_channel(record)
    return db.get_channel(channel_id=record["channel_id"]) or record


def _ensure_channels_cached(
    db: YouTubeDatabase,
    youtube: Any,
    channel_ids: list[str],
    *,
    ttl_hours: float,
    refresh: bool,
    tracker: QuotaTracker,
    sleep_fn: Callable[[float], None],
) -> None:
    needed: list[str] = []
    for cid in dict.fromkeys(c for c in channel_ids if c):
        cached = db.get_channel(channel_id=cid)
        if cached and not refresh and is_fresh(cached["fetched_at"], ttl_hours):
            tracker.cache_hits += 1
            continue
        needed.append(cid)

    for i in range(0, len(needed), 50):
        batch = needed[i : i + 50]
        response = _execute_with_retry(
            youtube.channels().list(
                part="snippet,statistics,contentDetails",
                id=",".join(batch),
            ),
            tracker,
            sleep_fn=sleep_fn,
        )
        now = utc_now_iso()
        for item in response.get("items") or []:
            db.upsert_channel(_channel_item_to_record(item, now))


def _ensure_videos_cached(
    db: YouTubeDatabase,
    youtube: Any,
    video_ids: list[str],
    *,
    ttl_hours: float,
    refresh: bool,
    tracker: QuotaTracker,
    sleep_fn: Callable[[float], None],
) -> None:
    needed: list[str] = []
    for vid in dict.fromkeys(v for v in video_ids if v):
        cached = db.get_video(vid)
        if cached and not refresh and is_fresh(cached["fetched_at"], ttl_hours):
            tracker.cache_hits += 1
            continue
        needed.append(vid)

    for i in range(0, len(needed), 50):
        batch = needed[i : i + 50]
        response = _execute_with_retry(
            youtube.videos().list(
                part="snippet,contentDetails,statistics,status",
                id=",".join(batch),
            ),
            tracker,
            sleep_fn=sleep_fn,
        )
        now = utc_now_iso()
        returned_items = response.get("items") or []
        returned_ids = {item["id"] for item in returned_items}
        records = [_video_item_to_record(item, now) for item in returned_items]
        for missing_id in batch:
            if missing_id not in returned_ids:
                records.append(
                    _unavailable_video_record(
                        missing_id,
                        now,
                        "Video unavailable (private, deleted, or removed)",
                    )
                )
        db.upsert_videos_metadata(records)


def fetch_playlist(
    db: YouTubeDatabase,
    youtube: Any | None,
    playlist_input: str,
    *,
    ttl_hours: float = 24.0,
    refresh: bool = False,
    cache_only: bool = False,
    exclude_video_ids: Collection[str] | None = None,
    tracker: QuotaTracker | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> tuple[dict[str, Any], list[dict[str, Any]], dict[str, Any] | None]:
    tracker = tracker or QuotaTracker()
    playlist_id = strip_url(playlist_input, id_type="playlist")
    excluded_set = {v for v in (exclude_video_ids or ()) if v}
    cached_playlist = db.get_playlist(playlist_id)
    if cached_playlist and (
        cache_only or (not refresh and is_fresh(cached_playlist["fetched_at"], ttl_hours))
    ):
        tracker.cache_hits += 1
        if not cache_only:
            missing_ids = [
                vid
                for vid in db.get_playlist_video_ids(playlist_id)
                if vid not in excluded_set and db.get_video(vid) is None
            ]
            if missing_ids:
                if youtube is None:
                    youtube = get_youtube_service_lazy()
                _ensure_videos_cached(
                    db,
                    youtube,
                    missing_ids,
                    ttl_hours=ttl_hours,
                    refresh=refresh,
                    tracker=tracker,
                    sleep_fn=sleep_fn,
                )
                newly_fetched = [db.get_video(vid) for vid in missing_ids]
                new_channel_ids = [
                    v["channel_id"] for v in newly_fetched if v and v.get("channel_id")
                ]
                if new_channel_ids:
                    _ensure_channels_cached(
                        db,
                        youtube,
                        new_channel_ids,
                        ttl_hours=ttl_hours,
                        refresh=refresh,
                        tracker=tracker,
                        sleep_fn=sleep_fn,
                    )
        videos = db.get_playlist_videos(playlist_id, exclude_video_ids=excluded_set)
        channel = (
            db.get_channel(channel_id=cached_playlist["channel_id"])
            if cached_playlist.get("channel_id")
            else None
        )
        return cached_playlist, videos, channel

    if cache_only:
        raise CacheMissError(f"Playlist '{playlist_id}' not found in cache.")
    if youtube is None:
        youtube = get_youtube_service_lazy()

    pl_resp = _execute_with_retry(
        youtube.playlists().list(part="snippet,contentDetails,status", id=playlist_id),
        tracker,
        sleep_fn=sleep_fn,
    )
    pl_items = pl_resp.get("items") or []
    if not pl_items:
        raise ResourceNotFoundError(f"Playlist not found: {playlist_id}")
    pl_raw = pl_items[0]
    pl_snippet = pl_raw.get("snippet", {})
    pl_content = pl_raw.get("contentDetails", {})
    now = utc_now_iso()
    db.upsert_playlist(
        {
            "playlist_id": pl_raw["id"],
            "channel_id": pl_snippet.get("channelId"),
            "title": pl_snippet.get("title"),
            "description": pl_snippet.get("description"),
            "published_at": pl_snippet.get("publishedAt"),
            "item_count": safe_int(pl_content.get("itemCount")),
            "raw_json": json.dumps(pl_raw, ensure_ascii=False),
            "fetched_at": now,
        }
    )

    seen_video_ids: set[str] = set()
    ordered_items: list[dict[str, Any]] = []
    page_token: str | None = None
    position_counter = 0

    while True:
        resp = _execute_with_retry(
            youtube.playlistItems().list(
                part="snippet,contentDetails",
                playlistId=playlist_id,
                maxResults=50,
                pageToken=page_token,
            ),
            tracker,
            sleep_fn=sleep_fn,
        )
        for item in resp.get("items") or []:
            snippet = item.get("snippet", {})
            content = item.get("contentDetails", {})
            vid = content.get("videoId") or (snippet.get("resourceId") or {}).get("videoId")
            if not vid or vid in seen_video_ids:
                continue
            seen_video_ids.add(vid)
            ordered_items.append(
                {
                    "playlist_id": playlist_id,
                    "video_id": vid,
                    "position": snippet.get("position", position_counter),
                    "added_at": content.get("videoPublishedAt") or snippet.get("publishedAt"),
                }
            )
            position_counter += 1
        page_token = resp.get("nextPageToken")
        if not page_token:
            break

    db.replace_playlist_items(playlist_id, ordered_items)

    video_ids = [item["video_id"] for item in ordered_items if item["video_id"] not in excluded_set]
    _ensure_videos_cached(
        db,
        youtube,
        video_ids,
        ttl_hours=ttl_hours,
        refresh=refresh,
        tracker=tracker,
        sleep_fn=sleep_fn,
    )

    videos = db.get_playlist_videos(playlist_id, exclude_video_ids=excluded_set)
    channel_ids = [pl_snippet.get("channelId")] + [v.get("channel_id") for v in videos]
    _ensure_channels_cached(
        db,
        youtube,
        [c for c in channel_ids if c],
        ttl_hours=ttl_hours,
        refresh=refresh,
        tracker=tracker,
        sleep_fn=sleep_fn,
    )

    playlist_row = db.get_playlist(playlist_id) or {}
    channel_row = (
        db.get_channel(channel_id=playlist_row.get("channel_id"))
        if playlist_row.get("channel_id")
        else None
    )
    return playlist_row, videos, channel_row


def fetch_video_metadata(
    db: YouTubeDatabase,
    youtube: Any | None,
    video_input: str,
    *,
    ttl_hours: float = 24.0,
    refresh: bool = False,
    cache_only: bool = False,
    tracker: QuotaTracker | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    tracker = tracker or QuotaTracker()
    video_id = strip_url(video_input, id_type="video")
    cached_video = db.get_video(video_id)
    if cached_video and (
        cache_only or (not refresh and is_fresh(cached_video["fetched_at"], ttl_hours))
    ):
        tracker.cache_hits += 1
        channel = (
            db.get_channel(channel_id=cached_video["channel_id"])
            if cached_video.get("channel_id")
            else None
        )
        return cached_video, channel

    if cache_only:
        raise CacheMissError(f"Video '{video_id}' not found in cache.")
    if youtube is None:
        youtube = get_youtube_service_lazy()

    _ensure_videos_cached(
        db,
        youtube,
        [video_id],
        ttl_hours=ttl_hours,
        refresh=refresh,
        tracker=tracker,
        sleep_fn=sleep_fn,
    )
    video_row = db.get_video(video_id)
    if not video_row:
        raise ResourceNotFoundError(f"Video not found: {video_id}")
    if video_row.get("channel_id"):
        _ensure_channels_cached(
            db,
            youtube,
            [video_row["channel_id"]],
            ttl_hours=ttl_hours,
            refresh=refresh,
            tracker=tracker,
            sleep_fn=sleep_fn,
        )
    channel_row = (
        db.get_channel(channel_id=video_row["channel_id"])
        if video_row.get("channel_id")
        else None
    )
    return video_row, channel_row


def _paginate_thread_replies(
    db: YouTubeDatabase,
    youtube: Any,
    *,
    video_id: str,
    video_channel_id: str | None,
    thread_id: str,
    start_page_token: str | None,
    remaining_cap: int | None,
    tracker: QuotaTracker,
    sleep_fn: Callable[[float], None],
) -> int:
    """Fetch remaining replies for a thread via comments.list and checkpoint per page."""
    written = 0
    page_token = start_page_token

    while True:
        if remaining_cap is not None and written >= remaining_cap:
            break
        try:
            resp = _execute_with_retry(
                youtube.comments().list(
                    part="snippet",
                    parentId=thread_id,
                    maxResults=100,
                    textFormat="plainText",
                    pageToken=page_token,
                ),
                tracker,
                sleep_fn=sleep_fn,
            )
        except QuotaExceededError:
            db.update_thread_reply_checkpoint(thread_id, page_token, complete=False)
            raise

        now = utc_now_iso()
        rows: list[dict[str, Any]] = []
        for item in resp.get("items") or []:
            rows.append(
                _comment_snippet_to_row(
                    item.get("snippet", {}),
                    comment_id=item["id"],
                    video_id=video_id,
                    thread_id=thread_id,
                    parent_id=thread_id,
                    is_reply=True,
                    video_channel_id=video_channel_id,
                    reply_count=0,
                    replies_next_page_token=None,
                    replies_complete=True,
                    captured_at=now,
                )
            )

        next_token = resp.get("nextPageToken")
        db.upsert_comments_batch(rows)
        db.update_thread_reply_checkpoint(thread_id, next_token, complete=(next_token is None))
        written += len(rows)
        page_token = next_token
        if not page_token:
            break

    return written


def fetch_video_comments(
    db: YouTubeDatabase,
    youtube: Any | None,
    video_id: str,
    *,
    mode: str = "full",
    max_comments: int | None = None,
    refresh: bool = False,
    tracker: QuotaTracker | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> int:
    """Fetch and checkpoint comments + replies for one video. Returns rows written."""
    tracker = tracker or QuotaTracker()
    video = db.get_video(video_id)
    if not video:
        raise ResourceNotFoundError(f"Video metadata missing for {video_id}")

    if video["availability_status"] == "unavailable":
        return 0
    if video["comments_status"] == "disabled" and not refresh:
        return 0
    if not refresh:
        if video["comments_status"] == "completed":
            tracker.cache_hits += 1
            return 0
        if mode == "sample" and video["comments_status"] == "sampled":
            tracker.cache_hits += 1
            return 0

    if youtube is None:
        youtube = get_youtube_service_lazy()

    order = "relevance" if mode == "sample" else "time"
    status = video["comments_status"]
    page_token: str | None = None
    skip_threads = False

    if refresh:
        db.reset_video_comment_state(video_id)
    elif mode == "full" and status == "sampled":
        # Upgrade from relevance PoC sample to full chronological history
        page_token = None
    elif status == "replies_in_progress" and not (mode == "full" and video.get("comments_order") == "relevance"):
        skip_threads = True
    elif status in ("in_progress", "quota_paused"):
        if mode == "full" and video.get("comments_order") == "relevance":
            page_token = None
        else:
            page_token = video.get("comments_next_page_token")

    video_channel_id = video.get("channel_id")
    written_total = 0

    if not skip_threads:
        while True:
            if max_comments is not None and written_total >= max_comments:
                break
            try:
                resp = _execute_with_retry(
                    youtube.commentThreads().list(
                        part="snippet,replies",
                        videoId=video_id,
                        order=order,
                        maxResults=100,
                        textFormat="plainText",
                        pageToken=page_token,
                    ),
                    tracker,
                    sleep_fn=sleep_fn,
                )
            except CommentsDisabledError as err:
                db.update_video_comment_state(
                    video_id,
                    comments_status="disabled",
                    comments_order=order,
                    comments_sample_limit=max_comments if mode == "sample" else None,
                    comments_next_page_token=None,
                    comments_fetched_at=utc_now_iso(),
                    error_message=str(err),
                )
                return written_total
            except QuotaExceededError as err:
                db.update_video_comment_state(
                    video_id,
                    comments_status="quota_paused",
                    comments_order=order,
                    comments_sample_limit=max_comments if mode == "sample" else None,
                    comments_next_page_token=page_token,
                    error_message=str(err),
                )
                raise

            now = utc_now_iso()
            page_rows: list[dict[str, Any]] = []
            items = resp.get("items") or []
            for thread in items:
                t_snippet = thread.get("snippet", {})
                top = t_snippet.get("topLevelComment", {})
                top_id = top.get("id") or thread.get("id")
                top_snippet = top.get("snippet", {})
                total_reply_count = safe_int(t_snippet.get("totalReplyCount")) or 0
                inline_replies = (thread.get("replies") or {}).get("comments") or []
                replies_complete = total_reply_count <= len(inline_replies)

                page_rows.append(
                    _comment_snippet_to_row(
                        top_snippet,
                        comment_id=top_id,
                        video_id=video_id,
                        thread_id=top_id,
                        parent_id=None,
                        is_reply=False,
                        video_channel_id=video_channel_id,
                        reply_count=total_reply_count,
                        replies_next_page_token=None,
                        replies_complete=replies_complete,
                        captured_at=now,
                    )
                )
                for reply in inline_replies:
                    page_rows.append(
                        _comment_snippet_to_row(
                            reply.get("snippet", {}),
                            comment_id=reply["id"],
                            video_id=video_id,
                            thread_id=top_id,
                            parent_id=top_id,
                            is_reply=True,
                            video_channel_id=video_channel_id,
                            reply_count=0,
                            replies_next_page_token=None,
                            replies_complete=True,
                            captured_at=now,
                        )
                    )

            next_token = resp.get("nextPageToken")
            projected_total = written_total + len(page_rows)
            hit_cap = max_comments is not None and projected_total >= max_comments

            if next_token is None:
                # Thread list exhausted: transition to reply check or completed
                step_status = "replies_in_progress"
                save_token = None
            elif hit_cap:
                step_status = "sampled" if mode == "sample" else "in_progress"
                save_token = None if mode == "sample" else next_token
            else:
                step_status = "in_progress"
                save_token = next_token

            db.upsert_comments_batch(
                page_rows,
                video_id=video_id,
                comments_status=step_status,
                comments_order=order,
                comments_sample_limit=max_comments if mode == "sample" else None,
                comments_next_page_token=save_token,
                comments_fetched_at=now if step_status == "sampled" else None,
            )
            written_total = projected_total
            page_token = next_token
            if not page_token or hit_cap:
                break

    # Check if any threads still need full reply pagination
    current_video = db.get_video(video_id) or video
    if current_video["comments_status"] == "sampled":
        return written_total
    if max_comments is not None and written_total >= max_comments:
        if current_video["comments_status"] == "replies_in_progress":
            if not db.get_threads_needing_replies(video_id):
                db.update_video_comment_state(
                    video_id,
                    comments_status="completed",
                    comments_order=order,
                    comments_sample_limit=None,
                    comments_next_page_token=None,
                    comments_fetched_at=utc_now_iso(),
                )
            elif mode == "sample":
                db.update_video_comment_state(
                    video_id,
                    comments_status="sampled",
                    comments_order=order,
                    comments_sample_limit=max_comments,
                    comments_next_page_token=None,
                    comments_fetched_at=utc_now_iso(),
                )
        return written_total

    pending_threads = db.get_threads_needing_replies(video_id)
    for th in pending_threads:
        remaining = (max_comments - written_total) if max_comments is not None else None
        if remaining is not None and remaining <= 0:
            break
        try:
            written_total += _paginate_thread_replies(
                db,
                youtube,
                video_id=video_id,
                video_channel_id=video_channel_id,
                thread_id=th["comment_id"],
                start_page_token=th["replies_next_page_token"],
                remaining_cap=remaining,
                tracker=tracker,
                sleep_fn=sleep_fn,
            )
        except QuotaExceededError as err:
            db.update_video_comment_state(
                video_id,
                comments_status="replies_in_progress",
                comments_order=order,
                comments_sample_limit=max_comments if mode == "sample" else None,
                comments_next_page_token=None,
                error_message=str(err),
            )
            raise

    remaining_after = db.get_threads_needing_replies(video_id)
    if not remaining_after and (
        current_video["comments_status"] == "replies_in_progress" or page_token is None
    ):
        db.update_video_comment_state(
            video_id,
            comments_status="completed",
            comments_order=order,
            comments_sample_limit=None,
            comments_next_page_token=None,
            comments_fetched_at=utc_now_iso(),
        )
    elif mode == "sample" and remaining_after:
        db.update_video_comment_state(
            video_id,
            comments_status="sampled",
            comments_order=order,
            comments_sample_limit=max_comments,
            comments_next_page_token=None,
            comments_fetched_at=utc_now_iso(),
        )

    return written_total


def get_youtube_service_lazy() -> Any:
    from youtube.helpers import get_youtube_service

    return get_youtube_service()
