from datetime import datetime, timedelta, timezone
from typing import List, Dict, Any

class ContentMonitor:
    def __init__(self, db, yt_client):
        self.db = db
        self.yt = yt_client

    def check_for_new_videos(self, telegram_id: int) -> List[Dict[str, Any]]:
        """
        Check all channels subscribed by a user for new videos.
        Returns list of new videos found.
        """
        channels = self.db.list_channels(telegram_id)
        new_videos = []

        for channel in channels:
            channel_videos = self._get_channel_recent_videos(channel['channel_id'])
            for video in channel_videos:
                if self._is_video_new(video['video_id'], telegram_id):
                    video['channel_name'] = channel['channel_name']
                    new_videos.append(video)
                    self._store_video(video, telegram_id)

        return new_videos

    def _get_channel_recent_videos(self, channel_id: str, days_back: int = 7) -> List[Dict[str, Any]]:
        """Get recent videos from a channel (last N days)."""
        try:
            uploads_playlist = self.yt.get_uploads_playlist(channel_id)
            if not uploads_playlist:
                return []

            items = self.yt.get_playlist_items(uploads_playlist, max_results=10)
            new_videos = []
            cutoff = datetime.now(timezone.utc) - timedelta(days=days_back)

            for item in items:
                snippet = item.get("snippet", {})
                resource = snippet.get("resourceId", {})
                video_id = resource.get("videoId")
                if not video_id:
                    continue

                published_at = datetime.fromisoformat(snippet.get("publishedAt", "").replace("Z", "+00:00"))
                if published_at < cutoff:
                    continue

                new_videos.append({
                    "video_id": video_id,
                    "title": snippet.get("title", "(no title)"),
                    "description": snippet.get("description", ""),
                    "published_at": published_at,
                    "channel_id": channel_id,
                    "thumbnail_url": snippet.get("thumbnails", {}).get("default", {}).get("url", "")
                })

            return new_videos

        except Exception as e:
            print(f"Error fetching videos for channel {channel_id}: {e}")
            return []

    def _is_video_new(self, video_id: str, telegram_id: int) -> bool:
        """
        Check if a video has been seen by this user before.
        """
        return self.db.is_video_new(video_id, telegram_id)

    def _store_video(self, video: Dict[str, Any], telegram_id: int):
        """
        Store video information for a user.
        """
        self.db.store_video(telegram_id, video)

    def refresh_view_counts(self, telegram_id: int, days: int):
        """
        Fetch the latest view counts from YouTube for all videos in the given
        time window and persist them. Batches requests in groups of 50 to stay
        within YouTube API quota limits.
        """
        video_ids = self.db.get_video_ids_in_window(telegram_id, days)
        if not video_ids:
            return

        updates = []
        for i in range(0, len(video_ids), 50):
            batch = video_ids[i:i + 50]
            try:
                resp = self.yt._get("videos", {
                    "part": "statistics",
                    "id": ",".join(batch)
                })
                for item in resp.get("items", []):
                    view_count = int(item.get("statistics", {}).get("viewCount", 0))
                    updates.append((view_count, item["id"]))
            except Exception as e:
                print(f"Error refreshing view counts (batch {i}): {e}")

        if updates:
            self.db.update_view_counts(telegram_id, updates)

    def check_live_for_channel(self, channel_id: str) -> Dict[str, Any] | None:
        """
        Returns {video_id, title} if the channel is currently live, otherwise None.
        Uses search.list with eventType=live — official YouTube Data API only.
        """
        try:
            resp = self.yt._get("search", {
                "part": "snippet",
                "channelId": channel_id,
                "eventType": "live",
                "type": "video",
                "maxResults": 1,
            })
            items = resp.get("items", [])
            if not items:
                return None
            item = items[0]
            video_id = item.get("id", {}).get("videoId")
            if not video_id:
                return None
            title = item.get("snippet", {}).get("title", "(Live Stream)")
            return {"video_id": video_id, "title": title}
        except Exception as e:
            print(f"Error checking live status for channel {channel_id}: {e}")
            return None

    def get_recent_videos(self, telegram_id: int, limit: int = 10) -> List[Dict[str, Any]]:
        """
        Get recent videos for a user.
        """
        rows = self.db.get_recent_videos(telegram_id, limit)
        return [dict(row) for row in rows]