import requests
from urllib.parse import urlparse


def parse_channel_url(url: str) -> dict | None:
    """
    Parse a YouTube channel URL and return a classification dict, or None
    if the URL is not a recognized YouTube URL at all.

    Returned dict shapes:
      {"type": "handle",       "value": "@handle"}
      {"type": "channel_id",   "value": "UCxxxx"}
      {"type": "username",     "value": "name"}   # /c/ or /user/ paths
      {"type": "video_link"}                       # watch?v= or youtu.be
      {"type": "playlist_link"}
    """
    try:
        parsed = urlparse(url)
    except Exception:
        return None

    host = parsed.netloc.lower()
    if host.startswith("www."):
        host = host[4:]
    if host.startswith("m."):
        host = host[2:]

    # youtu.be — always a video/short link
    if host == "youtu.be":
        return {"type": "video_link"}

    if host not in ("youtube.com",):
        return None

    path = parsed.path.rstrip("/")

    # Video watch page
    if path == "/watch" or path.startswith("/watch?") or parsed.query.startswith("v="):
        return {"type": "video_link"}

    # Shorts
    if path.startswith("/shorts/"):
        return {"type": "video_link"}

    # Playlist
    if path.startswith("/playlist"):
        return {"type": "playlist_link"}

    # /@handle  (may have trailing /videos, /about, etc.)
    if path.startswith("/@"):
        handle = path[2:].split("/")[0]
        if handle:
            return {"type": "handle", "value": f"@{handle}"}

    # /channel/UCxxxx
    if path.startswith("/channel/"):
        channel_id = path[len("/channel/"):].split("/")[0]
        if channel_id:
            return {"type": "channel_id", "value": channel_id}

    # /c/CustomName  (legacy custom URL)
    if path.startswith("/c/"):
        name = path[3:].split("/")[0]
        if name:
            return {"type": "username", "value": name}

    # /user/Username  (legacy user URL)
    if path.startswith("/user/"):
        name = path[6:].split("/")[0]
        if name:
            return {"type": "username", "value": name}

    return None

class YouTubeClient:
    BASE_URL = "https://www.googleapis.com/youtube/v3"

    def __init__(self, api_key):
        if not api_key:
            raise ValueError("YOUTUBE_API_KEY is required")
        self.api_key = api_key

    def _get(self, endpoint, params):
        params = dict(params)
        params["key"] = self.api_key
        url = f"{self.BASE_URL}/{endpoint}"
        resp = requests.get(url, params=params, timeout=12)
        resp.raise_for_status()
        return resp.json()

    def resolve_channel(self, input_value):
        """Accepts UCxxxx channel ID or @handle."""
        if input_value.startswith("UC"):
            resp = self._get("channels", {"part": "snippet", "id": input_value})
        elif input_value.startswith("@"):
            handle = input_value.lstrip("@")
            resp = self._get("channels", {"part": "snippet", "forUsername": handle})
            if not resp.get("items"):
                resp = self._get("channels", {"part": "snippet", "forHandle": handle})
        else:
            return None

        items = resp.get("items", [])
        if not items:
            return None

        ch = items[0]
        return {
            "id": ch["id"],
            "name": ch["snippet"]["title"]
        }

    def search_channels_by_name(self, query):
        """Search for channels by name (up to top 3 results)."""
        if not query:
            return []

        resp = self._get("search", {
            "part": "snippet",
            "q": query,
            "type": "channel",
            "maxResults": 3
        })

        results = []
        for item in resp.get("items", []):
            snippet = item.get("snippet", {})
            channel_id = item.get("id", {}).get("channelId")
            if not channel_id:
                continue

            results.append({
                "channel_id": channel_id,
                "title": snippet.get("title", "(no title)"),
                "description": snippet.get("description", ""),
                "thumbnail": snippet.get("thumbnails", {}).get("default", {}).get("url", "")
            })

        return results

    def get_uploads_playlist(self, channel_id):
        resp = self._get("channels", {"part": "contentDetails", "id": channel_id})
        items = resp.get("items", [])
        if not items:
            return None
        return items[0]["contentDetails"]["relatedPlaylists"].get("uploads")

    def get_playlist_items(self, playlist_id, max_results=10):
        resp = self._get("playlistItems", {"part": "snippet", "playlistId": playlist_id, "maxResults": max_results})
        return resp.get("items", [])