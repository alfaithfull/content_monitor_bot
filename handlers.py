import asyncio
import logging
from datetime import datetime, timezone
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup

_log = logging.getLogger(__name__)
from telegram.ext import ContextTypes
from config import Config
from content_monitor import ContentMonitor
from clip_analyzer import get_recommended_clips, get_comment_timestamps
from youtube_client import parse_channel_url


class Handlers:
    def __init__(self, db, yt):
        self.db = db
        self.yt = yt
        self.monitor = ContentMonitor(db, yt)
        self.awaiting_channel_input = {}      # {telegram_id: True}
        self.pending_search_results = {}      # {telegram_id: [channels]}
        self.awaiting_pro_desc = {}           # {telegram_id: True} — admin only

    _HELP_TEXT = (
        "🤖 *Content Monitor Bot — Help*\n\n"
        "🔍 *Monitoring*\n"
        "• /add\\_channel — Add a YouTube channel \\(name, @handle, or channel ID\\)\n"
        "• /list\\_channels — View channels you monitor\n"
        "• /check\\_videos — Check for new uploads\n\n"
        "🔥 *Insights*\n"
        "• /top\\_videos 7d — Top\\-performing videos from last 7 days\n"
        "• /top\\_videos 14d — Top\\-performing videos from last 14 days\n"
        "• /top\\_videos 30d — Top\\-performing videos from last 30 days\n\n"
        "✂️ *Clipper Assist*\n"
        "• AI\\-suggested clip timestamps \\(minutes & seconds\\)\n"
        "• Shown for the \\#1 video in /top\\_videos results\n"
        "• Based on transcript content analysis only\n\n"
        "ℹ️ *Notes*\n"
        "• This bot uses public YouTube data only\n"
        "• Recommendations are AI\\-assisted; users handle content rights"
    )

    @staticmethod
    def _main_keyboard() -> InlineKeyboardMarkup:
        """Reusable navigation keyboard — attached to key messages."""
        return InlineKeyboardMarkup([
            [
                InlineKeyboardButton("ℹ️ Help",             callback_data="cb_help"),
                InlineKeyboardButton("➕ Add Channel",      callback_data="cb_add_channel"),
            ],
            [
                InlineKeyboardButton("🔥 Top Videos",       callback_data="cb_top_videos"),
                InlineKeyboardButton("🗑️ Delete Channel",  callback_data="cb_delete_channel"),
            ],
        ])

    @staticmethod
    def _main_keyboard_with_upgrade() -> InlineKeyboardMarkup:
        """Navigation keyboard with a prominent PRO upgrade button — for free-plan responses."""
        return InlineKeyboardMarkup([
            [
                InlineKeyboardButton("ℹ️ Help",             callback_data="cb_help"),
                InlineKeyboardButton("➕ Add Channel",      callback_data="cb_add_channel"),
            ],
            [
                InlineKeyboardButton("🔥 Top Videos",       callback_data="cb_top_videos"),
                InlineKeyboardButton("🗑️ Delete Channel",  callback_data="cb_delete_channel"),
            ],
            [
                InlineKeyboardButton("💎 Upgrade to PRO",  callback_data="cb_upgrade"),
            ],
        ])

    _DEFAULT_PRO_DESC = (
        "PRO includes:\n"
        "• Up to 3 AI clip suggestions per video\n"
        "• Full transcript analysis\n"
        "• Community timestamp insights\n\n"
        "Price: Rp 49.000 / 30 days\n\n"
        "How to upgrade:\n"
        "1. Transfer to:\n"
        "   Bank BCA\n"
        "   No. Rek: 1234567890\n"
        "   a/n: Content Monitor Bot\n\n"
        "2. Send proof of payment to admin\n\n"
        "3. Your account will be activated within 24 hours\n\n"
        "Note: Activation is manual. No automatic confirmation."
    )

    def _get_pro_description(self) -> str:
        return self.db.get_config("pro_description") or self._DEFAULT_PRO_DESC

    def _is_admin_on(self) -> bool:
        return self.db.get_config("admin_mode", "on") == "on"

    async def _notify_admin_new_user(self, bot, telegram_id: int):
        if Config.ADMIN_ID == 0:
            return
        try:
            await bot.send_message(
                chat_id=Config.ADMIN_ID,
                text=(
                    f"👤 New User Joined\n"
                    f"Telegram ID: {telegram_id}\n"
                    f"Plan: FREE"
                ),
            )
        except Exception as e:
            _log.warning("Failed to notify admin of new user %s: %s", telegram_id, e)

    async def _broadcast_admin_notice(self, bot, text: str):
        telegram_ids = await asyncio.to_thread(self.db.get_all_known_telegram_ids)
        sent = 0
        for tid in telegram_ids:
            try:
                await bot.send_message(chat_id=tid, text=text)
                sent += 1
            except Exception as e:
                _log.warning("Broadcast to %s failed: %s", tid, e)
        _log.info("Admin broadcast sent to %d/%d users.", sent, len(telegram_ids))

    _FREE_CHANNEL_LIMIT = 3
    _PRO_CHANNEL_LIMIT  = 10

    def _get_channel_limit(self, telegram_id: int) -> int | None:
        """Returns the channel cap for this user, or None (unlimited) for admin."""
        if Config.ADMIN_ID != 0 and telegram_id == Config.ADMIN_ID:
            return None
        plan_info = self.db.get_user_plan(telegram_id)
        if plan_info["plan"] == "pro":
            return self._PRO_CHANNEL_LIMIT
        return self._FREE_CHANNEL_LIMIT

    async def _guard_blocked(self, update: Update) -> bool:
        """Returns True (and notifies the user) if the caller is blocked.
        Admin is never considered blocked regardless of DB state."""
        telegram_id = update.effective_user.id
        if Config.ADMIN_ID != 0 and telegram_id == Config.ADMIN_ID:
            return False
        blocked = await asyncio.to_thread(self.db.is_user_blocked, telegram_id)
        if not blocked:
            return False
        msg = "🚫 Your access to this bot has been disabled."
        if update.message:
            await update.message.reply_text(msg)
        elif update.callback_query:
            await update.callback_query.answer(msg, show_alert=True)
        return True

    async def start(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        if await self._guard_blocked(update):
            return
        telegram_id = update.effective_user.id
        is_new = await asyncio.to_thread(self.db.ensure_subscription, telegram_id)
        if is_new:
            await self._notify_admin_new_user(context.bot, telegram_id)

        await update.message.reply_text(
            "👋 *Welcome to Content Monitor Bot\\!*\n\n"
            "Track YouTube channels and surface top\\-performing videos\\.\n\n"
            "Type /help to see all available commands\\.",
            parse_mode="MarkdownV2",
            reply_markup=self._main_keyboard(),
        )

    async def cmd_help(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        if await self._guard_blocked(update):
            return
        await update.message.reply_text(
            self._HELP_TEXT,
            parse_mode="MarkdownV2",
            reply_markup=self._main_keyboard(),
        )

    async def add_channel(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        if await self._guard_blocked(update):
            return
        telegram_id = update.effective_user.id

        is_new = await asyncio.to_thread(self.db.ensure_subscription, telegram_id)
        if is_new:
            await self._notify_admin_new_user(context.bot, telegram_id)

        if not context.args:
            self.awaiting_channel_input[telegram_id] = True
            await update.message.reply_text(
                "Please type the YouTube channel name you want to monitor."
            )
            return

        await self._process_channel_input(update, context.args[0])

    async def handle_text(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        if await self._guard_blocked(update):
            return
        telegram_id = update.effective_user.id

        # Admin: capture new PRO description text
        if self.awaiting_pro_desc.get(telegram_id):
            del self.awaiting_pro_desc[telegram_id]
            new_desc = update.message.text
            await asyncio.to_thread(self.db.set_config, "pro_description", new_desc)
            await update.message.reply_text("✅ PRO description updated.")
            return

        if not self.awaiting_channel_input.get(telegram_id):
            return

        del self.awaiting_channel_input[telegram_id]
        await self._process_channel_input(update, update.message.text)

    async def _process_channel_input(self, update: Update, input_value: str):
        telegram_id = update.effective_user.id
        input_value = input_value.strip()

        # Case 0: YouTube URL
        if input_value.startswith(("http://", "https://")):
            await self._handle_youtube_url(update, telegram_id, input_value)
            return

        # Case 1: UC... channel ID or @handle
        if input_value.startswith("UC") or input_value.startswith("@"):
            channel = await asyncio.to_thread(self.yt.resolve_channel, input_value)
            if not channel:
                await update.message.reply_text("❌ Channel not found.")
                return
            await self._save_channel(update, telegram_id, channel)
            return

        # Case 2: channel name → search
        results = await asyncio.to_thread(self.yt.search_channels_by_name, input_value)
        if not results:
            await update.message.reply_text("❌ No channels found.")
            return

        self.pending_search_results[telegram_id] = results

        buttons = [
            [InlineKeyboardButton(ch["title"], callback_data=f"pick_channel:{idx}")]
            for idx, ch in enumerate(results)
        ]
        await update.message.reply_text(
            "🔍 I found these channels. Please choose one:",
            reply_markup=InlineKeyboardMarkup(buttons)
        )

    async def _handle_youtube_url(self, update: Update, telegram_id: int, url: str):
        parsed = parse_channel_url(url)

        if parsed is None:
            await update.message.reply_text(
                "❌ Unrecognized URL.\n"
                "Please paste a YouTube channel link or type the channel name."
            )
            return

        if parsed["type"] == "video_link":
            await update.message.reply_text(
                "❌ Please paste the channel link, not a video link.\n"
                "Example: https://youtube.com/@ChannelName"
            )
            return

        if parsed["type"] == "playlist_link":
            await update.message.reply_text(
                "❌ That's a playlist link.\n"
                "Please paste the channel link instead.\n"
                "Example: https://youtube.com/@ChannelName"
            )
            return

        await update.message.reply_text("🔍 Detected YouTube channel link…")

        if parsed["type"] in ("handle", "channel_id"):
            # Direct API resolution — unambiguous
            channel = await asyncio.to_thread(self.yt.resolve_channel, parsed["value"])
            if channel:
                await self._save_channel(update, telegram_id, channel)
            else:
                await update.message.reply_text(
                    "❌ Channel not found via this link.\n"
                    "Try typing the channel name instead."
                )

        elif parsed["type"] == "username":
            # /c/ and /user/ paths: try forUsername/forHandle first, fall back to search
            name = parsed["value"]
            channel = await asyncio.to_thread(self.yt.resolve_channel, f"@{name}")
            if channel:
                await self._save_channel(update, telegram_id, channel)
                return
            # Fall back: show search results so user can confirm the right channel
            results = await asyncio.to_thread(self.yt.search_channels_by_name, name)
            if not results:
                await update.message.reply_text(
                    "❌ Channel not found.\n"
                    "Try typing the channel name manually."
                )
                return
            self.pending_search_results[telegram_id] = results
            buttons = [
                [InlineKeyboardButton(ch["title"], callback_data=f"pick_channel:{idx}")]
                for idx, ch in enumerate(results)
            ]
            await update.message.reply_text(
                "🔍 Please confirm the channel:",
                reply_markup=InlineKeyboardMarkup(buttons)
            )

    async def handle_callback(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        if await self._guard_blocked(update):
            return
        query = update.callback_query
        telegram_id = query.from_user.id
        data = query.data

        # ── Navigation button: Help ──────────────────────────────────────
        if data == "cb_help":
            await query.answer()
            await query.message.reply_text(
                self._HELP_TEXT,
                parse_mode="MarkdownV2",
                reply_markup=self._main_keyboard(),
            )
            return

        # ── Navigation button: Add Channel ──────────────────────────────
        if data == "cb_add_channel":
            await query.answer()
            self.awaiting_channel_input[telegram_id] = True
            await query.message.reply_text(
                "Please type the YouTube channel name you want to monitor."
            )
            return

        # ── Navigation button: Top Videos → period picker ───────────────
        if data == "cb_top_videos":
            await query.answer()
            await query.message.reply_text(
                "Choose a time period:",
                reply_markup=InlineKeyboardMarkup([[
                    InlineKeyboardButton("7 days",  callback_data="cb_top_7d"),
                    InlineKeyboardButton("14 days", callback_data="cb_top_14d"),
                    InlineKeyboardButton("30 days", callback_data="cb_top_30d"),
                ]]),
            )
            return

        # ── Period selected → run top videos ────────────────────────────
        if data in ("cb_top_7d", "cb_top_14d", "cb_top_30d"):
            await query.answer()
            days_map = {"cb_top_7d": 7, "cb_top_14d": 14, "cb_top_30d": 30}
            await self._run_top_videos(telegram_id, days_map[data], query.message.reply_text)
            return

        # ── Upgrade to PRO ───────────────────────────────────────────────
        if data == "cb_upgrade":
            await query.answer()
            plan_info = self.db.get_user_plan(telegram_id)
            if plan_info["plan"] == "pro" and plan_info["is_active"]:
                expiry = plan_info["expires_at"].strftime("%Y-%m-%d")
                await query.message.reply_text(
                    f"✅ You are on the PRO plan.\n"
                    f"Expires: {expiry}\n\n"
                    "All PRO features are active.",
                    reply_markup=self._main_keyboard(),
                )
            elif not self._is_admin_on():
                await query.message.reply_text(
                    "⚠️ Upgrade is temporarily unavailable.\n"
                    "Admin is currently offline.\n"
                    "Please try again later.",
                    reply_markup=self._main_keyboard(),
                )
            else:
                await query.message.reply_text(
                    f"💎 Upgrade to PRO\n\n{self._get_pro_description()}",
                    reply_markup=self._main_keyboard_with_upgrade(),
                )
            return

        # ── Delete Channel → list channels ──────────────────────────────
        if data == "cb_delete_channel":
            await query.answer()
            channels = self.db.list_channels(telegram_id)
            if not channels:
                await query.message.reply_text(
                    "You are not monitoring any channels yet.",
                    reply_markup=self._main_keyboard(),
                )
                return
            buttons = [
                [InlineKeyboardButton(
                    f"🗑️ {ch['channel_name']}",
                    callback_data=f"cb_del_pick:{ch['channel_id']}",
                )]
                for ch in channels
            ]
            buttons.append([InlineKeyboardButton("❌ Cancel", callback_data="cb_del_cancel")])
            await query.message.reply_text(
                "Which channel do you want to stop monitoring?",
                reply_markup=InlineKeyboardMarkup(buttons),
            )
            return

        # ── Delete Channel → confirm ─────────────────────────────────────
        if data.startswith("cb_del_pick:"):
            await query.answer()
            channel_id = data[len("cb_del_pick:"):]
            channels = self.db.list_channels(telegram_id)
            channel = next((c for c in channels if c["channel_id"] == channel_id), None)
            channel_name = channel["channel_name"] if channel else channel_id
            await query.message.reply_text(
                f"⚠️ Stop monitoring this channel?\n{channel_name}",
                reply_markup=InlineKeyboardMarkup([[
                    InlineKeyboardButton("✅ Yes, remove",
                                         callback_data=f"cb_del_confirm:{channel_id}"),
                    InlineKeyboardButton("❌ Cancel", callback_data="cb_del_cancel"),
                ]]),
            )
            return

        # ── Delete Channel → execute ─────────────────────────────────────
        if data.startswith("cb_del_confirm:"):
            await query.answer()
            channel_id = data[len("cb_del_confirm:"):]
            channels = self.db.list_channels(telegram_id)
            channel = next((c for c in channels if c["channel_id"] == channel_id), None)
            channel_name = channel["channel_name"] if channel else channel_id
            self.db.conn.execute(
                "DELETE FROM channel_subscriptions WHERE telegram_id = ? AND channel_id = ?",
                (telegram_id, channel_id),
            )
            self.db.conn.commit()
            await query.message.reply_text(
                f"✅ Channel removed: {channel_name}",
                reply_markup=self._main_keyboard(),
            )
            return

        # ── Delete Channel → cancelled ───────────────────────────────────
        if data == "cb_del_cancel":
            await query.answer()
            await query.message.reply_text("Cancelled.", reply_markup=self._main_keyboard())
            return

        # ── Admin action buttons (admin only) ────────────────────────────
        if data.startswith(("adm_view:", "adm_grant:", "adm_dis:", "adm_block:", "adm_unblock:")):
            await query.answer()
            if Config.ADMIN_ID == 0 or telegram_id != Config.ADMIN_ID:
                return
            prefix, _, tid_str = data.partition(":")
            try:
                target_id = int(tid_str)
            except ValueError:
                return

            if prefix == "adm_view":
                detail = await asyncio.to_thread(self.db.get_admin_user_detail, target_id)
                now = datetime.now(timezone.utc)
                plan = detail["plan"]
                expires_at_str = detail["expires_at"]
                if plan == "pro" and expires_at_str:
                    exp = datetime.fromisoformat(expires_at_str)
                    plan_label = (f"PRO — expires {exp.strftime('%Y-%m-%d')}"
                                  if exp > now else f"PRO (EXPIRED {exp.strftime('%Y-%m-%d')})")
                else:
                    plan_label = "free"
                is_blocked = bool(detail.get("is_blocked", 0))
                channels = detail["channels"]
                ch_lines = "\n".join(
                    f"  • {ch['channel_name']} ({ch['channel_id']})" for ch in channels
                ) or "  (none)"
                block_btn = (
                    InlineKeyboardButton("✅ Unblock", callback_data=f"adm_unblock:{target_id}")
                    if is_blocked else
                    InlineKeyboardButton("🚫 Block",   callback_data=f"adm_block:{target_id}")
                )
                await query.message.reply_text(
                    f"👤 User: {target_id}\n"
                    f"Plan: {plan_label}\n"
                    f"Status: {'🚫 Blocked' if is_blocked else 'Active'}\n"
                    f"Channels ({len(channels)}):\n{ch_lines}",
                    reply_markup=InlineKeyboardMarkup([[
                        InlineKeyboardButton("💎 Grant PRO", callback_data=f"adm_grant:{target_id}"),
                        InlineKeyboardButton("❌ Dis PRO",   callback_data=f"adm_dis:{target_id}"),
                        block_btn,
                    ]]),
                )

            elif prefix == "adm_grant":
                await asyncio.to_thread(self.db.grant_pro, target_id, 30)
                await query.message.reply_text(f"✅ PRO granted to {target_id} for 30 days.")
                try:
                    await context.bot.send_message(
                        chat_id=target_id,
                        text=(
                            "✅ Your account has been upgraded to PRO!\n"
                            "Enjoy full Clip Intelligence for 30 days.\n"
                            "Use /top_videos to see your clips."
                        ),
                    )
                except Exception:
                    pass

            elif prefix == "adm_dis":
                await asyncio.to_thread(self.db.disable_pro, target_id)
                await query.message.reply_text(f"✅ PRO disabled for {target_id}. Now FREE.")
                try:
                    await context.bot.send_message(
                        chat_id=target_id,
                        text=(
                            "⚠️ Your PRO subscription has been disabled by admin.\n"
                            "You are now on the FREE plan.\n"
                            "Use /upgrade to reactivate PRO."
                        ),
                    )
                except Exception:
                    pass

            elif prefix == "adm_block":
                await asyncio.to_thread(self.db.block_user, target_id)
                await query.message.reply_text(f"🚫 User {target_id} blocked.")
                try:
                    await context.bot.send_message(
                        chat_id=target_id,
                        text="🚫 Your access to this bot has been disabled.",
                    )
                except Exception:
                    pass

            elif prefix == "adm_unblock":
                await asyncio.to_thread(self.db.unblock_user, target_id)
                await query.message.reply_text(f"✅ User {target_id} unblocked.")
                try:
                    await context.bot.send_message(
                        chat_id=target_id,
                        text=(
                            "✅ Your access to this bot has been restored.\n"
                            "You can now use all commands again."
                        ),
                    )
                except Exception:
                    pass
            return

        # ── Channel picker (existing flow) ───────────────────────────────
        if not data.startswith("pick_channel:"):
            return

        results = self.pending_search_results.get(telegram_id)
        if not results:
            await query.answer("Selection expired. Please search again.")
            return

        idx = int(data.split(":")[1])
        if idx >= len(results):
            await query.answer("Invalid selection.")
            return

        channel = results[idx]
        del self.pending_search_results[telegram_id]

        await self._save_channel_query(query, telegram_id, channel)
        await query.answer()

    def _build_limit_message(self, telegram_id: int, limit: int) -> tuple[str, InlineKeyboardMarkup | None]:
        """Returns (text, keyboard) for the channel-limit-reached error."""
        plan_info = self.db.get_user_plan(telegram_id)
        is_free = plan_info["plan"] != "pro"
        if is_free:
            text = (
                f"⚠️ Channel limit reached\n\n"
                f"You can monitor up to {limit} channels on the FREE plan.\n\n"
                f"💎 Upgrade to PRO to monitor up to {self._PRO_CHANNEL_LIMIT} channels\n"
                f"and unlock full Clip Intelligence."
            )
            keyboard = InlineKeyboardMarkup([[
                InlineKeyboardButton("💎 Upgrade to PRO", callback_data="cb_upgrade"),
            ]])
        else:
            text = (
                f"⚠️ Channel limit reached\n\n"
                f"You can monitor up to {limit} channels on the PRO plan."
            )
            keyboard = self._main_keyboard()
        return text, keyboard

    async def _save_channel(self, update: Update, telegram_id: int, channel: dict):
        """Used when channel comes from resolve_channel (keys: id, name)."""
        limit = self._get_channel_limit(telegram_id)
        if limit is not None:
            current = self.db.count_channels(telegram_id)
            if current >= limit:
                text, keyboard = self._build_limit_message(telegram_id, limit)
                await update.message.reply_text(text, reply_markup=keyboard)
                return
        self.db.add_channel(telegram_id, channel["id"], channel["name"])
        await update.message.reply_text(
            f"✅ Now monitoring:\n{channel['name']}",
            reply_markup=self._main_keyboard(),
        )

    async def _save_channel_query(self, query, telegram_id: int, channel: dict):
        """Used when channel comes from search_channels_by_name (keys: channel_id, title)."""
        limit = self._get_channel_limit(telegram_id)
        if limit is not None:
            current = self.db.count_channels(telegram_id)
            if current >= limit:
                text, keyboard = self._build_limit_message(telegram_id, limit)
                await query.edit_message_text(text, reply_markup=keyboard)
                return
        self.db.add_channel(telegram_id, channel["channel_id"], channel["title"])
        await query.edit_message_text(
            f"✅ Now monitoring:\n{channel['title']}",
            reply_markup=self._main_keyboard(),
        )

    async def top_videos(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        if await self._guard_blocked(update):
            return
        VALID_DAYS = {"7d": 7, "14d": 14, "30d": 30}

        if not context.args or context.args[0] not in VALID_DAYS:
            await update.message.reply_text(
                "Usage: /top_videos <period>\n"
                "Valid periods: 7d, 14d, 30d\n\n"
                "Example: /top_videos 7d",
                reply_markup=InlineKeyboardMarkup([[
                    InlineKeyboardButton("7 days",  callback_data="cb_top_7d"),
                    InlineKeyboardButton("14 days", callback_data="cb_top_14d"),
                    InlineKeyboardButton("30 days", callback_data="cb_top_30d"),
                ]]),
            )
            return

        await self._run_top_videos(
            update.effective_user.id,
            VALID_DAYS[context.args[0]],
            update.message.reply_text,
        )

    _MAX_CLIP_TS    = 5   # hard cap on timestamps shown per video
    _PRO_VIDEO_LIMIT = 5  # videos per channel for PRO
    _FREE_VIDEO_LIMIT = 3 # videos per channel for FREE
    _PRO_CLIP_VIDEOS = 5  # videos that get clip analysis for PRO
    _FREE_CLIP_VIDEOS = 1 # videos that get clip analysis for FREE

    async def _run_top_videos(self, telegram_id: int, days: int, reply_func):
        """
        Core top_videos logic shared by the /top_videos command and
        the cb_top_7d / cb_top_14d / cb_top_30d inline-button callbacks.
        reply_func — the send coroutine (reply_text or reply_text on query.message).
        Sends one Telegram message per channel for perceived speed.
        """
        try:
            await asyncio.to_thread(self.monitor.refresh_view_counts, telegram_id, days)
        except Exception as e:
            _log.warning("View count refresh failed (non-fatal): %s", e)

        channels = self.db.list_channels(telegram_id)
        if not channels:
            await reply_func(
                "You are not monitoring any channels yet.\nUse /add_channel to add one.",
                reply_markup=self._main_keyboard(),
            )
            return

        plan_info = self.db.get_user_plan(telegram_id)
        is_pro = plan_info["plan"] == "pro"
        video_limit    = self._PRO_VIDEO_LIMIT  if is_pro else self._FREE_VIDEO_LIMIT
        clip_videos    = self._PRO_CLIP_VIDEOS  if is_pro else self._FREE_CLIP_VIDEOS
        keyboard       = self._main_keyboard() if is_pro else self._main_keyboard_with_upgrade()
        upsell_footer  = "" if is_pro else "\n\n💎 PRO unlocks full Clip Intelligence."

        for channel in channels:
            # Progress indicator — user sees something immediately per channel
            await reply_func(f"🔍 Processing channel: {channel['channel_name']}…")

            rows = self.db.get_top_videos_for_channel(
                telegram_id, channel["channel_id"], days, limit=video_limit
            )

            text = f"🔥 Top Videos (Last {days}d) — {channel['channel_name']}\n"

            if not rows:
                text += (
                    "\n(No video data available yet)\n"
                    "ℹ️ Run /check_videos or wait for automatic sync."
                )
                await reply_func(text + upsell_footer, reply_markup=keyboard)
                continue

            if len(rows) < video_limit:
                text += f"(Only {len(rows)} video(s) in the last {days} days)\n"

            for i, row in enumerate(rows, start=1):
                view_count = row["view_count"] or 0
                text += (
                    f"\n{i}) {row['title']}\n"
                    f"Views: {view_count:,}\n"
                    f"Link: https://youtu.be/{row['video_id']}\n"
                )

                if i > clip_videos:
                    continue  # clip analysis only for allowed video slots

                # ── Transcript clips ──────────────────────────────────
                clips = await asyncio.to_thread(
                    get_recommended_clips, row["video_id"], self._MAX_CLIP_TS
                )
                if clips:
                    shown = clips if is_pro else clips[:1]
                    text += "Suggested Clips:\n"
                    for clip in shown:
                        text += f"- {clip['start_fmt']} – {clip['end_fmt']} ({clip['label']})\n"
                    if is_pro and len(clips) == self._MAX_CLIP_TS:
                        text += "ℹ️ Showing top 5 clip suggestions.\n"
                    text += "🧠 Transcript analysis.\n"
                    if not is_pro and len(clips) > 1:
                        text += "ℹ️ More clip suggestions available in PRO.\n"
                    continue  # transcript found — skip comment fallback

                # ── Comment timestamp fallback ────────────────────────
                comment_clips = await asyncio.to_thread(
                    get_comment_timestamps, row["video_id"], self.yt
                )
                if comment_clips:
                    shown = comment_clips if is_pro else comment_clips[:1]
                    text += "Community-Suggested Clips (from comments):\n"
                    for cc in shown:
                        text += f"- {cc['timestamp']} — \"{cc['comment'][:60]}\"\n"
                    text += "💬 Community timestamps.\n"
                    if not is_pro and len(comment_clips) > 1:
                        text += "ℹ️ More clip suggestions available in PRO.\n"
                else:
                    text += "ℹ️ No public transcript or timestamped comments.\n"

            text += "\n⚠️ User is responsible for content usage rights."
            await reply_func(text + upsell_footer, reply_markup=keyboard)

        # Footer note sent once after all channels
        await reply_func(
            "Note: Results may look identical across periods if a channel\n"
            "published few videos in the selected timeframe.",
            reply_markup=keyboard,
        )

    async def list_channels(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        if await self._guard_blocked(update):
            return
        telegram_id = update.effective_user.id
        rows = self.db.list_channels(telegram_id)

        if not rows:
            await update.message.reply_text("You are not monitoring any channels yet.")
            return

        text = "📺 Your monitored channels:\n\n"
        for r in rows:
            text += f"• {r['channel_name']}\n"

        await update.message.reply_text(text)

    async def check_videos(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        if await self._guard_blocked(update):
            return
        telegram_id = update.effective_user.id
        new_videos = self.monitor.check_for_new_videos(telegram_id)

        if not new_videos:
            await update.message.reply_text("📭 No new videos found.")
            return

        text = f"🎥 Found {len(new_videos)} new video(s):\n\n"
        for video in new_videos[:5]:
            text += (
                f"• {video['title']}\n"
                f"  📺 {video['channel_name']}\n"
                f"  🔗 https://youtu.be/{video['video_id']}\n\n"
            )

        if len(new_videos) > 5:
            text += f"... and {len(new_videos) - 5} more videos."

        await update.message.reply_text(text)

    # ------------------------------------------------------------------
    # /upgrade — show PRO benefits
    # ------------------------------------------------------------------
    async def upgrade(self, update: Update, _context: ContextTypes.DEFAULT_TYPE):
        if await self._guard_blocked(update):
            return
        telegram_id = update.effective_user.id
        plan_info = self.db.get_user_plan(telegram_id)

        if plan_info["plan"] == "pro" and plan_info["is_active"]:
            expiry = plan_info["expires_at"].strftime("%Y-%m-%d")
            await update.message.reply_text(
                f"✅ You are on the PRO plan.\n"
                f"Expires: {expiry}\n\n"
                "All PRO features are active.",
                reply_markup=self._main_keyboard(),
            )
            return

        if not self._is_admin_on():
            await update.message.reply_text(
                "⚠️ Upgrade is temporarily unavailable.\n"
                "Admin is currently offline.\n"
                "Please try again later.",
                reply_markup=self._main_keyboard(),
            )
            return

        await update.message.reply_text(
            f"💎 Upgrade to PRO\n\n{self._get_pro_description()}",
            reply_markup=self._main_keyboard_with_upgrade(),
        )

    # ------------------------------------------------------------------
    # /grant_pro <telegram_id> — admin only
    # ------------------------------------------------------------------
    async def cmd_grant_pro(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        if Config.ADMIN_ID == 0:
            _log.warning("/grant_pro called but ADMIN_ID is not configured in .env — ignoring.")
            return  # not set up; refuse silently
        if update.effective_user.id != Config.ADMIN_ID:
            return  # silently ignore non-admin callers

        if not context.args:
            await update.message.reply_text("Usage: /grant_pro <telegram_id>")
            return

        try:
            target_id = int(context.args[0])
        except ValueError:
            await update.message.reply_text("Invalid telegram_id.")
            return

        self.db.grant_pro(target_id, days=30)
        await update.message.reply_text(f"✅ PRO granted to {target_id} for 30 days.")

    # ------------------------------------------------------------------
    # /admin_help — admin command reference
    # ------------------------------------------------------------------
    async def admin_help(self, update: Update, _context: ContextTypes.DEFAULT_TYPE):
        if Config.ADMIN_ID == 0 or update.effective_user.id != Config.ADMIN_ID:
            return
        await update.message.reply_text(
            "👑 Admin Help\n\n"
            "📊 Monitoring\n"
            "• /admin_users — List all users\n"
            "• /admin_user <id> — View user detail\n\n"
            "💎 Subscription\n"
            "• /grant_pro <id> — Activate PRO (30 days)\n"
            "• /disable_pro <id> — Downgrade user to FREE\n\n"
            "🚫 Moderation\n"
            "• /block_user <id> — Block user from using bot\n"
            "• /unblock_user <id> — Restore user access\n\n"
            "⚙️ Operations\n"
            "• /admin_on — Enable upgrades & notify all users\n"
            "• /admin_off — Disable upgrades & notify all users\n"
            "• /admin_set_pro_desc — Edit PRO description\n\n"
            "Tip: Use /admin_users buttons to act without typing IDs."
        )

    # ------------------------------------------------------------------
    # /block_user <telegram_id> — admin only
    # ------------------------------------------------------------------
    async def block_user(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        if Config.ADMIN_ID == 0 or update.effective_user.id != Config.ADMIN_ID:
            return
        if not context.args:
            await update.message.reply_text("Usage: /block_user <telegram_id>")
            return
        try:
            target_id = int(context.args[0])
        except ValueError:
            await update.message.reply_text("Invalid telegram_id.")
            return
        await asyncio.to_thread(self.db.block_user, target_id)
        await update.message.reply_text(f"🚫 User {target_id} blocked.")
        try:
            await context.bot.send_message(
                chat_id=target_id,
                text="🚫 Your access to this bot has been disabled.",
            )
        except Exception:
            pass

    # ------------------------------------------------------------------
    # /unblock_user <telegram_id> — admin only
    # ------------------------------------------------------------------
    async def unblock_user(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        if Config.ADMIN_ID == 0 or update.effective_user.id != Config.ADMIN_ID:
            return
        if not context.args:
            await update.message.reply_text("Usage: /unblock_user <telegram_id>")
            return
        try:
            target_id = int(context.args[0])
        except ValueError:
            await update.message.reply_text("Invalid telegram_id.")
            return
        await asyncio.to_thread(self.db.unblock_user, target_id)
        await update.message.reply_text(f"✅ User {target_id} unblocked.")
        try:
            await context.bot.send_message(
                chat_id=target_id,
                text=(
                    "✅ Your access to this bot has been restored.\n"
                    "You can now use all commands again."
                ),
            )
        except Exception:
            pass

    # ------------------------------------------------------------------
    # /disable_pro <telegram_id> — admin only
    # ------------------------------------------------------------------
    async def disable_pro(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        if Config.ADMIN_ID == 0 or update.effective_user.id != Config.ADMIN_ID:
            return
        if not context.args:
            await update.message.reply_text("Usage: /disable_pro <telegram_id>")
            return
        try:
            target_id = int(context.args[0])
        except ValueError:
            await update.message.reply_text("Invalid telegram_id.")
            return
        await asyncio.to_thread(self.db.disable_pro, target_id)
        await update.message.reply_text(f"✅ PRO disabled for {target_id}. Now FREE.")
        try:
            await context.bot.send_message(
                chat_id=target_id,
                text=(
                    "⚠️ Your PRO subscription has been disabled by admin.\n"
                    "You are now on the FREE plan.\n"
                    "Use /upgrade to reactivate PRO."
                ),
            )
        except Exception:
            pass

    # ------------------------------------------------------------------
    # /admin_set_pro_desc — next message from admin becomes PRO description
    # ------------------------------------------------------------------
    async def admin_set_pro_desc(self, update: Update, _context: ContextTypes.DEFAULT_TYPE):
        if Config.ADMIN_ID == 0 or update.effective_user.id != Config.ADMIN_ID:
            return
        self.awaiting_pro_desc[update.effective_user.id] = True
        await update.message.reply_text(
            "Send the new PRO description as your next message.\n"
            "Plain text only. It will replace the current upgrade text."
        )

    # ------------------------------------------------------------------
    # /admin_on — re-enable upgrades and broadcast notice
    # ------------------------------------------------------------------
    async def admin_on(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        if Config.ADMIN_ID == 0 or update.effective_user.id != Config.ADMIN_ID:
            return
        await asyncio.to_thread(self.db.set_config, "admin_mode", "on")
        await update.message.reply_text("✅ Admin mode ON. Upgrades are available.")
        await self._broadcast_admin_notice(
            context.bot,
            "✅ Admin Notice\nPRO upgrades are open again.",
        )

    # ------------------------------------------------------------------
    # /admin_off — pause upgrades and broadcast notice
    # ------------------------------------------------------------------
    async def admin_off(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        if Config.ADMIN_ID == 0 or update.effective_user.id != Config.ADMIN_ID:
            return
        await asyncio.to_thread(self.db.set_config, "admin_mode", "off")
        await update.message.reply_text("✅ Admin mode OFF. Upgrades paused.")
        await self._broadcast_admin_notice(
            context.bot,
            "🔔 Admin Notice\nPRO upgrades are temporarily unavailable.",
        )

    # ------------------------------------------------------------------
    # /admin_users — list all known users (admin only)
    # ------------------------------------------------------------------
    async def admin_users(self, update: Update, _context: ContextTypes.DEFAULT_TYPE):
        if Config.ADMIN_ID == 0 or update.effective_user.id != Config.ADMIN_ID:
            return

        rows = await asyncio.to_thread(self.db.get_admin_user_summary)
        if not rows:
            await update.message.reply_text("No users found.")
            return

        now = datetime.now(timezone.utc)
        lines = [f"👥 Users ({len(rows)} total)\n"]
        keyboard_rows = []

        for r in rows:
            tid           = r[0]
            plan          = r[1]
            expires_at_str = r[2]
            channel_count = r[3]
            is_blocked    = bool(r[4])

            if plan == "pro" and expires_at_str:
                exp = datetime.fromisoformat(expires_at_str)
                plan_label = f"PRO {exp.strftime('%m-%d')}" if exp > now else "PRO(exp)"
            else:
                plan_label = "free"

            blocked_tag = " 🚫" if is_blocked else ""
            lines.append(f"• {tid} | {plan_label} | {channel_count}ch{blocked_tag}")

            block_btn = (
                InlineKeyboardButton("✅ Unblock", callback_data=f"adm_unblock:{tid}")
                if is_blocked else
                InlineKeyboardButton("🚫 Block",   callback_data=f"adm_block:{tid}")
            )
            keyboard_rows.append([
                InlineKeyboardButton("👤 View",      callback_data=f"adm_view:{tid}"),
                InlineKeyboardButton("💎 Grant",     callback_data=f"adm_grant:{tid}"),
                InlineKeyboardButton("❌ Dis PRO",   callback_data=f"adm_dis:{tid}"),
                block_btn,
            ])

        await update.message.reply_text(
            "\n".join(lines),
            reply_markup=InlineKeyboardMarkup(keyboard_rows),
        )

    # ------------------------------------------------------------------
    # /admin_user <telegram_id> — detail view for one user (admin only)
    # ------------------------------------------------------------------
    async def admin_user(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        if Config.ADMIN_ID == 0 or update.effective_user.id != Config.ADMIN_ID:
            return

        if not context.args:
            await update.message.reply_text("Usage: /admin_user <telegram_id>")
            return

        try:
            target_id = int(context.args[0])
        except ValueError:
            await update.message.reply_text("Invalid telegram_id — must be a number.")
            return

        detail = await asyncio.to_thread(self.db.get_admin_user_detail, target_id)
        if not detail:
            await update.message.reply_text(f"No data found for user {target_id}.")
            return

        now = datetime.now(timezone.utc)
        plan = detail["plan"]
        expires_at_str = detail["expires_at"]

        if plan == "pro" and expires_at_str:
            exp = datetime.fromisoformat(expires_at_str)
            if exp > now:
                plan_label = f"PRO — expires {exp.strftime('%Y-%m-%d')}"
            else:
                plan_label = f"PRO (EXPIRED {exp.strftime('%Y-%m-%d')})"
        else:
            plan_label = "free"

        is_blocked = bool(detail.get("is_blocked", 0))
        channels = detail["channels"]
        ch_lines = "\n".join(
            f"  • {ch['channel_name']} ({ch['channel_id']})" for ch in channels
        ) or "  (none)"

        blocked_label = "🚫 Blocked" if is_blocked else "Active"
        text = (
            f"👤 User: {target_id}\n"
            f"Plan: {plan_label}\n"
            f"Status: {blocked_label}\n"
            f"Channels ({len(channels)}):\n{ch_lines}"
        )
        block_btn = (
            InlineKeyboardButton("✅ Unblock", callback_data=f"adm_unblock:{target_id}")
            if is_blocked else
            InlineKeyboardButton("🚫 Block",   callback_data=f"adm_block:{target_id}")
        )
        await update.message.reply_text(
            text,
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("💎 Grant PRO",  callback_data=f"adm_grant:{target_id}"),
                InlineKeyboardButton("❌ Dis PRO",    callback_data=f"adm_dis:{target_id}"),
                block_btn,
            ]]),
        )

    # ------------------------------------------------------------------
    # Background job: check all users for new video uploads (every 10 min)
    # ------------------------------------------------------------------
    async def job_new_video_check(self, bot):
        telegram_ids = self.db.get_all_telegram_ids()
        total_channels = 0
        total_sent = 0

        for telegram_id in telegram_ids:
            try:
                channels = self.db.list_channels(telegram_id)
                total_channels += len(channels)
                new_videos = await asyncio.to_thread(self.monitor.check_for_new_videos, telegram_id)
                for video in new_videos:
                    text = (
                        f"🔔 New Video Uploaded\n\n"
                        f"Channel: {video['channel_name']}\n"
                        f"Title: {video['title']}\n"
                        f"Link: https://youtu.be/{video['video_id']}"
                    )
                    await bot.send_message(
                        chat_id=telegram_id,
                        text=text,
                        reply_markup=self._main_keyboard(),
                    )
                    total_sent += 1
            except Exception as e:
                _log.error("New video check failed for %s: %s", telegram_id, e)

        _log.info(
            "[%s] JOB:new_video_check — users=%d channels=%d new_videos=%d",
            datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M"),
            len(telegram_ids),
            total_channels,
            total_sent,
        )

    # ------------------------------------------------------------------
    # Background job: detect live streams + 30-min reminders (every 5 min)
    # ------------------------------------------------------------------
    async def job_live_check(self, bot):
        now = datetime.now(timezone.utc)
        telegram_ids = self.db.get_all_telegram_ids()
        total_channels = 0
        total_live = 0

        for telegram_id in telegram_ids:
            channels = self.db.list_channels(telegram_id)
            total_channels += len(channels)
            for channel in channels:
                try:
                    live_info = await asyncio.to_thread(
                        self.monitor.check_live_for_channel, channel["channel_id"]
                    )
                    state = self.db.get_live_state(telegram_id, channel["channel_id"])

                    if live_info:
                        total_live += 1
                        # Decide whether to send a notification
                        if not state or not state["is_live"]:
                            should_notify = True   # channel just went live
                        elif not state["last_notified_at"]:
                            should_notify = True   # live state exists but reminder was never sent
                        else:
                            last = datetime.fromisoformat(state["last_notified_at"])
                            should_notify = (now - last).total_seconds() >= 1800

                        if should_notify:
                            text = (
                                f"🔴 Channel Is LIVE\n\n"
                                f"Channel: {channel['channel_name']}\n"
                                f"Title: {live_info['title']}\n"
                                f"Watch live: https://youtu.be/{live_info['video_id']}\n\n"
                                "(You will receive reminders every 30 minutes while live)"
                            )
                            await bot.send_message(
                                chat_id=telegram_id,
                                text=text,
                                reply_markup=self._main_keyboard(),
                            )
                            self.db.upsert_live_state(
                                telegram_id, channel["channel_id"],
                                True, live_info["video_id"], now.isoformat()
                            )
                        else:
                            # Still live — keep existing state, no DB write needed
                            pass
                    else:
                        if state and state["is_live"]:
                            # Stream ended — clear live state
                            self.db.upsert_live_state(
                                telegram_id, channel["channel_id"],
                                False, None, None
                            )
                except Exception as e:
                    _log.error(
                        "Live check failed for %s/%s: %s",
                        telegram_id, channel["channel_id"], e
                    )

        _log.info(
            "[%s] JOB:live_check — users=%d channels=%d live_active=%d",
            now.strftime("%Y-%m-%d %H:%M"),
            len(telegram_ids),
            total_channels,
            total_live,
        )