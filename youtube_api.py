"""YouTube Data API v3 client for yt-channel-revenue-scout.

Quota-optimized flow (avoids expensive search.list 100-unit calls):
1. channels.list (1 unit) -> extract contentDetails.relatedPlaylists.uploads
2. playlistItems.list (1 unit / page of 50) -> collect all video IDs
3. videos.list (1 unit / batch of 50) -> fetch snippet, statistics, contentDetails
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Callable
from urllib.parse import unquote, urlparse

import requests

YOUTUBE_API_BASE = "https://www.googleapis.com/youtube/v3"

_ISO8601_DURATION_RE = re.compile(
    r"^P(?:(?P<days>\d+)D)?(?:T(?:(?P<hours>\d+)H)?(?:(?P<minutes>\d+)M)?(?:(?P<seconds>\d+)S)?)?$"
)
_CHANNEL_ID_RE = re.compile(r"^UC[A-Za-z0-9_-]{22}$")


class YouTubeAPIError(Exception):
    """Raised when YouTube Data API returns an error or invalid response."""

    def __init__(self, message: str, reason: str | None = None, status_code: int | None = None):
        super().__init__(message)
        self.reason = reason
        self.status_code = status_code


@dataclass(frozen=True)
class ChannelIdentifier:
    """Normalized representation of a YouTube channel target."""

    raw: str
    lookup_type: str  # "id" | "forHandle" | "forUsername"
    value: str


def parse_iso8601_duration(duration: str | None) -> int:
    """Parse an ISO 8601 duration string (e.g. 'PT1M30S', 'P1DT2H') into total seconds."""
    if not duration or not isinstance(duration, str):
        return 0
    match = _ISO8601_DURATION_RE.match(duration.strip())
    if not match:
        return 0
    days = int(match.group("days") or 0)
    hours = int(match.group("hours") or 0)
    minutes = int(match.group("minutes") or 0)
    seconds = int(match.group("seconds") or 0)
    return days * 86400 + hours * 3600 + minutes * 60 + seconds


def normalize_channel_input(raw_input: str) -> ChannelIdentifier:
    """Normalize a YouTube handle, channel URL, or UC... channel ID."""
    cleaned = (raw_input or "").strip()
    if not cleaned:
        raise ValueError("Vui lòng nhập Handle, URL hoặc Channel ID hợp lệ.")

    # Direct Channel ID (UC + 22 chars)
    if _CHANNEL_ID_RE.match(cleaned):
        return ChannelIdentifier(raw=raw_input, lookup_type="id", value=cleaned)

    # Direct Handle (@name)
    if cleaned.startswith("@") and "/" not in cleaned and " " not in cleaned:
        handle = cleaned.lstrip("@")
        if not handle:
            raise ValueError(f"Handle không hợp lệ: '{raw_input}'")
        return ChannelIdentifier(raw=raw_input, lookup_type="forHandle", value=f"@{handle}")

    # URL parsing (support URLs without scheme like youtube.com/@handle)
    candidate_url = cleaned
    if "youtube.com" in cleaned.lower() or "youtu.be" in cleaned.lower():
        if not re.match(r"^https?://", cleaned, re.IGNORECASE):
            candidate_url = f"https://{cleaned}"
        parsed = urlparse(candidate_url)
        path_parts = [unquote(part) for part in parsed.path.split("/") if part]

        if not path_parts:
            raise ValueError(f"URL kênh không chứa định danh kênh: '{raw_input}'")

        first = path_parts[0]
        if first.startswith("@"):
            return ChannelIdentifier(raw=raw_input, lookup_type="forHandle", value=first)

        if first.lower() == "channel" and len(path_parts) >= 2:
            channel_id = path_parts[1]
            if not _CHANNEL_ID_RE.match(channel_id):
                raise ValueError(f"Channel ID trong URL không hợp lệ: '{channel_id}'")
            return ChannelIdentifier(raw=raw_input, lookup_type="id", value=channel_id)

        if first.lower() == "user" and len(path_parts) >= 2:
            return ChannelIdentifier(raw=raw_input, lookup_type="forUsername", value=path_parts[1])

        if first.lower() == "c" and len(path_parts) >= 2:
            return ChannelIdentifier(raw=raw_input, lookup_type="forHandle", value=f"@{path_parts[1]}")

        # Fallback for youtube.com/SomeCustomName
        return ChannelIdentifier(raw=raw_input, lookup_type="forHandle", value=f"@{first.lstrip('@')}")

    # Plain handle without '@'
    if " " not in cleaned and "/" not in cleaned:
        return ChannelIdentifier(raw=raw_input, lookup_type="forHandle", value=f"@{cleaned}")

    raise ValueError(
        f"Không nhận diện được định dạng kênh: '{raw_input}'. "
        "Hãy nhập @handle, URL kênh hoặc Channel ID (UC...)."
    )


def parse_channel_inputs(raw_text: str) -> list[str]:
    """Split multi-channel input by newline or comma, preserving order and deduplicating."""
    if not raw_text:
        return []
    tokens: list[str] = []
    seen: set[str] = set()
    for line in raw_text.replace(",", "\n").splitlines():
        item = line.strip()
        if item and item.lower() not in seen:
            seen.add(item.lower())
            tokens.append(item)
    return tokens


def _request_youtube(
    session: requests.Session,
    endpoint: str,
    params: dict[str, str | int],
    timeout: int = 20,
) -> dict:
    """Execute a GET request to YouTube Data API v3 with structured error handling."""
    url = f"{YOUTUBE_API_BASE}/{endpoint}"
    try:
        resp = session.get(url, params=params, timeout=timeout)
    except requests.RequestException as exc:
        raise YouTubeAPIError(f"Lỗi kết nối tới YouTube API: {exc}") from exc

    try:
        payload = resp.json()
    except ValueError:
        payload = {}

    if resp.status_code != 200:
        error_info = payload.get("error", {})
        errors_list = error_info.get("errors") or [{}]
        reason = errors_list[0].get("reason")
        api_msg = error_info.get("message", resp.text)

        if reason in {"quotaExceeded", "dailyLimitExceeded"}:
            raise YouTubeAPIError(
                "Đã hết hạn mức Quota miễn phí (10,000 units/ngày) của YouTube API Key này. "
                "Vui lòng thử lại sau 24h hoặc đổi API Key khác.",
                reason=reason,
                status_code=resp.status_code,
            )
        if reason in {"keyInvalid", "accessNotConfigured", "ipRefererBlocked"}:
            raise YouTubeAPIError(
                f"API Key không hợp lệ hoặc chưa bật YouTube Data API v3 ({reason}): {api_msg}",
                reason=reason,
                status_code=resp.status_code,
            )
        if resp.status_code == 404 and reason == "playlistNotFound":
            raise YouTubeAPIError(
                "Không tìm thấy danh sách video tải lên (có thể kênh chưa có video nào).",
                reason=reason,
                status_code=resp.status_code,
            )

        raise YouTubeAPIError(
            f"YouTube API lỗi ({resp.status_code} - {reason or 'unknown'}): {api_msg}",
            reason=reason,
            status_code=resp.status_code,
        )

    return payload


def _pick_thumbnail(thumbnails: dict) -> str:
    """Select the highest quality reasonable thumbnail URL."""
    for key in ("medium", "high", "default", "standard", "maxres"):
        thumb = thumbnails.get(key)
        if thumb and thumb.get("url"):
            return thumb["url"]
    return ""


def fetch_channel_metadata(
    session: requests.Session,
    api_key: str,
    identifier: ChannelIdentifier,
) -> tuple[dict, int]:
    """Resolve channel metadata and uploads playlist ID (1 unit, or 2 if fallback to forUsername)."""
    quota_used = 0
    params: dict[str, str | int] = {
        "part": "snippet,contentDetails,statistics",
        "key": api_key,
        identifier.lookup_type: identifier.value,
    }
    data = _request_youtube(session, "channels", params)
    quota_used += 1
    items = data.get("items") or []

    # Fallback: legacy /c/customUrl or plain name might map to forUsername instead of forHandle
    if not items and identifier.lookup_type == "forHandle":
        fallback_params = {
            "part": "snippet,contentDetails,statistics",
            "key": api_key,
            "forUsername": identifier.value.lstrip("@"),
        }
        fallback_data = _request_youtube(session, "channels", fallback_params)
        quota_used += 1
        items = fallback_data.get("items") or []

    if not items:
        raise YouTubeAPIError(
            f"Không tìm thấy kênh YouTube cho '{identifier.raw}'. "
            "Vui lòng kiểm tra lại Handle (@...), URL hoặc Channel ID (UC...).",
            reason="channelNotFound",
            status_code=404,
        )

    channel = items[0]
    snippet = channel.get("snippet", {})
    stats = channel.get("statistics", {})
    uploads_playlist_id = (
        channel.get("contentDetails", {})
        .get("relatedPlaylists", {})
        .get("uploads")
    )
    if not uploads_playlist_id:
        raise YouTubeAPIError(
            f"Kênh '{snippet.get('title', identifier.raw)}' không có uploads playlist.",
            reason="uploadsPlaylistMissing",
        )

    meta = {
        "channel_id": channel.get("id", ""),
        "channel_title": snippet.get("title", identifier.raw),
        "channel_handle": snippet.get("customUrl", identifier.value),
        "channel_thumbnail": _pick_thumbnail(snippet.get("thumbnails", {})),
        "subscriber_count": int(stats.get("subscriberCount", 0) or 0),
        "total_channel_views": int(stats.get("viewCount", 0) or 0),
        "reported_video_count": int(stats.get("videoCount", 0) or 0),
        "uploads_playlist_id": uploads_playlist_id,
    }
    return meta, quota_used


def fetch_uploads_video_ids(
    session: requests.Session,
    api_key: str,
    uploads_playlist_id: str,
    progress_callback: Callable[[int], None] | None = None,
) -> tuple[list[str], int]:
    """Paginate through playlistItems.list (1 unit per 50 videos) to get all video IDs."""
    video_ids: list[str] = []
    quota_used = 0
    page_token: str | None = None

    while True:
        params: dict[str, str | int] = {
            "part": "contentDetails",
            "playlistId": uploads_playlist_id,
            "maxResults": 50,
            "key": api_key,
        }
        if page_token:
            params["pageToken"] = page_token

        try:
            data = _request_youtube(session, "playlistItems", params)
        except YouTubeAPIError as exc:
            if exc.reason == "playlistNotFound" and not video_ids:
                # Channel has 0 public uploads
                return [], quota_used + 1
            raise

        quota_used += 1
        items = data.get("items") or []
        for item in items:
            vid = item.get("contentDetails", {}).get("videoId")
            if vid:
                video_ids.append(vid)

        if progress_callback:
            progress_callback(len(video_ids))

        page_token = data.get("nextPageToken")
        if not page_token:
            break

    # Deduplicate preserving order
    unique_ids = list(dict.fromkeys(video_ids))
    return unique_ids, quota_used


def fetch_videos_details(
    session: requests.Session,
    api_key: str,
    video_ids: list[str],
    channel_meta: dict,
    progress_callback: Callable[[int, int], None] | None = None,
) -> tuple[list[dict], int]:
    """Fetch snippet, statistics, contentDetails in batches of 50 (1 unit per batch)."""
    records: list[dict] = []
    quota_used = 0
    total = len(video_ids)

    for start in range(0, total, 50):
        batch = video_ids[start : start + 50]
        params: dict[str, str | int] = {
            "part": "snippet,statistics,contentDetails",
            "id": ",".join(batch),
            "key": api_key,
        }
        data = _request_youtube(session, "videos", params)
        quota_used += 1

        for item in data.get("items") or []:
            snippet = item.get("snippet", {})
            stats = item.get("statistics", {})
            content = item.get("contentDetails", {})

            duration_sec = parse_iso8601_duration(content.get("duration"))
            video_id = item.get("id", "")
            view_count = int(stats.get("viewCount", 0) or 0)
            like_count = int(stats.get("likeCount", 0) or 0)
            comment_count = int(stats.get("commentCount", 0) or 0)

            records.append(
                {
                    "video_id": video_id,
                    "channel_id": channel_meta["channel_id"],
                    "channel_title": channel_meta["channel_title"],
                    "channel_handle": channel_meta["channel_handle"],
                    "title": snippet.get("title", ""),
                    "published_at": snippet.get("publishedAt", ""),
                    "duration_seconds": duration_sec,
                    "is_short": duration_sec <= 180,
                    "view_count": view_count,
                    "like_count": like_count,
                    "comment_count": comment_count,
                    "thumbnail_url": _pick_thumbnail(snippet.get("thumbnails", {})),
                    "video_url": (
                        f"https://www.youtube.com/shorts/{video_id}"
                        if duration_sec <= 180
                        else f"https://www.youtube.com/watch?v={video_id}"
                    ),
                }
            )

        if progress_callback:
            progress_callback(min(start + len(batch), total), total)

    return records, quota_used


def scan_channel_all_time(
    api_key: str,
    channel_input: str,
    filter_type: str = "Tất cả video",
    status_callback: Callable[[str], None] | None = None,
) -> dict:
    """Scan all-time uploaded videos for a single channel with minimal quota usage.

    Returns a dictionary containing:
        - channel_meta: dict
        - videos: list[dict] (filtered by filter_type)
        - total_scanned: int (before filter)
        - quota_used: int (actual YouTube API units consumed)
    """
    if not api_key or not api_key.strip():
        raise YouTubeAPIError("Chưa cấu hình YOUTUBE_API_KEY.")

    identifier = normalize_channel_input(channel_input)
    with requests.Session() as session:
        if status_callback:
            status_callback(f"Đang tra cứu thông tin kênh '{channel_input}'...")
        channel_meta, q_meta = fetch_channel_metadata(session, api_key.strip(), identifier)

        if status_callback:
            status_callback(
                f"Đang quét danh sách video của {channel_meta['channel_title']}..."
            )
        video_ids, q_playlist = fetch_uploads_video_ids(
            session,
            api_key.strip(),
            channel_meta["uploads_playlist_id"],
            progress_callback=(
                (lambda count: status_callback(f"{channel_meta['channel_title']}: đã tìm thấy {count:,} video IDs..."))
                if status_callback
                else None
            ),
        )

        if status_callback:
            status_callback(
                f"{channel_meta['channel_title']}: đang tải chi tiết {len(video_ids):,} video (batch 50)..."
            )
        all_videos, q_videos = fetch_videos_details(
            session,
            api_key.strip(),
            video_ids,
            channel_meta,
            progress_callback=(
                (lambda done, total: status_callback(f"{channel_meta['channel_title']}: đã tải {done:,}/{total:,} video..."))
                if status_callback
                else None
            ),
        )

    if filter_type == "Chỉ YouTube Shorts (<= 180s)":
        filtered_videos = [v for v in all_videos if v["duration_seconds"] <= 180]
    elif filter_type == "Chỉ Video Dài (> 180s)":
        filtered_videos = [v for v in all_videos if v["duration_seconds"] > 180]
    else:
        filtered_videos = all_videos

    return {
        "channel_meta": channel_meta,
        "videos": filtered_videos,
        "total_scanned": len(all_videos),
        "quota_used": q_meta + q_playlist + q_videos,
    }
