from __future__ import annotations

from collections.abc import Collection
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3
from typing import Any

from youtube.helpers import parse_iso_datetime, utc_now_iso

DEFAULT_DB_PATH = Path("cache") / "youtube.db"

_SCHEMA_SQL = """
PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS channels (
    channel_id TEXT PRIMARY KEY,
    title TEXT,
    slug TEXT,
    description TEXT,
    published_at TEXT,
    country TEXT,
    uploads_playlist_id TEXT,
    subscriber_count INTEGER,
    hidden_subscriber_count INTEGER NOT NULL DEFAULT 0,
    video_count INTEGER,
    view_count INTEGER,
    raw_json TEXT,
    fetched_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS playlists (
    playlist_id TEXT PRIMARY KEY,
    channel_id TEXT,
    title TEXT,
    description TEXT,
    published_at TEXT,
    item_count INTEGER,
    raw_json TEXT,
    fetched_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS playlist_items (
    playlist_id TEXT NOT NULL,
    video_id TEXT NOT NULL,
    position INTEGER NOT NULL,
    added_at TEXT,
    PRIMARY KEY (playlist_id, video_id)
);

CREATE TABLE IF NOT EXISTS videos (
    video_id TEXT PRIMARY KEY,
    channel_id TEXT,
    title TEXT,
    description TEXT,
    published_at TEXT,
    duration_iso TEXT,
    duration_seconds INTEGER,
    view_count INTEGER,
    like_count INTEGER,
    comment_count INTEGER,
    default_language TEXT,
    default_audio_language TEXT,
    tags_json TEXT,
    availability_status TEXT NOT NULL DEFAULT 'available',
    comments_status TEXT NOT NULL DEFAULT 'pending',
    comments_order TEXT,
    comments_sample_limit INTEGER,
    comments_next_page_token TEXT,
    comments_fetched_at TEXT,
    fetched_at TEXT NOT NULL,
    error_message TEXT,
    raw_json TEXT
);

CREATE TABLE IF NOT EXISTS comments (
    comment_id TEXT PRIMARY KEY,
    video_id TEXT NOT NULL,
    thread_id TEXT NOT NULL,
    parent_id TEXT,
    is_reply INTEGER NOT NULL,
    comment_type TEXT NOT NULL,
    author_display_name TEXT,
    author_channel_id TEXT,
    author_channel_url TEXT,
    is_channel_owner INTEGER NOT NULL DEFAULT 0,
    text_original TEXT,
    text_display TEXT,
    text_clean TEXT,
    char_count INTEGER NOT NULL DEFAULT 0,
    word_count INTEGER NOT NULL DEFAULT 0,
    like_count INTEGER NOT NULL DEFAULT 0,
    reply_count INTEGER NOT NULL DEFAULT 0,
    published_at TEXT,
    updated_at TEXT,
    captured_at TEXT NOT NULL,
    replies_next_page_token TEXT,
    replies_complete INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS capture_runs (
    run_id TEXT PRIMARY KEY,
    target_type TEXT NOT NULL,
    target_id TEXT NOT NULL,
    mode TEXT NOT NULL,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    status TEXT NOT NULL,
    quota_units_estimated INTEGER NOT NULL DEFAULT 0,
    videos_processed INTEGER NOT NULL DEFAULT 0,
    comments_written INTEGER NOT NULL DEFAULT 0,
    notes TEXT
);

CREATE INDEX IF NOT EXISTS idx_comments_video_id ON comments(video_id);
CREATE INDEX IF NOT EXISTS idx_comments_thread_id ON comments(thread_id);
CREATE INDEX IF NOT EXISTS idx_playlist_items_video ON playlist_items(video_id);
CREATE INDEX IF NOT EXISTS idx_videos_channel ON videos(channel_id);
CREATE INDEX IF NOT EXISTS idx_channels_slug ON channels(LOWER(slug));
"""


