import sqlite3
from datetime import datetime, timedelta, timezone

class Database:
    def __init__(self, path):
        self.conn = sqlite3.connect(path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.init_tables()

    def init_tables(self):
        cur = self.conn.cursor()

        cur.execute("""
        CREATE TABLE IF NOT EXISTS channel_subscriptions (
            telegram_id INTEGER,
            channel_id  TEXT,
            channel_name TEXT,
            PRIMARY KEY (telegram_id, channel_id)
        )
        """)

        cur.execute("""
        CREATE TABLE IF NOT EXISTS user_videos (
            telegram_id INTEGER,
            video_id    TEXT,
            channel_id  TEXT,
            title       TEXT,
            description TEXT,
            published_at TEXT,
            thumbnail_url TEXT,
            discovered_at TEXT,
            PRIMARY KEY (telegram_id, video_id)
        )
        """)

        cur.execute("""
        CREATE TABLE IF NOT EXISTS live_state (
            telegram_id      INTEGER,
            channel_id       TEXT,
            is_live          INTEGER DEFAULT 0,
            video_id         TEXT,
            last_notified_at TEXT,
            PRIMARY KEY (telegram_id, channel_id)
        )
        """)

        cur.execute("""
        CREATE TABLE IF NOT EXISTS subscriptions (
            telegram_id INTEGER PRIMARY KEY,
            plan        TEXT    DEFAULT 'free',
            expires_at  TEXT,
            created_at  TEXT,
            updated_at  TEXT
        )
        """)

        cur.execute("""
        CREATE TABLE IF NOT EXISTS bot_config (
            key   TEXT PRIMARY KEY,
            value TEXT
        )
        """)

        # Migrations for existing DBs
        for stmt in (
            "ALTER TABLE user_videos ADD COLUMN view_count INTEGER DEFAULT 0",
            "ALTER TABLE subscriptions ADD COLUMN is_blocked INTEGER DEFAULT 0",
        ):
            try:
                cur.execute(stmt)
                self.conn.commit()
            except Exception:
                pass  # column already exists

        self.conn.commit()

    def add_channel(self, telegram_id, channel_id, channel_name):
        self.conn.execute(
            "INSERT OR IGNORE INTO channel_subscriptions VALUES (?, ?, ?)",
            (telegram_id, channel_id, channel_name)
        )
        self.conn.commit()

    def list_channels(self, telegram_id):
        cur = self.conn.execute(
            "SELECT channel_id, channel_name FROM channel_subscriptions WHERE telegram_id = ?",
            (telegram_id,)
        )
        return cur.fetchall()

    def count_channels(self, telegram_id: int) -> int:
        cur = self.conn.execute(
            "SELECT COUNT(*) FROM channel_subscriptions WHERE telegram_id = ?",
            (telegram_id,)
        )
        return cur.fetchone()[0]

    def is_video_new(self, video_id, telegram_id):
        cur = self.conn.execute(
            "SELECT 1 FROM user_videos WHERE telegram_id = ? AND video_id = ?",
            (telegram_id, video_id)
        )
        return cur.fetchone() is None

    def store_video(self, telegram_id, video):
        self.conn.execute(
            """
            INSERT OR IGNORE INTO user_videos
            (telegram_id, video_id, channel_id, title, description, published_at, thumbnail_url, discovered_at, view_count)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                telegram_id,
                video["video_id"],
                video["channel_id"],
                video["title"],
                video["description"],
                video["published_at"].isoformat(),
                video["thumbnail_url"],
                datetime.now().isoformat(),
                video.get("view_count", 0)
            )
        )
        self.conn.commit()

    def get_video_ids_in_window(self, telegram_id: int, days: int) -> list:
        cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
        cur = self.conn.execute(
            "SELECT video_id FROM user_videos WHERE telegram_id = ? AND published_at >= ?",
            (telegram_id, cutoff)
        )
        return [row["video_id"] for row in cur.fetchall()]

    def update_view_counts(self, telegram_id: int, updates: list):
        """updates: list of (view_count, video_id)"""
        self.conn.executemany(
            "UPDATE user_videos SET view_count = ? WHERE telegram_id = ? AND video_id = ?",
            [(vc, telegram_id, vid) for vc, vid in updates]
        )
        self.conn.commit()

    def get_top_videos(self, telegram_id, days: int, limit: int = 5):
        cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
        cur = self.conn.execute(
            """
            SELECT uv.video_id, uv.title, cs.channel_name, uv.view_count, uv.published_at
            FROM user_videos uv
            JOIN channel_subscriptions cs
                ON cs.telegram_id = uv.telegram_id AND cs.channel_id = uv.channel_id
            WHERE uv.telegram_id = ?
              AND uv.published_at >= ?
            ORDER BY uv.view_count DESC
            LIMIT ?
            """,
            (telegram_id, cutoff, limit)
        )
        return cur.fetchall()

    def get_top_videos_for_channel(self, telegram_id: int, channel_id: str, days: int, limit: int = 3) -> list:
        cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
        cur = self.conn.execute(
            """
            SELECT video_id, title, view_count
            FROM user_videos
            WHERE telegram_id = ? AND channel_id = ? AND published_at >= ?
            ORDER BY view_count DESC
            LIMIT ?
            """,
            (telegram_id, channel_id, cutoff, limit)
        )
        return cur.fetchall()

    def get_all_telegram_ids(self) -> list:
        """Return all unique telegram_ids that have at least one subscribed channel."""
        cur = self.conn.execute(
            "SELECT DISTINCT telegram_id FROM channel_subscriptions"
        )
        return [row[0] for row in cur.fetchall()]

    def get_all_known_telegram_ids(self) -> list:
        """Return all unique telegram_ids known to the bot (subscriptions OR channel_subscriptions)."""
        cur = self.conn.execute(
            """
            SELECT telegram_id FROM subscriptions
            UNION
            SELECT telegram_id FROM channel_subscriptions
            """
        )
        return [row[0] for row in cur.fetchall()]

    def get_admin_user_summary(self) -> list:
        """Return one row per known user: telegram_id, plan, expires_at, channel_count, is_blocked."""
        cur = self.conn.execute(
            """
            SELECT
                u.telegram_id,
                COALESCE(s.plan, 'free')           AS plan,
                s.expires_at,
                COUNT(u.channel_id)                AS channel_count,
                COALESCE(s.is_blocked, 0)          AS is_blocked
            FROM channel_subscriptions u
            LEFT JOIN subscriptions s ON s.telegram_id = u.telegram_id
            GROUP BY u.telegram_id

            UNION

            SELECT
                s.telegram_id,
                s.plan,
                s.expires_at,
                0                                  AS channel_count,
                s.is_blocked
            FROM subscriptions s
            WHERE s.telegram_id NOT IN (SELECT DISTINCT telegram_id FROM channel_subscriptions)

            ORDER BY channel_count DESC
            """
        )
        return cur.fetchall()

    def get_admin_user_detail(self, telegram_id: int) -> dict | None:
        """Return plan info + channel list + block status for a single user."""
        cur = self.conn.execute(
            "SELECT plan, expires_at, is_blocked FROM subscriptions WHERE telegram_id = ?",
            (telegram_id,),
        )
        row = cur.fetchone()
        plan_row = dict(row) if row else {"plan": "free", "expires_at": None, "is_blocked": 0}

        cur2 = self.conn.execute(
            "SELECT channel_id, channel_name FROM channel_subscriptions WHERE telegram_id = ?",
            (telegram_id,),
        )
        channels = [dict(r) for r in cur2.fetchall()]
        return {**plan_row, "channels": channels}

    def get_live_state(self, telegram_id: int, channel_id: str) -> dict | None:
        cur = self.conn.execute(
            "SELECT is_live, video_id, last_notified_at FROM live_state WHERE telegram_id = ? AND channel_id = ?",
            (telegram_id, channel_id)
        )
        row = cur.fetchone()
        return dict(row) if row else None

    def upsert_live_state(self, telegram_id: int, channel_id: str, is_live: bool,
                          video_id: str | None, last_notified_at: str | None):
        self.conn.execute(
            """
            INSERT INTO live_state (telegram_id, channel_id, is_live, video_id, last_notified_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(telegram_id, channel_id) DO UPDATE SET
                is_live          = excluded.is_live,
                video_id         = excluded.video_id,
                last_notified_at = excluded.last_notified_at
            """,
            (telegram_id, channel_id, int(is_live), video_id, last_notified_at)
        )
        self.conn.commit()

    def get_recent_videos(self, telegram_id, limit=10):
        cur = self.conn.execute(
            """
            SELECT video_id, channel_id, title, description, published_at, thumbnail_url, discovered_at
            FROM user_videos
            WHERE telegram_id = ?
            ORDER BY discovered_at DESC
            LIMIT ?
            """,
            (telegram_id, limit)
        )
        return cur.fetchall()

    # ------------------------------------------------------------------
    # bot_config helpers (key-value store for runtime settings)
    # ------------------------------------------------------------------

    def get_config(self, key: str, default: str | None = None) -> str | None:
        cur = self.conn.execute("SELECT value FROM bot_config WHERE key = ?", (key,))
        row = cur.fetchone()
        return row[0] if row else default

    def set_config(self, key: str, value: str):
        self.conn.execute(
            """
            INSERT INTO bot_config (key, value) VALUES (?, ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value
            """,
            (key, value),
        )
        self.conn.commit()

    # ------------------------------------------------------------------
    # Subscription helpers
    # ------------------------------------------------------------------

    def ensure_subscription(self, telegram_id: int) -> bool:
        """Create a free-plan row for the user if one does not yet exist.
        Returns True if a new row was created (first-time user)."""
        now = datetime.now(timezone.utc).isoformat()
        cur = self.conn.execute(
            """
            INSERT OR IGNORE INTO subscriptions
                (telegram_id, plan, expires_at, created_at, updated_at)
            VALUES (?, 'free', NULL, ?, ?)
            """,
            (telegram_id, now, now),
        )
        self.conn.commit()
        return cur.rowcount > 0

    def get_user_plan(self, telegram_id: int) -> dict:
        """
        Returns {"plan": "free"|"pro", "is_active": bool, "expires_at": datetime|None}.
        Expired PRO is reported as plan="free"; the DB row is NOT modified.
        """
        self.ensure_subscription(telegram_id)
        cur = self.conn.execute(
            "SELECT plan, expires_at FROM subscriptions WHERE telegram_id = ?",
            (telegram_id,),
        )
        row = cur.fetchone()
        plan = row["plan"]
        expires_at_str = row["expires_at"]

        if plan == "pro" and expires_at_str:
            expires_at = datetime.fromisoformat(expires_at_str)
            is_active = expires_at > datetime.now(timezone.utc)
            if not is_active:
                plan = "free"   # expired — treat as free in-memory, row unchanged
            return {"plan": plan, "is_active": is_active, "expires_at": expires_at}

        return {"plan": "free", "is_active": True, "expires_at": None}

    def grant_pro(self, telegram_id: int, days: int = 30):
        """Upgrade a user to PRO for the given number of days from now."""
        self.ensure_subscription(telegram_id)
        now = datetime.now(timezone.utc)
        expires_at = (now + timedelta(days=days)).isoformat()
        self.conn.execute(
            """
            UPDATE subscriptions
               SET plan='pro', expires_at=?, updated_at=?
             WHERE telegram_id=?
            """,
            (expires_at, now.isoformat(), telegram_id),
        )
        self.conn.commit()

    def disable_pro(self, telegram_id: int):
        """Downgrade user to free plan immediately."""
        self.ensure_subscription(telegram_id)
        now = datetime.now(timezone.utc).isoformat()
        self.conn.execute(
            "UPDATE subscriptions SET plan='free', expires_at=NULL, updated_at=? WHERE telegram_id=?",
            (now, telegram_id),
        )
        self.conn.commit()

    def block_user(self, telegram_id: int):
        """Set is_blocked = 1 for the user (creates row if missing)."""
        self.ensure_subscription(telegram_id)
        self.conn.execute(
            "UPDATE subscriptions SET is_blocked=1 WHERE telegram_id=?",
            (telegram_id,),
        )
        self.conn.commit()

    def unblock_user(self, telegram_id: int):
        """Set is_blocked = 0 for the user."""
        self.ensure_subscription(telegram_id)
        self.conn.execute(
            "UPDATE subscriptions SET is_blocked=0 WHERE telegram_id=?",
            (telegram_id,),
        )
        self.conn.commit()

    def is_user_blocked(self, telegram_id: int) -> bool:
        cur = self.conn.execute(
            "SELECT is_blocked FROM subscriptions WHERE telegram_id=?",
            (telegram_id,),
        )
        row = cur.fetchone()
        return bool(row["is_blocked"]) if row else False