def is_fresh(fetched_at: str | None, ttl_hours: float) -> bool:
    if ttl_hours <= 0 or not fetched_at:
        return False
    dt = parse_iso_datetime(fetched_at)
    if dt is None:
        return False
    return (datetime.now(timezone.utc) - dt) < timedelta(hours=ttl_hours)


def _video_exclusion_clause(
    column: str, exclude_video_ids: Collection[str] | None
) -> tuple[str, tuple[str, ...]]:
    excluded = tuple(dict.fromkeys(v for v in (exclude_video_ids or ()) if v))
    if not excluded:
        return "", ()
    placeholders = ",".join("?" for _ in excluded)
    return f" AND {column} NOT IN ({placeholders})", excluded


class YouTubeDatabase:
    def __init__(self, db_path: str | Path = DEFAULT_DB_PATH) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(self.db_path)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(_SCHEMA_SQL)
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()

    def __enter__(self) -> YouTubeDatabase:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    # ------------------------------------------------------------------
    # Channels
    # ------------------------------------------------------------------
    def get_channel(
        self, channel_id: str | None = None, handle: str | None = None
    ) -> dict[str, Any] | None:
        if channel_id:
            row = self.conn.execute(
                "SELECT * FROM channels WHERE channel_id = ?", (channel_id,)
            ).fetchone()
            return dict(row) if row else None
        if handle:
            normalized = handle if handle.startswith("@") else f"@{handle}"
            row = self.conn.execute(
                "SELECT * FROM channels WHERE LOWER(slug) = LOWER(?) OR LOWER(slug) = LOWER(?)",
                (normalized, handle.lstrip("@")),
            ).fetchone()
            return dict(row) if row else None
        return None

    def upsert_channel(self, data: dict[str, Any]) -> None:
        self.conn.execute(
            """
            INSERT INTO channels (
                channel_id, title, slug, description, published_at, country,
                uploads_playlist_id, subscriber_count, hidden_subscriber_count,
                video_count, view_count, raw_json, fetched_at
            ) VALUES (
                :channel_id, :title, :slug, :description, :published_at, :country,
                :uploads_playlist_id, :subscriber_count, :hidden_subscriber_count,
                :video_count, :view_count, :raw_json, :fetched_at
            )
            ON CONFLICT(channel_id) DO UPDATE SET
                title = excluded.title,
                slug = excluded.slug,
                description = excluded.description,
                published_at = excluded.published_at,
                country = excluded.country,
                uploads_playlist_id = excluded.uploads_playlist_id,
                subscriber_count = excluded.subscriber_count,
                hidden_subscriber_count = excluded.hidden_subscriber_count,
                video_count = excluded.video_count,
                view_count = excluded.view_count,
                raw_json = excluded.raw_json,
                fetched_at = excluded.fetched_at
            """,
            data,
        )
        self.conn.commit()

    # ------------------------------------------------------------------
    # Playlists & Playlist Items
    # ------------------------------------------------------------------
    def get_playlist(self, playlist_id: str) -> dict[str, Any] | None:
        row = self.conn.execute(
            "SELECT * FROM playlists WHERE playlist_id = ?", (playlist_id,)
        ).fetchone()
        return dict(row) if row else None

    def upsert_playlist(self, data: dict[str, Any]) -> None:
        self.conn.execute(
            """
            INSERT INTO playlists (
                playlist_id, channel_id, title, description, published_at,
                item_count, raw_json, fetched_at
            ) VALUES (
                :playlist_id, :channel_id, :title, :description, :published_at,
                :item_count, :raw_json, :fetched_at
            )
            ON CONFLICT(playlist_id) DO UPDATE SET
                channel_id = excluded.channel_id,
                title = excluded.title,
                description = excluded.description,
                published_at = excluded.published_at,
                item_count = excluded.item_count,
                raw_json = excluded.raw_json,
                fetched_at = excluded.fetched_at
            """,
            data,
        )
        self.conn.commit()

    def replace_playlist_items(self, playlist_id: str, items: list[dict[str, Any]]) -> None:
        with self.conn:
            self.conn.execute("DELETE FROM playlist_items WHERE playlist_id = ?", (playlist_id,))
            self.conn.executemany(
                """
                INSERT INTO playlist_items (playlist_id, video_id, position, added_at)
                VALUES (:playlist_id, :video_id, :position, :added_at)
                ON CONFLICT(playlist_id, video_id) DO UPDATE SET
                    position = MIN(playlist_items.position, excluded.position),
                    added_at = COALESCE(playlist_items.added_at, excluded.added_at)
                """,
                items,
            )

    def get_playlist_videos(
        self, playlist_id: str, *, exclude_video_ids: Collection[str] | None = None
    ) -> list[dict[str, Any]]:
        clause, excluded_params = _video_exclusion_clause("pi.video_id", exclude_video_ids)
        rows = self.conn.execute(
            f"""
            SELECT v.*, pi.position AS playlist_position, pi.added_at AS playlist_added_at
            FROM playlist_items pi
            JOIN videos v ON v.video_id = pi.video_id
            WHERE pi.playlist_id = ?{clause}
            ORDER BY pi.position ASC
            """,
            (playlist_id, *excluded_params),
        ).fetchall()
        return [dict(r) for r in rows]

    def get_playlist_video_ids(self, playlist_id: str) -> list[str]:
        rows = self.conn.execute(
            "SELECT video_id FROM playlist_items WHERE playlist_id = ? ORDER BY position ASC",
            (playlist_id,),
        ).fetchall()
        return [r["video_id"] for r in rows]

    # ------------------------------------------------------------------
    # Videos & Comment Checkpoints
    # ------------------------------------------------------------------
    def get_video(self, video_id: str) -> dict[str, Any] | None:
        row = self.conn.execute(
            "SELECT * FROM videos WHERE video_id = ?", (video_id,)
        ).fetchone()
        return dict(row) if row else None

    def get_channel_videos(
        self, channel_id: str, *, exclude_video_ids: Collection[str] | None = None
    ) -> list[dict[str, Any]]:
        clause, excluded_params = _video_exclusion_clause("video_id", exclude_video_ids)
        rows = self.conn.execute(
            f"""
            SELECT * FROM videos
            WHERE channel_id = ?{clause}
            ORDER BY published_at DESC, video_id ASC
            """,
            (channel_id, *excluded_params),
        ).fetchall()
        return [dict(r) for r in rows]

    def upsert_videos_metadata(self, videos: list[dict[str, Any]]) -> None:
        if not videos:
            return
        with self.conn:
            self.conn.executemany(
                """
                INSERT INTO videos (
                    video_id, channel_id, title, description, published_at,
                    duration_iso, duration_seconds, view_count, like_count,
                    comment_count, default_language, default_audio_language,
                    tags_json, availability_status, comments_status, fetched_at,
                    error_message, raw_json
                ) VALUES (
                    :video_id, :channel_id, :title, :description, :published_at,
                    :duration_iso, :duration_seconds, :view_count, :like_count,
                    :comment_count, :default_language, :default_audio_language,
                    :tags_json, :availability_status, :comments_status, :fetched_at,
                    :error_message, :raw_json
                )
                ON CONFLICT(video_id) DO UPDATE SET
                    channel_id = COALESCE(excluded.channel_id, videos.channel_id),
                    title = COALESCE(excluded.title, videos.title),
                    description = COALESCE(excluded.description, videos.description),
                    published_at = COALESCE(excluded.published_at, videos.published_at),
                    duration_iso = COALESCE(excluded.duration_iso, videos.duration_iso),
                    duration_seconds = COALESCE(excluded.duration_seconds, videos.duration_seconds),
                    view_count = COALESCE(excluded.view_count, videos.view_count),
                    like_count = COALESCE(excluded.like_count, videos.like_count),
                    comment_count = COALESCE(excluded.comment_count, videos.comment_count),
                    default_language = COALESCE(excluded.default_language, videos.default_language),
                    default_audio_language = COALESCE(excluded.default_audio_language, videos.default_audio_language),
                    tags_json = COALESCE(excluded.tags_json, videos.tags_json),
                    availability_status = excluded.availability_status,
                    fetched_at = excluded.fetched_at,
                    raw_json = COALESCE(excluded.raw_json, videos.raw_json),
                    error_message = CASE
                        WHEN excluded.availability_status = 'unavailable' THEN excluded.error_message
                        ELSE videos.error_message
                    END
                """,
                videos,
            )

    def update_video_comment_state(
        self,
        video_id: str,
        *,
        comments_status: str,
        comments_order: str | None = None,
        comments_sample_limit: int | None = None,
        comments_next_page_token: str | None = None,
        comments_fetched_at: str | None = None,
        error_message: str | None = None,
    ) -> None:
        with self.conn:
            self.conn.execute(
                """
                UPDATE videos SET
                    comments_status = ?,
                    comments_order = COALESCE(?, comments_order),
                    comments_sample_limit = ?,
                    comments_next_page_token = ?,
                    comments_fetched_at = COALESCE(?, comments_fetched_at),
                    error_message = ?
                WHERE video_id = ?
                """,
                (
                    comments_status,
                    comments_order,
                    comments_sample_limit,
                    comments_next_page_token,
                    comments_fetched_at,
                    error_message,
                    video_id,
                ),
            )

    def reset_video_comment_state(self, video_id: str) -> None:
        with self.conn:
            self.conn.execute(
                """
                UPDATE videos SET
                    comments_status = 'pending',
                    comments_order = NULL,
                    comments_sample_limit = NULL,
                    comments_next_page_token = NULL,
                    error_message = NULL
                WHERE video_id = ?
                """,
                (video_id,),
            )

    # ------------------------------------------------------------------
    # Comments & Reply Checkpoints
    # ------------------------------------------------------------------
    def upsert_comments_batch(
        self,
        comments: list[dict[str, Any]],
        *,
        video_id: str | None = None,
        comments_status: str | None = None,
        comments_order: str | None = None,
        comments_sample_limit: int | None = None,
        comments_next_page_token: str | None = None,
        comments_fetched_at: str | None = None,
    ) -> int:
        """Atomically persist a page of comments and optionally update the video checkpoint."""
        with self.conn:
            if comments:
                self.conn.executemany(
                    """
                    INSERT INTO comments (
                        comment_id, video_id, thread_id, parent_id, is_reply, comment_type,
                        author_display_name, author_channel_id, author_channel_url,
                        is_channel_owner, text_original, text_display, text_clean,
                        char_count, word_count, like_count, reply_count,
                        published_at, updated_at, captured_at,
                        replies_next_page_token, replies_complete
                    ) VALUES (
                        :comment_id, :video_id, :thread_id, :parent_id, :is_reply, :comment_type,
                        :author_display_name, :author_channel_id, :author_channel_url,
                        :is_channel_owner, :text_original, :text_display, :text_clean,
                        :char_count, :word_count, :like_count, :reply_count,
                        :published_at, :updated_at, :captured_at,
                        :replies_next_page_token, :replies_complete
                    )
                    ON CONFLICT(comment_id) DO UPDATE SET
                        author_display_name = excluded.author_display_name,
                        author_channel_id = excluded.author_channel_id,
                        author_channel_url = excluded.author_channel_url,
                        is_channel_owner = excluded.is_channel_owner,
                        text_original = excluded.text_original,
                        text_display = excluded.text_display,
                        text_clean = excluded.text_clean,
                        char_count = excluded.char_count,
                        word_count = excluded.word_count,
                        like_count = excluded.like_count,
                        reply_count = excluded.reply_count,
                        updated_at = excluded.updated_at,
                        captured_at = excluded.captured_at,
                        replies_next_page_token = CASE
                            WHEN comments.replies_complete = 1 THEN NULL
                            ELSE excluded.replies_next_page_token
                        END,
                        replies_complete = MAX(comments.replies_complete, excluded.replies_complete)
                    """,
                    comments,
                )
            if video_id is not None and comments_status is not None:
                self.conn.execute(
                    """
                    UPDATE videos SET
                        comments_status = ?,
                        comments_order = COALESCE(?, comments_order),
                        comments_sample_limit = ?,
                        comments_next_page_token = ?,
                        comments_fetched_at = COALESCE(?, comments_fetched_at),
                        error_message = NULL
                    WHERE video_id = ?
                    """,
                    (
                        comments_status,
                        comments_order,
                        comments_sample_limit,
                        comments_next_page_token,
                        comments_fetched_at,
                        video_id,
                    ),
                )
        return len(comments)

    def update_thread_reply_checkpoint(
        self, thread_id: str, next_page_token: str | None, complete: bool
    ) -> None:
        with self.conn:
            self.conn.execute(
                """
                UPDATE comments
                SET replies_next_page_token = ?, replies_complete = ?
                WHERE comment_id = ?
                """,
                (None if complete else next_page_token, 1 if complete else 0, thread_id),
            )

    def get_threads_needing_replies(self, video_id: str) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            """
            SELECT comment_id, reply_count, replies_next_page_token
            FROM comments
            WHERE video_id = ? AND is_reply = 0 AND replies_complete = 0
            ORDER BY published_at DESC, comment_id ASC
            """,
            (video_id,),
        ).fetchall()
        return [dict(r) for r in rows]

    def count_video_comments(self, video_id: str) -> dict[str, int]:
        row = self.conn.execute(
            """
            SELECT
                COALESCE(SUM(CASE WHEN is_reply = 0 THEN 1 ELSE 0 END), 0) AS top_level,
                COALESCE(SUM(CASE WHEN is_reply = 1 THEN 1 ELSE 0 END), 0) AS replies,
                COUNT(*) AS total
            FROM comments
            WHERE video_id = ?
            """,
            (video_id,),
        ).fetchone()
        return {
            "top_level": int(row["top_level"]),
            "replies": int(row["replies"]),
            "total": int(row["total"]),
        }

    def count_comments_by_video(self, video_ids: list[str]) -> dict[str, dict[str, int]]:
        if not video_ids:
            return {}
        placeholders = ",".join("?" for _ in video_ids)
        rows = self.conn.execute(
            f"""
            SELECT
                video_id,
                SUM(CASE WHEN is_reply = 0 THEN 1 ELSE 0 END) AS top_level,
                SUM(CASE WHEN is_reply = 1 THEN 1 ELSE 0 END) AS replies,
                COUNT(*) AS total
            FROM comments
            WHERE video_id IN ({placeholders})
            GROUP BY video_id
            """,
            video_ids,
        ).fetchall()
        return {
            r["video_id"]: {
                "top_level": int(r["top_level"] or 0),
                "replies": int(r["replies"] or 0),
                "total": int(r["total"] or 0),
            }
            for r in rows
        }

    # ------------------------------------------------------------------
    # Capture Runs
    # ------------------------------------------------------------------
    def start_run(self, run_id: str, target_type: str, target_id: str, mode: str) -> None:
        with self.conn:
            self.conn.execute(
                """
                INSERT INTO capture_runs (run_id, target_type, target_id, mode, started_at, status)
                VALUES (?, ?, ?, ?, ?, 'running')
                """,
                (run_id, target_type, target_id, mode, utc_now_iso()),
            )

    def finish_run(
        self,
        run_id: str,
        *,
        status: str,
        quota_units_estimated: int,
        videos_processed: int,
        comments_written: int,
        notes: str | None = None,
    ) -> None:
        with self.conn:
            self.conn.execute(
                """
                UPDATE capture_runs SET
                    finished_at = ?,
                    status = ?,
                    quota_units_estimated = ?,
                    videos_processed = ?,
                    comments_written = ?,
                    notes = ?
                WHERE run_id = ?
                """,
                (
                    utc_now_iso(),
                    status,
                    quota_units_estimated,
                    videos_processed,
                    comments_written,
                    notes,
                    run_id,
                ),
            )

    # ------------------------------------------------------------------
    # Export Queries
    # ------------------------------------------------------------------
    def query_export_rows(
        self,
        target_type: str,
        target_id: str,
        *,
        exclude_video_ids: Collection[str] | None = None,
    ) -> list[dict[str, Any]]:
        if target_type == "playlist":
            clause, excluded_params = _video_exclusion_clause("pi.video_id", exclude_video_ids)
            sql = f"""
            SELECT
                c.comment_id,
                c.thread_id,
                c.parent_id,
                c.is_reply,
                c.comment_type,
                c.video_id,
                v.title AS video_title,
                v.published_at AS video_published_at,
                pi.playlist_id AS playlist_id,
                v.channel_id AS channel_id,
                ch.title AS channel_title,
                c.author_display_name,
                c.author_channel_id,
                c.author_channel_url,
                c.is_channel_owner,
                c.text_original,
                c.text_clean,
                c.char_count,
                c.word_count,
                c.like_count,
                c.reply_count,
                c.published_at,
                c.updated_at,
                c.captured_at
            FROM playlist_items pi
            JOIN videos v ON v.video_id = pi.video_id
            JOIN comments c ON c.video_id = v.video_id
            LEFT JOIN channels ch ON ch.channel_id = v.channel_id
            WHERE pi.playlist_id = ?{clause}
            ORDER BY pi.position ASC, c.thread_id ASC, c.is_reply ASC, c.published_at ASC, c.comment_id ASC
            """
            params = (target_id, *excluded_params)
        elif target_type == "channel":
            clause, excluded_params = _video_exclusion_clause("v.video_id", exclude_video_ids)
            sql = f"""
            SELECT
                c.comment_id,
                c.thread_id,
                c.parent_id,
                c.is_reply,
                c.comment_type,
                c.video_id,
                v.title AS video_title,
                v.published_at AS video_published_at,
                NULL AS playlist_id,
                v.channel_id AS channel_id,
                ch.title AS channel_title,
                c.author_display_name,
                c.author_channel_id,
                c.author_channel_url,
                c.is_channel_owner,
                c.text_original,
                c.text_clean,
                c.char_count,
                c.word_count,
                c.like_count,
                c.reply_count,
                c.published_at,
                c.updated_at,
                c.captured_at
            FROM videos v
            JOIN comments c ON c.video_id = v.video_id
            LEFT JOIN channels ch ON ch.channel_id = v.channel_id
            WHERE v.channel_id = ?{clause}
            ORDER BY v.published_at DESC, c.thread_id ASC, c.is_reply ASC, c.published_at ASC, c.comment_id ASC
            """
            params = (target_id, *excluded_params)
        elif target_type == "video":
            clause, excluded_params = _video_exclusion_clause("c.video_id", exclude_video_ids)
            sql = f"""
            SELECT
                c.comment_id,
                c.thread_id,
                c.parent_id,
                c.is_reply,
                c.comment_type,
                c.video_id,
                v.title AS video_title,
                v.published_at AS video_published_at,
                NULL AS playlist_id,
                v.channel_id AS channel_id,
                ch.title AS channel_title,
                c.author_display_name,
                c.author_channel_id,
                c.author_channel_url,
                c.is_channel_owner,
                c.text_original,
                c.text_clean,
                c.char_count,
                c.word_count,
                c.like_count,
                c.reply_count,
                c.published_at,
                c.updated_at,
                c.captured_at
            FROM comments c
            JOIN videos v ON v.video_id = c.video_id
            LEFT JOIN channels ch ON ch.channel_id = v.channel_id
            WHERE c.video_id = ?{clause}
            ORDER BY c.thread_id ASC, c.is_reply ASC, c.published_at ASC, c.comment_id ASC
            """
            params = (target_id, *excluded_params)
        else:
            raise ValueError(f"Unsupported target_type: {target_type}")

        rows = self.conn.execute(sql, params).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            item = dict(r)
            item["is_reply"] = bool(item["is_reply"])
            item["is_channel_owner"] = bool(item["is_channel_owner"])
            out.append(item)
        return out
