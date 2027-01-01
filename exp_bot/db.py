"""Small atomic metadata transactions; no network or awaits inside a transaction."""

import calendar
import json
import re
import sqlite3
import time
import uuid
from decimal import ROUND_CEILING, Decimal
from pathlib import Path

NANO = Decimal(10) ** 9
_USER_MENTION_RE = re.compile(r"^<@!?(\d+)>$")


def nano(value):
    d = Decimal(str(value))
    if not d.is_finite() or d < 0:
        raise ValueError("Invalid cost")
    return int((d * NANO).to_integral_value(rounding=ROUND_CEILING))


SKIP_KINDS = ("search_round", "continue", "error", "roleplay", "welcome", "agent", "aux", "mimic")


def estimate_tokens(text: str) -> int:
    """Estimación rápida y conservadora de tokens (~4 bytes UTF-8 por token)."""
    raw = str(text or "")
    if not raw:
        return 0
    return max(1, (len(raw.encode("utf-8")) + 3) // 4)


class Denied(Exception):
    """A safe, user-facing denial."""


class Store:
    def __init__(
        self,
        path: Path,
        *,
        owner: int,
        budget: Decimal,
        quota=10,
        hours=5,
        searches=10,
        admins=(),
        tokens=50000,
        premium_tokens=500000,
        premium_ids=(),
    ):
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.db = sqlite3.connect(path, timeout=5.0, isolation_level=None)
        path.chmod(0o600)
        self.db.row_factory = sqlite3.Row
        self.owner, self.budget = owner, nano(budget)
        self.admins = {int(a) for a in admins} | {int(owner)}
        self.premium_ids = {int(p) for p in premium_ids}
        self.quota, self.window, self.searches = quota, hours * 3600, searches
        self.token_quota = tokens
        self.premium_token_quota = premium_tokens
        self.db.executescript("""
            PRAGMA journal_mode=WAL;
            PRAGMA busy_timeout=5000;
            CREATE TABLE IF NOT EXISTS users(user_id INTEGER PRIMARY KEY, allowed INTEGER DEFAULT 1,
                model_id TEXT, premium INTEGER DEFAULT 0, tier TEXT DEFAULT 'freemium',
                quota_override INTEGER, created_at INTEGER, display_name TEXT);
            CREATE TABLE IF NOT EXISTS usage_events(id INTEGER PRIMARY KEY, user_id INTEGER, ts INTEGER,
                model TEXT, prompt_tokens INTEGER, completion_tokens INTEGER, total_tokens INTEGER,
                cost_nano INTEGER, kind TEXT);
            CREATE INDEX IF NOT EXISTS usage_user_ts ON usage_events(user_id,ts);
            CREATE TABLE IF NOT EXISTS reservations(id TEXT PRIMARY KEY, ts INTEGER, cost_nano INTEGER);
            CREATE TABLE IF NOT EXISTS openrouter_inflight(id TEXT PRIMARY KEY, ts INTEGER);
            CREATE TABLE IF NOT EXISTS search_events(user_id INTEGER, ts INTEGER);
            CREATE INDEX IF NOT EXISTS search_user_ts ON search_events(user_id,ts);
            CREATE TABLE IF NOT EXISTS flags(key TEXT PRIMARY KEY, value TEXT);
            CREATE TABLE IF NOT EXISTS deep_events(user_id INTEGER, ts INTEGER);
            CREATE INDEX IF NOT EXISTS deep_user_ts ON deep_events(user_id,ts);
            CREATE TABLE IF NOT EXISTS image_events(id INTEGER PRIMARY KEY, user_id INTEGER, ts INTEGER,
                kind TEXT);
            CREATE INDEX IF NOT EXISTS image_user_ts ON image_events(user_id,ts);
            CREATE TABLE IF NOT EXISTS video_events(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                ts INTEGER NOT NULL,
                kind TEXT NOT NULL DEFAULT 'video',
                model TEXT DEFAULT '',
                seconds INTEGER DEFAULT 0);
            CREATE INDEX IF NOT EXISTS video_user_kind_ts ON video_events(user_id, kind, ts);
            CREATE INDEX IF NOT EXISTS video_kind_ts ON video_events(kind, ts);
            CREATE TABLE IF NOT EXISTS voice_live_events(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                guild_id INTEGER DEFAULT 0,
                ts INTEGER NOT NULL,
                bucket TEXT NOT NULL DEFAULT 'eco',
                model TEXT DEFAULT '',
                seconds INTEGER DEFAULT 0,
                byok INTEGER DEFAULT 0);
            CREATE INDEX IF NOT EXISTS voice_live_user_bucket_ts ON voice_live_events(user_id, bucket, ts);
            CREATE INDEX IF NOT EXISTS voice_live_ts ON voice_live_events(ts);
            CREATE TABLE IF NOT EXISTS mimic_settings(
                guild_id INTEGER PRIMARY KEY,
                autogen INTEGER DEFAULT 0,
                interval_msgs INTEGER DEFAULT 20,
                random_interval INTEGER DEFAULT 0,
                mention_users INTEGER DEFAULT 0,
                auto_memes INTEGER DEFAULT 0,
                meme_chance INTEGER DEFAULT 10,
                webhook_url TEXT DEFAULT '',
                mod_pii INTEGER DEFAULT 1,
                mod_nsfw INTEGER DEFAULT 1,
                updated_at INTEGER DEFAULT 0);
            CREATE TABLE IF NOT EXISTS guild_webhooks(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id INTEGER NOT NULL,
                channel_id INTEGER NOT NULL,
                webhook_id INTEGER NOT NULL UNIQUE,
                webhook_token TEXT NOT NULL,
                name TEXT NOT NULL,
                avatar_url TEXT DEFAULT '',
                created_by INTEGER NOT NULL,
                created_at INTEGER NOT NULL);
            CREATE INDEX IF NOT EXISTS guild_webhooks_guild ON guild_webhooks(guild_id, created_at DESC);
            CREATE TABLE IF NOT EXISTS mimic_channels(
                guild_id INTEGER NOT NULL,
                channel_id INTEGER NOT NULL,
                added_at INTEGER NOT NULL,
                PRIMARY KEY(guild_id, channel_id));
            CREATE TABLE IF NOT EXISTS mimic_messages(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id INTEGER NOT NULL,
                channel_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                author_name TEXT NOT NULL DEFAULT '',
                content TEXT NOT NULL,
                ts INTEGER NOT NULL);
            CREATE INDEX IF NOT EXISTS mimic_msg_guild_id ON mimic_messages(guild_id, id DESC);
            CREATE TABLE IF NOT EXISTS mimic_filters(
                guild_id INTEGER NOT NULL,
                word TEXT NOT NULL,
                added_at INTEGER NOT NULL,
                PRIMARY KEY(guild_id, word));
            CREATE TABLE IF NOT EXISTS mimic_events(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id INTEGER NOT NULL,
                ts INTEGER NOT NULL,
                kind TEXT NOT NULL DEFAULT 'auto');
            CREATE INDEX IF NOT EXISTS mimic_events_guild_ts ON mimic_events(guild_id, ts);
            CREATE TABLE IF NOT EXISTS mimic_bot_messages(
                message_id INTEGER PRIMARY KEY,
                guild_id INTEGER NOT NULL,
                ts INTEGER NOT NULL);
            CREATE INDEX IF NOT EXISTS mimic_bot_msg_ts ON mimic_bot_messages(ts);
            CREATE TABLE IF NOT EXISTS image_strikes(id INTEGER PRIMARY KEY, user_id INTEGER, ts INTEGER,
                layer TEXT, category TEXT, severe INTEGER DEFAULT 0);
            CREATE INDEX IF NOT EXISTS image_strikes_user ON image_strikes(user_id,ts);
            CREATE TABLE IF NOT EXISTS memories(
                id INTEGER PRIMARY KEY, user_id INTEGER, text TEXT, ts INTEGER);
            CREATE INDEX IF NOT EXISTS memories_user ON memories(user_id, ts);
            CREATE TABLE IF NOT EXISTS style_cache(
                user_id INTEGER PRIMARY KEY, block TEXT, updated_at INTEGER);
            CREATE TABLE IF NOT EXISTS agent_threads(
                thread_id INTEGER PRIMARY KEY, user_id INTEGER, mode TEXT,
                summary TEXT, sources_json TEXT, updated_at INTEGER);
            CREATE TABLE IF NOT EXISTS chat_threads(
                thread_id INTEGER PRIMARY KEY, user_id INTEGER, title TEXT,
                seed_user TEXT, seed_assistant TEXT, updated_at INTEGER);
            CREATE TABLE IF NOT EXISTS agent_events(
                id INTEGER PRIMARY KEY, user_id INTEGER, ts INTEGER, mode TEXT, osint INTEGER DEFAULT 0);
            CREATE INDEX IF NOT EXISTS agent_user_ts ON agent_events(user_id,ts);
            CREATE TABLE IF NOT EXISTS osint_cases(
                id INTEGER PRIMARY KEY, user_id INTEGER, seed TEXT, kind TEXT, title TEXT,
                profile_json TEXT, created_at INTEGER, updated_at INTEGER);
            CREATE INDEX IF NOT EXISTS osint_cases_user ON osint_cases(user_id, updated_at);
            CREATE TABLE IF NOT EXISTS osint_findings(
                id INTEGER PRIMARY KEY, case_id INTEGER, field TEXT, value TEXT, source TEXT,
                confidence TEXT, url TEXT, extra_json TEXT, ts INTEGER);
            CREATE INDEX IF NOT EXISTS osint_findings_case ON osint_findings(case_id);
            CREATE TABLE IF NOT EXISTS alerts(
                id INTEGER PRIMARY KEY, user_id INTEGER, channel_id INTEGER,
                kind TEXT, target TEXT, condition TEXT, threshold REAL,
                interval_hours INTEGER DEFAULT 24, last_triggered INTEGER DEFAULT 0,
                active INTEGER DEFAULT 1, created_at INTEGER);
            CREATE INDEX IF NOT EXISTS alerts_user ON alerts(user_id, active);
            CREATE TABLE IF NOT EXISTS guild_settings(
                guild_id INTEGER PRIMARY KEY, language TEXT DEFAULT 'es', prefix TEXT DEFAULT '.',
                uncensored_enabled INTEGER DEFAULT 0, ranking_servers_enabled INTEGER DEFAULT 1,
                updated_at INTEGER);
            CREATE TABLE IF NOT EXISTS guild_activity_stats(
                guild_id INTEGER PRIMARY KEY,
                ask_count INTEGER DEFAULT 0,
                image_count INTEGER DEFAULT 0,
                updated_at INTEGER DEFAULT 0);
            CREATE TABLE IF NOT EXISTS guild_modules(
                guild_id INTEGER NOT NULL,
                module_key TEXT NOT NULL,
                enabled INTEGER NOT NULL,
                updated_by INTEGER DEFAULT 0,
                updated_at INTEGER DEFAULT 0,
                PRIMARY KEY(guild_id, module_key));
            CREATE TABLE IF NOT EXISTS dm_messages(
                id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL, role TEXT NOT NULL,
                content TEXT NOT NULL, tokens INTEGER DEFAULT 0, ts INTEGER NOT NULL);
            CREATE INDEX IF NOT EXISTS dm_messages_user ON dm_messages(user_id, id);
            CREATE TABLE IF NOT EXISTS dm_state(
                user_id INTEGER PRIMARY KEY, summary TEXT DEFAULT '', summary_tokens INTEGER DEFAULT 0,
                auto_compact INTEGER DEFAULT 1, compactions INTEGER DEFAULT 0, updated_at INTEGER DEFAULT 0);
            CREATE TABLE IF NOT EXISTS ranking_configs(
                guild_id INTEGER PRIMARY KEY,
                channel_id INTEGER DEFAULT 0,
                enabled INTEGER DEFAULT 1,
                weekly_enabled INTEGER DEFAULT 1,
                monthly_enabled INTEGER DEFAULT 1,
                weekly_day INTEGER DEFAULT 0,
                post_hour INTEGER DEFAULT 10,
                top_n INTEGER DEFAULT 10,
                count_afk INTEGER DEFAULT 0,
                ignored_channels TEXT DEFAULT '[]',
                embed_color INTEGER DEFAULT 15790320,
                title_weekly TEXT DEFAULT '',
                title_monthly TEXT DEFAULT '',
                description TEXT DEFAULT '',
                messages_title TEXT DEFAULT '',
                voice_title TEXT DEFAULT '',
                footer_text TEXT DEFAULT '',
                thumbnail_url TEXT DEFAULT 'server',
                image_url TEXT DEFAULT '',
                medals TEXT DEFAULT '',
                show_bars INTEGER DEFAULT 0,
                show_timestamp INTEGER DEFAULT 1,
                last_weekly_key TEXT DEFAULT '',
                last_monthly_key TEXT DEFAULT '',
                live_mode INTEGER DEFAULT 0,
                live_message_id INTEGER DEFAULT 0,
                role_scope TEXT DEFAULT 'off',
                role_source TEXT DEFAULT 'weekly_msgs',
                role_top1_id INTEGER DEFAULT 0,
                role_top2_id INTEGER DEFAULT 0,
                role_top3_id INTEGER DEFAULT 0,
                role_holders TEXT DEFAULT '{}',
                role_rules TEXT DEFAULT '{}',
                notice_message_id INTEGER DEFAULT 0,
                notice_delete_at INTEGER DEFAULT 0,
                updated_at INTEGER DEFAULT 0);
            CREATE TABLE IF NOT EXISTS ranking_daily(
                guild_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                day TEXT NOT NULL,
                messages INTEGER DEFAULT 0,
                voice_seconds INTEGER DEFAULT 0,
                PRIMARY KEY(guild_id, user_id, day));
            CREATE INDEX IF NOT EXISTS ranking_daily_guild_day ON ranking_daily(guild_id, day);
            CREATE TABLE IF NOT EXISTS ranking_voice_sessions(
                guild_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                channel_id INTEGER NOT NULL,
                joined_at INTEGER NOT NULL,
                PRIMARY KEY(guild_id, user_id));
            CREATE TABLE IF NOT EXISTS bump_ranking_configs(
                guild_id INTEGER PRIMARY KEY,
                channel_id INTEGER DEFAULT 0,
                enabled INTEGER DEFAULT 1,
                weekly_enabled INTEGER DEFAULT 1,
                monthly_enabled INTEGER DEFAULT 1,
                weekly_day INTEGER DEFAULT 0,
                post_hour INTEGER DEFAULT 10,
                top_n INTEGER DEFAULT 10,
                embed_color INTEGER DEFAULT 15790320,
                title_weekly TEXT DEFAULT '',
                title_monthly TEXT DEFAULT '',
                description TEXT DEFAULT '',
                bumps_title TEXT DEFAULT '',
                footer_text TEXT DEFAULT '',
                thumbnail_url TEXT DEFAULT 'server',
                image_url TEXT DEFAULT '',
                medals TEXT DEFAULT '',
                show_timestamp INTEGER DEFAULT 1,
                last_weekly_key TEXT DEFAULT '',
                last_monthly_key TEXT DEFAULT '',
                live_mode INTEGER DEFAULT 1,
                live_message_id INTEGER DEFAULT 0,
                role_scope TEXT DEFAULT 'off',
                role_source TEXT DEFAULT 'weekly_bumps',
                role_top1_id INTEGER DEFAULT 0,
                role_top2_id INTEGER DEFAULT 0,
                role_top3_id INTEGER DEFAULT 0,
                role_holders TEXT DEFAULT '{}',
                role_rules TEXT DEFAULT '{}',
                notice_message_id INTEGER DEFAULT 0,
                notice_delete_at INTEGER DEFAULT 0,
                updated_at INTEGER DEFAULT 0);
            CREATE TABLE IF NOT EXISTS bump_events(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                bot_id INTEGER DEFAULT 0,
                ts INTEGER NOT NULL);
            CREATE INDEX IF NOT EXISTS bump_events_guild_ts ON bump_events(guild_id, ts);
            CREATE INDEX IF NOT EXISTS bump_events_guild_user_ts ON bump_events(guild_id, user_id, ts);
            CREATE TABLE IF NOT EXISTS roleplay_channels(
                channel_id INTEGER PRIMARY KEY,
                guild_id INTEGER NOT NULL,
                enabled INTEGER DEFAULT 1,
                webhook_id INTEGER DEFAULT 0,
                webhook_token TEXT DEFAULT '',
                webhook_name TEXT NOT NULL DEFAULT 'Personaje',
                avatar_url TEXT DEFAULT '',
                personality TEXT NOT NULL DEFAULT '',
                objective TEXT DEFAULT '',
                model_key TEXT DEFAULT '',
                created_by INTEGER DEFAULT 0,
                global_summary TEXT DEFAULT '',
                msg_count INTEGER DEFAULT 0,
                summary_at_count INTEGER DEFAULT 0,
                created_at INTEGER DEFAULT 0,
                updated_at INTEGER DEFAULT 0);
            CREATE INDEX IF NOT EXISTS roleplay_channels_guild ON roleplay_channels(guild_id);
            CREATE TABLE IF NOT EXISTS roleplay_messages(
                id INTEGER PRIMARY KEY,
                channel_id INTEGER NOT NULL,
                guild_id INTEGER NOT NULL,
                author_id INTEGER NOT NULL,
                author_name TEXT NOT NULL,
                role TEXT NOT NULL,
                content TEXT NOT NULL,
                ts INTEGER NOT NULL);
            CREATE INDEX IF NOT EXISTS roleplay_messages_ch ON roleplay_messages(channel_id, id);
            CREATE TABLE IF NOT EXISTS roleplay_user_memory(
                channel_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                display_name TEXT DEFAULT '',
                notes TEXT DEFAULT '',
                interactions INTEGER DEFAULT 0,
                last_summary_at INTEGER DEFAULT 0,
                updated_at INTEGER DEFAULT 0,
                PRIMARY KEY(channel_id, user_id));
            CREATE TABLE IF NOT EXISTS welcome_configs(
                guild_id INTEGER PRIMARY KEY,
                channel_id INTEGER DEFAULT 0,
                enabled INTEGER DEFAULT 1,
                webhook_id INTEGER DEFAULT 0,
                webhook_token TEXT DEFAULT '',
                webhook_name TEXT NOT NULL DEFAULT 'Bienvenidas',
                avatar_url TEXT DEFAULT '',
                personality TEXT NOT NULL DEFAULT '',
                extra_prompt TEXT DEFAULT '',
                sent_count INTEGER DEFAULT 0,
                updated_at INTEGER DEFAULT 0);
            CREATE TABLE IF NOT EXISTS guild_log_configs(
                guild_id INTEGER PRIMARY KEY,
                channel_id INTEGER DEFAULT 0,
                enabled INTEGER DEFAULT 1,
                webhook_id INTEGER DEFAULT 0,
                webhook_token TEXT DEFAULT '',
                updated_at INTEGER DEFAULT 0);
            CREATE TABLE IF NOT EXISTS audio_events(
                id INTEGER PRIMARY KEY,
                user_id INTEGER NOT NULL,
                ts INTEGER NOT NULL,
                seconds REAL DEFAULT 0,
                provider TEXT DEFAULT 'groq');
            CREATE INDEX IF NOT EXISTS audio_user_ts ON audio_events(user_id, ts);
            CREATE TABLE IF NOT EXISTS ai_messages(
                message_id INTEGER PRIMARY KEY,
                channel_id INTEGER DEFAULT 0,
                ts INTEGER NOT NULL);
            CREATE INDEX IF NOT EXISTS ai_messages_ts ON ai_messages(ts);
            CREATE TABLE IF NOT EXISTS user_byok(
                user_id INTEGER PRIMARY KEY,
                provider TEXT NOT NULL,
                model_id TEXT DEFAULT '',
                key_ciphertext TEXT NOT NULL,
                key_hint TEXT DEFAULT '',
                enabled INTEGER DEFAULT 1,
                recent_models TEXT DEFAULT '[]',
                updated_at INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS blocked_urls(
                url_hash TEXT PRIMARY KEY,
                host TEXT NOT NULL,
                category TEXT NOT NULL,
                severe INTEGER DEFAULT 0,
                reported_by INTEGER DEFAULT 0,
                ts INTEGER NOT NULL);
            CREATE INDEX IF NOT EXISTS blocked_urls_host ON blocked_urls(host);
            CREATE TABLE IF NOT EXISTS guild_media_access(
                guild_id INTEGER PRIMARY KEY,
                enabled INTEGER NOT NULL DEFAULT 0,
                updated_by INTEGER NOT NULL DEFAULT 0,
                updated_at INTEGER NOT NULL DEFAULT 0,
                note TEXT DEFAULT '');
            CREATE TABLE IF NOT EXISTS skyoe_frontier_events(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                guild_id INTEGER NOT NULL,
                model_key TEXT NOT NULL,
                ts INTEGER NOT NULL);
            CREATE INDEX IF NOT EXISTS skyoe_frontier_user_ts
                ON skyoe_frontier_events(user_id, guild_id, ts);
            CREATE TABLE IF NOT EXISTS guild_tiers(
                guild_id INTEGER PRIMARY KEY,
                tier TEXT NOT NULL DEFAULT 'none',
                updated_by INTEGER NOT NULL DEFAULT 0,
                updated_at INTEGER NOT NULL DEFAULT 0,
                note TEXT DEFAULT '');
            CREATE TABLE IF NOT EXISTS guild_alert_channels(
                guild_id INTEGER PRIMARY KEY,
                rss_channel_id INTEGER DEFAULT 0,
                social_channel_id INTEGER DEFAULT 0,
                updated_at INTEGER DEFAULT 0);
            CREATE TABLE IF NOT EXISTS mimic_gifs(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id INTEGER NOT NULL,
                url TEXT NOT NULL,
                added_by INTEGER DEFAULT 0,
                ts INTEGER NOT NULL,
                UNIQUE(guild_id, url));
            CREATE INDEX IF NOT EXISTS mimic_gifs_guild ON mimic_gifs(guild_id, id);
            PRAGMA user_version=20;
        """)
        cols = {r[1] for r in self.db.execute("PRAGMA table_info(users)")}
        if "display_name" not in cols:
            self.db.execute("ALTER TABLE users ADD COLUMN display_name TEXT")
        if "tone" not in cols:
            self.db.execute("ALTER TABLE users ADD COLUMN tone TEXT")
        if "banned" not in cols:
            self.db.execute("ALTER TABLE users ADD COLUMN banned INTEGER DEFAULT 0")
        if "ban_reason" not in cols:
            self.db.execute("ALTER TABLE users ADD COLUMN ban_reason TEXT")
        if "image_blocked" not in cols:
            self.db.execute("ALTER TABLE users ADD COLUMN image_blocked INTEGER DEFAULT 0")
        if "image_block_reason" not in cols:
            self.db.execute("ALTER TABLE users ADD COLUMN image_block_reason TEXT")
        if "model_onboarded" not in cols:
            self.db.execute("ALTER TABLE users ADD COLUMN model_onboarded INTEGER DEFAULT 0")
        if "stream_enabled" not in cols:
            self.db.execute("ALTER TABLE users ADD COLUMN stream_enabled INTEGER DEFAULT 1")
        if "custom_tone" not in cols:
            self.db.execute("ALTER TABLE users ADD COLUMN custom_tone TEXT")
        if "quota_reset_id" not in cols:
            self.db.execute("ALTER TABLE users ADD COLUMN quota_reset_id INTEGER DEFAULT 0")
        alert_cols = {r[1] for r in self.db.execute("PRAGMA table_info(alerts)")}
        if "interval_minutes" not in alert_cols:
            self.db.execute("ALTER TABLE alerts ADD COLUMN interval_minutes INTEGER DEFAULT 0")
        if "title" not in alert_cols:
            self.db.execute("ALTER TABLE alerts ADD COLUMN title TEXT DEFAULT ''")
        if "keywords" not in alert_cols:
            self.db.execute("ALTER TABLE alerts ADD COLUMN keywords TEXT DEFAULT ''")
        if "seen_keys" not in alert_cols:
            self.db.execute("ALTER TABLE alerts ADD COLUMN seen_keys TEXT DEFAULT '[]'")
        if "etag" not in alert_cols:
            self.db.execute("ALTER TABLE alerts ADD COLUMN etag TEXT DEFAULT ''")
        if "last_modified" not in alert_cols:
            self.db.execute("ALTER TABLE alerts ADD COLUMN last_modified TEXT DEFAULT ''")
        if "mention_role_id" not in alert_cols:
            self.db.execute("ALTER TABLE alerts ADD COLUMN mention_role_id INTEGER DEFAULT 0")
        if "delivery" not in alert_cols:
            self.db.execute("ALTER TABLE alerts ADD COLUMN delivery TEXT DEFAULT 'dm'")
        if "guild_id" not in alert_cols:
            self.db.execute("ALTER TABLE alerts ADD COLUMN guild_id INTEGER DEFAULT 0")
        if "abliterated_banned" not in cols:
            self.db.execute("ALTER TABLE users ADD COLUMN abliterated_banned INTEGER DEFAULT 0")
        if "abliterated_ban_reason" not in cols:
            self.db.execute("ALTER TABLE users ADD COLUMN abliterated_ban_reason TEXT")
        if "tier" not in cols:
            self.db.execute("ALTER TABLE users ADD COLUMN tier TEXT DEFAULT 'freemium'")
        self.db.execute(
            "UPDATE users SET tier='premium' "
            "WHERE premium=1 AND (tier IS NULL OR TRIM(tier)='' OR LOWER(TRIM(tier))='freemium')"
        )
        self.db.execute(
            "UPDATE users SET premium=1 WHERE LOWER(TRIM(COALESCE(tier, ''))) IN ('premium', 'ultra') AND COALESCE(premium, 0)=0"
        )
        byok_cols = {r[1] for r in self.db.execute("PRAGMA table_info(user_byok)")}
        if byok_cols and "recent_models" not in byok_cols:
            self.db.execute("ALTER TABLE user_byok ADD COLUMN recent_models TEXT DEFAULT '[]'")
        if "ai_used" not in cols:
            self.db.execute("ALTER TABLE users ADD COLUMN ai_used INTEGER DEFAULT 0")
            self.db.execute(
                """
                INSERT OR IGNORE INTO users(user_id, allowed, ai_used)
                SELECT user_id, 0, 1 FROM (
                    SELECT user_id FROM usage_events
                    UNION SELECT user_id FROM image_events
                    UNION SELECT user_id FROM audio_events
                    UNION SELECT user_id FROM agent_events
                    UNION SELECT user_id FROM roleplay_user_memory
                    UNION SELECT user_id FROM memories
                    UNION SELECT user_id FROM dm_messages
                    UNION SELECT user_id FROM style_cache
                )
                """
            )
            self.db.execute(
                """
                UPDATE users SET ai_used = 1
                WHERE user_id IN (SELECT user_id FROM usage_events)
                   OR user_id IN (SELECT user_id FROM image_events)
                   OR user_id IN (SELECT user_id FROM audio_events)
                   OR user_id IN (SELECT user_id FROM agent_events)
                   OR user_id IN (SELECT user_id FROM roleplay_user_memory)
                   OR user_id IN (SELECT user_id FROM memories)
                   OR user_id IN (SELECT user_id FROM dm_messages)
                   OR user_id IN (SELECT user_id FROM style_cache)
                """
            )
        tcols = {r[1] for r in self.db.execute("PRAGMA table_info(agent_threads)")}
        if "model_key" not in tcols:
            self.db.execute("ALTER TABLE agent_threads ADD COLUMN model_key TEXT")
        if "osint" not in tcols:
            self.db.execute("ALTER TABLE agent_threads ADD COLUMN osint INTEGER DEFAULT 0")
        gcols = {r[1] for r in self.db.execute("PRAGMA table_info(guild_settings)")}
        if "prefix" not in gcols:
            self.db.execute("ALTER TABLE guild_settings ADD COLUMN prefix TEXT DEFAULT '.'")
        if "uncensored_enabled" not in gcols:
            self.db.execute(
                "ALTER TABLE guild_settings ADD COLUMN uncensored_enabled INTEGER DEFAULT 0"
            )
        if "ranking_servers_enabled" not in gcols:
            self.db.execute(
                "ALTER TABLE guild_settings ADD COLUMN ranking_servers_enabled INTEGER DEFAULT 1"
            )
        mcols = {r[1] for r in self.db.execute("PRAGMA table_info(mimic_settings)")}
        if "meme_chance" not in mcols:
            self.db.execute(
                "ALTER TABLE mimic_settings ADD COLUMN meme_chance INTEGER DEFAULT 10"
            )
        if "webhook_url" not in mcols:
            self.db.execute(
                "ALTER TABLE mimic_settings ADD COLUMN webhook_url TEXT DEFAULT ''"
            )
        if "mod_pii" not in mcols:
            self.db.execute(
                "ALTER TABLE mimic_settings ADD COLUMN mod_pii INTEGER DEFAULT 1"
            )
        if "mod_nsfw" not in mcols:
            self.db.execute(
                "ALTER TABLE mimic_settings ADD COLUMN mod_nsfw INTEGER DEFAULT 1"
            )
        mc_cols = {r[1] for r in self.db.execute("PRAGMA table_info(mimic_channels)")}
        if "webhook_url" not in mc_cols:
            self.db.execute(
                "ALTER TABLE mimic_channels ADD COLUMN webhook_url TEXT DEFAULT ''"
            )
        rcols = {r[1] for r in self.db.execute("PRAGMA table_info(ranking_configs)")}
        if "live_mode" not in rcols:
            self.db.execute("ALTER TABLE ranking_configs ADD COLUMN live_mode INTEGER DEFAULT 0")
        if "live_message_id" not in rcols:
            self.db.execute("ALTER TABLE ranking_configs ADD COLUMN live_message_id INTEGER DEFAULT 0")
        if "role_scope" not in rcols:
            self.db.execute("ALTER TABLE ranking_configs ADD COLUMN role_scope TEXT DEFAULT 'off'")
        if "role_source" not in rcols:
            self.db.execute("ALTER TABLE ranking_configs ADD COLUMN role_source TEXT DEFAULT 'weekly_msgs'")
        if "role_top1_id" not in rcols:
            self.db.execute("ALTER TABLE ranking_configs ADD COLUMN role_top1_id INTEGER DEFAULT 0")
        if "role_top2_id" not in rcols:
            self.db.execute("ALTER TABLE ranking_configs ADD COLUMN role_top2_id INTEGER DEFAULT 0")
        if "role_top3_id" not in rcols:
            self.db.execute("ALTER TABLE ranking_configs ADD COLUMN role_top3_id INTEGER DEFAULT 0")
        if "role_holders" not in rcols:
            self.db.execute("ALTER TABLE ranking_configs ADD COLUMN role_holders TEXT DEFAULT '{}'")
        if "role_rules" not in rcols:
            self.db.execute("ALTER TABLE ranking_configs ADD COLUMN role_rules TEXT DEFAULT '{}'")
        if "notice_message_id" not in rcols:
            self.db.execute("ALTER TABLE ranking_configs ADD COLUMN notice_message_id INTEGER DEFAULT 0")
        if "notice_delete_at" not in rcols:
            self.db.execute("ALTER TABLE ranking_configs ADD COLUMN notice_delete_at INTEGER DEFAULT 0")
        rpcols = {r[1] for r in self.db.execute("PRAGMA table_info(roleplay_channels)")}
        if "model_key" not in rpcols:
            self.db.execute("ALTER TABLE roleplay_channels ADD COLUMN model_key TEXT DEFAULT ''")
        if "created_by" not in rpcols:
            self.db.execute("ALTER TABLE roleplay_channels ADD COLUMN created_by INTEGER DEFAULT 0")
        vcols = {r[1] for r in self.db.execute("PRAGMA table_info(video_events)")}
        if vcols:
            if "kind" not in vcols:
                self.db.execute("ALTER TABLE video_events ADD COLUMN kind TEXT NOT NULL DEFAULT 'video'")
            if "model" not in vcols:
                self.db.execute("ALTER TABLE video_events ADD COLUMN model TEXT DEFAULT ''")
            if "seconds" not in vcols:
                self.db.execute("ALTER TABLE video_events ADD COLUMN seconds INTEGER DEFAULT 0")
        brcols = {r[1] for r in self.db.execute("PRAGMA table_info(bump_ranking_configs)")}
        if brcols:
            if "role_rules" not in brcols:
                self.db.execute("ALTER TABLE bump_ranking_configs ADD COLUMN role_rules TEXT DEFAULT '{}'")
            if "notice_message_id" not in brcols:
                self.db.execute("ALTER TABLE bump_ranking_configs ADD COLUMN notice_message_id INTEGER DEFAULT 0")
            if "notice_delete_at" not in brcols:
                self.db.execute("ALTER TABLE bump_ranking_configs ADD COLUMN notice_delete_at INTEGER DEFAULT 0")
        gmcols = {r[1] for r in self.db.execute("PRAGMA table_info(guild_media_access)")}
        if gmcols:
            if "updated_by" not in gmcols:
                self.db.execute("ALTER TABLE guild_media_access ADD COLUMN updated_by INTEGER NOT NULL DEFAULT 0")
            if "updated_at" not in gmcols:
                self.db.execute("ALTER TABLE guild_media_access ADD COLUMN updated_at INTEGER NOT NULL DEFAULT 0")
            if "note" not in gmcols:
                self.db.execute("ALTER TABLE guild_media_access ADD COLUMN note TEXT DEFAULT ''")
        cutoff_usage = int(time.time()) - 35 * 86400
        pruned_tokens = int(
            self.db.execute(
                "SELECT COALESCE(SUM(total_tokens), 0) FROM usage_events WHERE ts < ?",
                (cutoff_usage,),
            ).fetchone()[0]
        )
        if pruned_tokens > 0:
            row = self.db.execute(
                "SELECT value FROM flags WHERE key='lifetime_archived_tokens'"
            ).fetchone()
            archived = int(row["value"]) if row and str(row["value"]).isdigit() else 0
            self.db.execute(
                "INSERT INTO flags(key, value) VALUES('lifetime_archived_tokens', ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (str(archived + pruned_tokens),),
            )
        now_ts = int(time.time())
        self.db.execute("DELETE FROM reservations WHERE ts < ?", (now_ts - 600,))
        self.db.execute("DELETE FROM openrouter_inflight WHERE ts <= ?", (now_ts - 60,))
        self.db.execute("DELETE FROM usage_events WHERE ts < ?", (cutoff_usage,))
        self.db.execute("DELETE FROM search_events WHERE ts < ?", (now_ts - 86400,))
        self.db.execute("DELETE FROM image_events WHERE ts < ?", (now_ts - 35 * 86400,))
        self.db.execute("DELETE FROM video_events WHERE ts < ?", (now_ts - 35 * 86400,))
        self.db.execute("DELETE FROM audio_events WHERE ts < ?", (now_ts - 35 * 86400,))
        self.db.execute("DELETE FROM ai_messages WHERE ts < ?", (now_ts - 86400,))
        self.db.execute("DELETE FROM skyoe_frontier_events WHERE ts < ?", (now_ts - 172800,))
        self.db.execute("DELETE FROM agent_threads WHERE updated_at < ?", (now_ts - 7 * 86400,))
        self.db.execute("DELETE FROM chat_threads WHERE updated_at < ?", (now_ts - 7 * 86400,))
        self.db.execute("DELETE FROM agent_events WHERE ts < ?", (now_ts - 60 * 86400,))
        self.db.execute("DELETE FROM osint_cases WHERE updated_at < ?", (now_ts - 365 * 86400,))
        self.db.execute(
            "DELETE FROM osint_findings WHERE case_id NOT IN (SELECT id FROM osint_cases)"
        )
        cutoff_rank_day = time.strftime("%Y-%m-%d", time.gmtime(now_ts - 125 * 86400))
        self.db.execute("DELETE FROM ranking_daily WHERE day < ?", (cutoff_rank_day,))
        from .community import init_community_tables
        from .info_snipe import init_info_tables
        from .mod_audit import init_mod_tables

        init_info_tables(self.db)
        init_community_tables(self.db)
        init_mod_tables(self.db)

    def close(self):
        self.db.close()

    def touch_user(self, uid, name=None):
        name = " ".join(str(name or "").split())[:80] or None
        self.db.execute(
            "INSERT INTO users(user_id, allowed, created_at, display_name) VALUES(?, 0, ?, ?) "
            "ON CONFLICT(user_id) DO UPDATE SET display_name=COALESCE(excluded.display_name, display_name)",
            (int(uid), int(time.time()), name),
        )

    def mark_ai_user(self, uid) -> None:
        """Marca un usuario como usuario real de IA (sin contar usuarios pasivos de /ranking)."""
        self.db.execute(
            "INSERT INTO users(user_id, allowed, created_at, ai_used) VALUES(?, 0, ?, 1) "
            "ON CONFLICT(user_id) DO UPDATE SET ai_used=1",
            (int(uid), int(time.time())),
        )

    def ai_users_count(self) -> int:
        """Devuelve el total de usuarios reales que han usado alguna función de IA."""
        return int(self.db.execute("SELECT COUNT(*) FROM users WHERE ai_used=1").fetchone()[0])

    def find_user(self, term):
        term = str(term or "").strip()
        if not term:
            return None
        m = _USER_MENTION_RE.match(term)
        if m:
            term = m.group(1)
        if term.isdigit():
            row = self.db.execute("SELECT user_id FROM users WHERE user_id=?", (int(term),)).fetchone()
            return row["user_id"] if row else None
        stripped_wild = term.replace("%", "").replace("_", "").replace("\\", "").strip()
        if not stripped_wild:
            return None
        escaped = term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        row = self.db.execute(
            "SELECT user_id FROM users WHERE display_name LIKE ? ESCAPE '\\' ORDER BY user_id LIMIT 1",
            ("%" + escaped + "%",),
        ).fetchone()
        return row["user_id"] if row else None

    def display_name(self, uid):
        row = self.db.execute("SELECT display_name FROM users WHERE user_id=?", (uid,)).fetchone()
        return row["display_name"] if row else None

    def remember(self, uid, text, *, limit=40):
        text = " ".join(str(text).split())[:300]
        if not text:
            return
        self.db.execute(
            "INSERT INTO memories(user_id, text, ts) VALUES(?,?,?)", (uid, text, int(time.time()))
        )
        self.db.execute(
            "DELETE FROM memories WHERE user_id=? AND id NOT IN "
            "(SELECT id FROM memories WHERE user_id=? ORDER BY ts DESC, id DESC LIMIT ?)",
            (uid, uid, limit),
        )

    def memories(self, uid, limit=25):
        return [
            r[0]
            for r in self.db.execute(
                "SELECT text FROM memories WHERE user_id=? ORDER BY ts DESC, id DESC LIMIT ?", (uid, limit)
            )
        ]

    def deep_used(self, uid, *, hours=12):
        since = int(time.time()) - hours * 3600
        return self.db.execute(
            "SELECT COUNT(*) FROM deep_events WHERE user_id=? AND ts>?", (uid, since)
        ).fetchone()[0]

    def deep_month(self):
        g = time.gmtime()
        start = calendar.timegm((g.tm_year, g.tm_mon, 1, 0, 0, 0))
        return self.db.execute("SELECT COUNT(*) FROM deep_events WHERE ts>=?", (start,)).fetchone()[0]

    def deep_record(self, uid):
        self.db.execute("INSERT INTO deep_events(user_id, ts) VALUES(?,?)", (uid, int(time.time())))

    def forget(self, uid):
        self.db.execute("DELETE FROM memories WHERE user_id=?", (uid,))
        self.dm_clear(uid)

    def dm_state(self, uid) -> dict:
        """Estado del seguimiento de conversación privada (DM) para un usuario."""
        uid = int(uid)
        row = self.db.execute(
            "SELECT summary, summary_tokens, auto_compact, compactions, updated_at "
            "FROM dm_state WHERE user_id=?",
            (uid,),
        ).fetchone()
        agg = self.db.execute(
            "SELECT COUNT(*) AS cnt, COALESCE(SUM(tokens), 0) AS toks "
            "FROM dm_messages WHERE user_id=?",
            (uid,),
        ).fetchone()
        summary = (row["summary"] or "") if row else ""
        summary_tokens = int(row["summary_tokens"] or 0) if row else 0
        if summary and not summary_tokens:
            summary_tokens = estimate_tokens(summary)
        msg_count = int(agg["cnt"] or 0)
        msg_tokens = int(agg["toks"] or 0)
        return {
            "summary": summary,
            "summary_tokens": summary_tokens,
            "auto_compact": bool(row["auto_compact"]) if row is not None else True,
            "compactions": int(row["compactions"] or 0) if row else 0,
            "message_count": msg_count,
            "message_tokens": msg_tokens,
            "total_tokens": summary_tokens + msg_tokens,
            "updated_at": int(row["updated_at"] or 0) if row else 0,
        }

    def set_dm_auto_compact(self, uid, enabled: bool) -> bool:
        """Activa o desactiva la compactación automática del historial DM."""
        uid = int(uid)
        flag = 1 if enabled else 0
        self.db.execute(
            "INSERT INTO dm_state(user_id, auto_compact, updated_at) VALUES(?,?,?) "
            "ON CONFLICT(user_id) DO UPDATE SET auto_compact=excluded.auto_compact, updated_at=excluded.updated_at",
            (uid, flag, int(time.time())),
        )
        return bool(flag)

    def dm_append(self, uid, role: str, content: str, *, tokens: int | None = None) -> int:
        """Guarda un mensaje del chat privado (DM) para dar continuidad al contexto."""
        uid = int(uid)
        role = "assistant" if role == "assistant" else "user"
        text = str(content or "").strip()
        if not text:
            return 0
        toks = int(tokens) if tokens is not None else estimate_tokens(text)
        now = int(time.time())
        cur = self.db.execute(
            "INSERT INTO dm_messages(user_id, role, content, tokens, ts) VALUES(?,?,?,?,?)",
            (uid, role, text, max(1, toks), now),
        )
        self.db.execute(
            "INSERT INTO dm_state(user_id, updated_at) VALUES(?,?) "
            "ON CONFLICT(user_id) DO UPDATE SET updated_at=excluded.updated_at",
            (uid, now),
        )
        return int(cur.lastrowid)

    def dm_messages(self, uid) -> list[dict]:
        """Devuelve el historial activo (no compactado) del DM en orden cronológico."""
        rows = self.db.execute(
            "SELECT id, role, content, tokens, ts FROM dm_messages WHERE user_id=? ORDER BY id ASC",
            (int(uid),),
        ).fetchall()
        return [
            {
                "id": int(r["id"]),
                "role": r["role"],
                "content": r["content"],
                "tokens": int(r["tokens"] or estimate_tokens(r["content"])),
                "ts": int(r["ts"]),
            }
            for r in rows
        ]

    def dm_apply_compaction(self, uid, new_summary: str, *, delete_up_to_id: int) -> None:
        """Guarda el resumen compactado del DM y borra los mensajes ya resumidos."""
        uid = int(uid)
        summary = str(new_summary or "").strip()[:12000]
        summary_tokens = estimate_tokens(summary) if summary else 0
        now = int(time.time())
        self.db.execute("BEGIN IMMEDIATE")
        try:
            self.db.execute(
                "INSERT INTO dm_state(user_id, summary, summary_tokens, auto_compact, compactions, updated_at) "
                "VALUES(?,?,?,1,1,?) "
                "ON CONFLICT(user_id) DO UPDATE SET "
                "summary=excluded.summary, summary_tokens=excluded.summary_tokens, "
                "compactions=dm_state.compactions + 1, updated_at=excluded.updated_at",
                (uid, summary, summary_tokens, now),
            )
            if delete_up_to_id:
                self.db.execute(
                    "DELETE FROM dm_messages WHERE user_id=? AND id<=?",
                    (uid, int(delete_up_to_id)),
                )
            self.db.execute("COMMIT")
        except BaseException:
            if self.db.in_transaction:
                self.db.execute("ROLLBACK")
            raise

    def dm_clear(self, uid) -> None:
        """Limpia el historial y el resumen compactado del DM (mantiene la preferencia auto_compact)."""
        uid = int(uid)
        self.db.execute("DELETE FROM dm_messages WHERE user_id=?", (uid,))
        self.db.execute(
            "UPDATE dm_state SET summary='', summary_tokens=0, updated_at=? WHERE user_id=?",
            (int(time.time()), uid),
        )

    def style(self, uid, *, max_age=21600):
        row = self.db.execute(
            "SELECT block, updated_at FROM style_cache WHERE user_id=?", (uid,)
        ).fetchone()
        if row and time.time() - row["updated_at"] < max_age:
            return row["block"]
        return None

    def save_style(self, uid, block):
        self.db.execute(
            "INSERT INTO style_cache(user_id, block, updated_at) VALUES(?,?,?) "
            "ON CONFLICT(user_id) DO UPDATE SET block=excluded.block, updated_at=excluded.updated_at",
            (uid, block, int(time.time())),
        )

    def user(self, uid):
        r = self.db.execute("SELECT * FROM users WHERE user_id=?", (uid,)).fetchone()
        return (
            dict(r)
            if r
            else {
                "user_id": uid,
                "allowed": 0,
                "model_id": None,
                "premium": 0,
                "tier": "freemium",
                "quota_override": None,
                "tone": None,
                "custom_tone": None,
                "quota_reset_id": 0,
                "banned": 0,
                "ban_reason": None,
                "abliterated_banned": 0,
                "abliterated_ban_reason": None,
                "image_blocked": 0,
                "image_block_reason": None,
                "stream_enabled": 1,
            }
        )

    def authorized(self, uid):
        try:
            u = int(uid or 0)
        except (TypeError, ValueError):
            return False
        return u == self.owner or u in self.admins or bool(self.user(u)["allowed"])

    def allow(self, uid, allowed):
        self.db.execute(
            "INSERT INTO users(user_id,allowed,created_at) VALUES(?,?,?) "
            "ON CONFLICT(user_id) DO UPDATE SET allowed=excluded.allowed",
            (uid, int(allowed), int(time.time())),
        )

    def set_user(self, uid, **fields):
        from .config import normalize_tier

        if not fields.keys() <= {
            "model_id",
            "premium",
            "tier",
            "quota_override",
            "tone",
            "custom_tone",
            "banned",
            "ban_reason",
            "abliterated_banned",
            "abliterated_ban_reason",
            "image_blocked",
            "image_block_reason",
            "stream_enabled",
        }:
            raise ValueError("Invalid field")
        uid = int(uid)
        if "tier" in fields:
            clean_tier = normalize_tier(fields["tier"])
            fields["tier"] = clean_tier
            fields["premium"] = 1 if clean_tier in ("premium", "ultra") else 0
        elif "premium" in fields:
            cur_tier = normalize_tier(self.user(uid).get("tier"))
            if bool(fields["premium"]):
                fields["premium"] = 1
                if cur_tier not in ("premium", "ultra"):
                    fields["tier"] = "premium"
            else:
                fields["premium"] = 0
                if cur_tier in ("premium", "ultra"):
                    fields["tier"] = "freemium"
        self.db.execute(
            "INSERT OR IGNORE INTO users(user_id,allowed,created_at) VALUES(?,0,?)", (uid, int(time.time()))
        )
        for k, v in fields.items():
            self.db.execute(f"UPDATE users SET {k}=? WHERE user_id=?", (v, uid))

    def is_premium_user(self, uid):
        uid = int(uid or 0)
        return uid in self.admins or uid in self.premium_ids or self.user_tier(uid) in ("premium", "ultra")

    def stream_enabled(self, uid) -> bool:
        """Preferencia de streaming en tiempo real (activada por defecto en [PREMIUM])."""
        row = self.db.execute(
            "SELECT stream_enabled FROM users WHERE user_id=?", (int(uid),)
        ).fetchone()
        if row is None or row["stream_enabled"] is None:
            return True
        return bool(row["stream_enabled"])

    def set_stream_enabled(self, uid, enabled: bool) -> bool:
        val = 1 if enabled else 0
        self.db.execute(
            "INSERT INTO users(user_id, allowed, created_at, stream_enabled) VALUES(?, 0, ?, ?) "
            "ON CONFLICT(user_id) DO UPDATE SET stream_enabled=excluded.stream_enabled",
            (int(uid), int(time.time()), val),
        )
        return bool(val)

    def clear_quota(self, uid) -> dict:
        """Limpia la ventana de cuota de tokens y mensajes de un usuario sin borrar historial contable."""
        uid = int(uid)
        before = self.profile(uid)
        row = self.db.execute(
            "SELECT COALESCE(MAX(id), 0) FROM usage_events WHERE user_id=?", (uid,)
        ).fetchone()
        max_id = int(row[0] or 0)
        self.db.execute(
            "INSERT INTO users(user_id, allowed, created_at, quota_reset_id) VALUES(?, 0, ?, ?) "
            "ON CONFLICT(user_id) DO UPDATE SET quota_reset_id=excluded.quota_reset_id",
            (uid, int(time.time()), max_id),
        )
        return before

    def profile(self, uid, *, now=None, quota=None, hours=None, model=None, models=None):
        now = int(time.time()) if now is None else now
        window = (hours or self.window // 3600) * 3600
        u = self.user(uid)
        reset_id = int(u.get("quota_reset_id") or 0)
        events = self.db.execute(
            "SELECT ts,total_tokens,kind,model FROM usage_events WHERE user_id=? AND ts>? AND id>? "
            "ORDER BY ts,id",
            (uid, now - window, reset_id),
        ).fetchall()
        quota = u["quota_override"] or quota or self.quota
        token_limit = self.premium_token_quota if self.is_premium_user(uid) else self.token_quota
        used = sum(e["total_tokens"] for e in events)
        scope = tuple(models) if models else ((model,) if model else ())
        counted = [
            e for e in events
            if e["kind"] not in SKIP_KINDS and (not scope or e["model"] in scope)
        ]
        requests = len(counted)
        reset = counted[requests - quota]["ts"] + window if requests >= quota else None
        token_reset = events[0]["ts"] + window if events else now + window
        searches = self.db.execute(
            "SELECT COUNT(*) FROM search_events WHERE user_id=? AND ts>?", (uid, now - window)
        ).fetchone()[0]
        return {
            "used": used,
            "token_limit": token_limit,
            "token_left": max(0, token_limit - used) if token_limit else None,
            "token_reset_at": token_reset,
            "quota": quota,
            "remaining": max(0, quota - requests),
            "reset_at": reset,
            "requests": requests,
            "searches": searches,
            "exempt": uid in self.admins,
        }

    def month_start(self):
        t = time.gmtime()
        return calendar.timegm((t.tm_year, t.tm_mon, 1, 0, 0, 0))

    def month_spend(self):
        now = int(time.time())
        self.db.execute("DELETE FROM reservations WHERE ts < ?", (now - 600,))
        start = self.month_start()
        spent = self.db.execute(
            "SELECT COALESCE(SUM(cost_nano),0) FROM usage_events WHERE ts>=?", (start,)
        ).fetchone()[0]
        pending = self.db.execute(
            "SELECT COALESCE(SUM(cost_nano),0) FROM reservations WHERE ts>=?", (start,)
        ).fetchone()[0]
        return Decimal(spent + pending) / NANO

    def reserve(
        self, uid, cost, *, quota=None, hours=None, tokens=0, model=None, models=None, kind="ask"
    ):
        self.db.execute("BEGIN IMMEDIATE")
        try:
            p = self.profile(uid, quota=quota, hours=hours, model=model, models=models)
            window_h = hours or (self.window // 3600)
            if kind not in SKIP_KINDS and not p["exempt"] and p["remaining"] <= 0:
                raise Denied(
                    f"Cuota agotada ({p['quota']}/{p['quota']} mensajes en {window_h} h). "
                    f"Podrás volver a usarlo <t:{p['reset_at']}:R> (<t:{p['reset_at']}:t>)."
                )
            if not p["exempt"] and p["token_limit"] and p["used"] + tokens > p["token_limit"]:
                raise Denied(
                    f"Límite de tokens agotado ({p['token_limit']:,} tokens en {window_h} h). "
                    f"Se libera <t:{p['token_reset_at']}:R> (<t:{p['token_reset_at']}:t>)."
                )
            n = nano(cost)
            if n and self.db.execute("SELECT 1 FROM flags WHERE key='billing_blocked'").fetchone():
                raise Denied(
                    "Llamadas de pago bloqueadas por discrepancia de facturación; contacta al dueño."
                )
            if n and nano(self.month_spend()) + n > self.budget:
                raise Denied("Presupuesto mensual insuficiente. Espera al próximo mes o contacta al dueño.")
            rid = uuid.uuid4().hex
            self.db.execute("INSERT INTO reservations VALUES(?,?,?)", (rid, int(time.time()), n))
            self.db.execute("COMMIT")
            return rid
        except BaseException:
            if self.db.in_transaction:
                self.db.execute("ROLLBACK")
            raise

    def record(self, uid, model, prompt, completion, total, cost, *, ts=None, kind="ask"):
        self.db.execute(
            "INSERT INTO usage_events(user_id,ts,model,prompt_tokens,completion_tokens,"
            "total_tokens,cost_nano,kind) VALUES(?,?,?,?,?,?,?,?)",
            (uid, int(time.time()) if ts is None else ts, model, prompt, completion, total, nano(cost), kind),
        )
        self.mark_ai_user(uid)

    def settle(self, rid, uid, model, usage, *, kind="ask", free=False):
        self.db.execute("BEGIN IMMEDIATE")
        try:
            row = self.db.execute("SELECT cost_nano FROM reservations WHERE id=?", (rid,)).fetchone()
            if row is None:
                raise ValueError("Unknown reservation")
            estimate = Decimal(row[0]) / NANO
            u = usage or {}
            actual = (
                Decimal(str(u["cost"])) if u.get("cost") is not None else (Decimal(0) if free else estimate)
            )
            if not actual.is_finite() or actual < 0:
                actual = estimate
            if nano(actual) > row[0]:
                self.db.execute("INSERT OR REPLACE INTO flags VALUES('billing_blocked','1')")
            self.record(
                uid,
                model,
                int(u.get("prompt_tokens", 0)),
                int(u.get("completion_tokens", 0)),
                int(u.get("total_tokens", 0)),
                actual,
                kind=kind,
            )
            self.db.execute("DELETE FROM reservations WHERE id=?", (rid,))
            self.db.execute("COMMIT")
        except BaseException:
            if self.db.in_transaction:
                self.db.execute("ROLLBACK")
            raise

    def release(self, rid):
        self.db.execute("DELETE FROM reservations WHERE id=?", (rid,))

    def take_search(self, uid):
        now = int(time.time())
        if int(uid or 0) not in self.admins:
            limit = self.searches * 5 if self.is_premium_user(uid) else self.searches
            n = self.db.execute(
                "SELECT COUNT(*) FROM search_events WHERE user_id=? AND ts>?", (uid, now - 3600)
            ).fetchone()[0]
            if n >= limit:
                raise Denied("Límite de búsquedas por hora alcanzado; responderé sin buscar.")
        self.db.execute("INSERT INTO search_events VALUES(?,?)", (uid, now))

    def image_profile(self, uid, *, quota=10, hours=5, now=None):
        now = int(time.time()) if now is None else now
        window = max(1, int(hours)) * 3600
        rows = self.db.execute(
            "SELECT ts FROM image_events WHERE user_id=? AND ts>? ORDER BY ts,id",
            (uid, now - window),
        ).fetchall()
        requests = len(rows)
        reset = rows[requests - quota]["ts"] + window if quota and requests >= quota else None
        g = time.gmtime(now)
        today_start = calendar.timegm((g.tm_year, g.tm_mon, g.tm_mday, 0, 0, 0))
        today = self.db.execute(
            "SELECT COUNT(*) FROM image_events WHERE ts>=?", (today_start,)
        ).fetchone()[0]
        minute = self.db.execute(
            "SELECT COUNT(*) FROM image_events WHERE ts>?", (now - 60,)
        ).fetchone()[0]
        return {
            "requests": requests,
            "quota": quota,
            "remaining": max(0, quota - requests),
            "reset_at": reset,
            "today": today,
            "minute": minute,
            "exempt": uid in self.admins,
        }

    def image_check(self, uid, *, quota=10, hours=5, daily=10000, rpm=40):
        now = int(time.time())
        profile = self.image_profile(uid, quota=quota, hours=hours, now=now)
        if profile["minute"] >= rpm:
            raise Denied(
                f"NVIDIA permite {rpm} peticiones por minuto y ahora mismo está saturado. "
                "Espera unos segundos."
            )
        if profile["today"] >= daily:
            raise Denied(
                f"Límite diario de NVIDIA alcanzado ({daily:,} imágenes). Se reinicia a medianoche UTC."
            )
        if not profile["exempt"] and profile["requests"] >= quota:
            raise Denied(
                f"Cuota de imágenes agotada; se libera <t:{profile['reset_at']}:R>. "
                "La generación y la edición comparten cuota."
            )
        return profile

    def image_record(self, uid, kind="generate", *, guild_id=None):
        self.db.execute(
            "INSERT INTO image_events(user_id, ts, kind) VALUES(?,?,?)",
            (uid, int(time.time()), str(kind)[:20]),
        )
        if guild_id:
            self.guild_record_image(guild_id, commit=False)
        self.mark_ai_user(uid)

    def video_profile(self, uid, *, kind="video", quota=1, hours=48, now=None):
        now = int(time.time()) if now is None else int(now)
        window = max(1, int(hours)) * 3600
        clean_kind = "animate" if str(kind or "").lower() == "animate" else "video"
        rows = self.db.execute(
            "SELECT ts FROM video_events WHERE user_id=? AND kind=? AND ts>? ORDER BY ts, id",
            (int(uid), clean_kind, now - window),
        ).fetchall()
        requests = len(rows)
        reset = rows[requests - quota]["ts"] + window if quota and requests >= quota else None
        g = time.gmtime(now)
        today_start = calendar.timegm((g.tm_year, g.tm_mon, g.tm_mday, 0, 0, 0))
        today = self.db.execute(
            "SELECT COUNT(*) FROM video_events WHERE kind=? AND ts>=?",
            (clean_kind, today_start),
        ).fetchone()[0]
        return {
            "kind": clean_kind,
            "requests": requests,
            "quota": quota,
            "remaining": max(0, quota - requests),
            "reset_at": reset,
            "today": int(today or 0),
            "exempt": int(uid) in self.admins,
        }

    def video_check(self, uid, *, kind="video", quota=1, hours=48, daily=25):
        now = int(time.time())
        profile = self.video_profile(uid, kind=kind, quota=quota, hours=hours, now=now)
        label = "GIFs animados" if profile["kind"] == "animate" else "vídeos con IA"
        if not profile["exempt"] and profile["today"] >= daily:
            raise Denied(
                f"Límite diario global de {label} alcanzado ({daily}/día). Se reinicia a medianoche UTC."
            )
        if not profile["exempt"] and profile["requests"] >= quota:
            raise Denied(
                f"Cuota de {label} agotada ({quota}/{quota}); se libera <t:{profile['reset_at']}:R>."
            )
        return profile

    def video_record(self, uid, *, kind="video", model="", seconds=0):
        clean_kind = "animate" if str(kind or "").lower() == "animate" else "video"
        self.db.execute(
            "INSERT INTO video_events(user_id, ts, kind, model, seconds) VALUES(?,?,?,?,?)",
            (int(uid), int(time.time()), clean_kind, str(model or "")[:80], max(0, int(seconds or 0))),
        )
        self.mark_ai_user(uid)

    def audio_profile(self, uid, *, quota=8, hours=5, now=None):
        now = int(time.time()) if now is None else int(now)
        window = max(1, int(hours)) * 3600
        rows = self.db.execute(
            "SELECT ts, seconds FROM audio_events WHERE user_id=? AND ts>? ORDER BY ts, id",
            (int(uid), now - window),
        ).fetchall()
        requests = len(rows)
        reset = rows[requests - quota]["ts"] + window if quota and requests >= quota else None
        g = time.gmtime(now)
        today_start = calendar.timegm((g.tm_year, g.tm_mon, g.tm_mday, 0, 0, 0))
        today_row = self.db.execute(
            "SELECT COUNT(*) AS n, COALESCE(SUM(CASE WHEN seconds < 10 THEN 10 ELSE seconds END), 0) AS sec "
            "FROM audio_events WHERE ts>=?",
            (today_start,),
        ).fetchone()
        minute = self.db.execute(
            "SELECT COUNT(*) FROM audio_events WHERE ts>?", (now - 60,)
        ).fetchone()[0]
        return {
            "requests": requests,
            "quota": quota,
            "remaining": max(0, quota - requests),
            "reset_at": reset,
            "today": int(today_row["n"] or 0),
            "today_seconds": float(today_row["sec"] or 0.0),
            "minute": int(minute or 0),
            "exempt": int(uid) in self.admins,
        }

    def audio_check(self, uid, *, quota=8, hours=5, daily_requests=1800, daily_seconds=26000, rpm=18):
        now = int(time.time())
        profile = self.audio_profile(uid, quota=quota, hours=hours, now=now)
        if profile["minute"] >= rpm:
            raise Denied(
                f"El servicio de transcripción de audio está saturado ({rpm} req/min globales). "
                "Espera unos segundos e inténtalo de nuevo."
            )
        if profile["today"] >= daily_requests or profile["today_seconds"] >= daily_seconds:
            raise Denied(
                "Límite diario global de transcripción de audio alcanzado. Se reinicia a medianoche UTC."
            )
        if not profile["exempt"] and profile["requests"] >= quota:
            raise Denied(
                f"Cuota de notas de voz agotada ({quota}/{quota} audios en {hours} h). "
                f"Se libera <t:{profile['reset_at']}:R> (<t:{profile['reset_at']}:t>)."
            )
        return profile

    def audio_record(self, uid, seconds: float = 0.0, provider: str = "groq"):
        self.db.execute(
            "INSERT INTO audio_events(user_id, ts, seconds, provider) VALUES(?,?,?,?)",
            (int(uid), int(time.time()), max(0.0, float(seconds or 0.0)), str(provider or "groq")[:30]),
        )
        self.mark_ai_user(uid)

    def voice_live_profile(self, uid, *, bucket="all", quota_minutes=5, hours=168, now=None):
        """Estado de cuota semanal unificada de llamadas (`/voz`) en minutos (`bucket='all'` suma todos los motores)."""
        now = int(time.time()) if now is None else int(now)
        clean_bucket = str(bucket or "all").strip().lower()
        window = max(1, int(hours)) * 3600
        limit_seconds = max(0, int(quota_minutes)) * 60
        if clean_bucket in ("eco", "standard", "grok"):
            rows = self.db.execute(
                "SELECT ts, seconds FROM voice_live_events "
                "WHERE user_id=? AND bucket=? AND byok=0 AND ts>? ORDER BY ts, id",
                (int(uid), clean_bucket, now - window),
            ).fetchall()
        else:
            clean_bucket = "all"
            rows = self.db.execute(
                "SELECT ts, seconds FROM voice_live_events "
                "WHERE user_id=? AND byok=0 AND ts>? ORDER BY ts, id",
                (int(uid), now - window),
            ).fetchall()
        used_seconds = sum(max(0, int(r["seconds"] or 0)) for r in rows)
        remaining_seconds = max(0, limit_seconds - used_seconds)
        reset_at = None
        if limit_seconds > 0 and used_seconds >= limit_seconds and rows:
            acc = used_seconds
            for r in rows:
                acc -= max(0, int(r["seconds"] or 0))
                if acc < limit_seconds:
                    reset_at = int(r["ts"]) + window
                    break
        g = time.gmtime(now)
        today_start = calendar.timegm((g.tm_year, g.tm_mon, g.tm_mday, 0, 0, 0))
        today_row = self.db.execute(
            "SELECT COALESCE(SUM(seconds), 0) AS sec FROM voice_live_events WHERE byok=0 AND ts>=?",
            (today_start,),
        ).fetchone()
        today_seconds = int(today_row["sec"] or 0) if today_row else 0
        exempt = int(uid) == int(self.owner) or int(uid) in self.admins
        return {
            "bucket": clean_bucket,
            "used_seconds": used_seconds,
            "limit_seconds": limit_seconds,
            "remaining_seconds": remaining_seconds,
            "used_minutes": round(used_seconds / 60.0, 1),
            "limit_minutes": int(quota_minutes),
            "remaining_minutes": round(remaining_seconds / 60.0, 1),
            "today_seconds": today_seconds,
            "reset_at": reset_at,
            "exempt": exempt,
        }

    def voice_live_check(
        self,
        uid,
        *,
        bucket="all",
        quota_minutes=5,
        hours=168,
        daily_minutes=120,
        engine_bucket: str | None = None,
        engine_allowed: bool = True,
        engine_label: str = "",
    ):
        """Valida acceso al motor y cuota unificada semanal de llamadas (`/voz`); lanza `Denied` si no."""
        now = int(time.time())
        prof = self.voice_live_profile(
            uid, bucket=bucket, quota_minutes=quota_minutes, hours=hours, now=now
        )
        if prof["exempt"]:
            return prof
        eb = str(engine_bucket or bucket or "eco").strip().lower()
        labels = {
            "eco": "Qwen3.8 Omni (Eco)",
            "standard": "Meta Muse / Gemini 4 Live",
            "grok": "Grok Voice",
        }
        lbl = engine_label or labels.get(eb, "este motor")
        if not engine_allowed or prof["limit_seconds"] <= 0:
            req_tier = (
                "`[ULTRA]`"
                if eb == "grok"
                else "`[BASIC]` / `[PRO]` / `[PREMIUM]` / `[MAX]` / `[ULTRA]`"
            )
            raise Denied(
                f"El motor **{lbl}** requiere rango {req_tier} (o tu propia clave de OpenRouter en `/byok`)."
            )
        if daily_minutes > 0 and prof["today_seconds"] >= int(daily_minutes) * 60:
            raise Denied(
                f"Límite diario global de llamadas de voz alcanzado ({daily_minutes} min/día). "
                "Se reinicia a medianoche UTC (o usa `/byok` con tu clave OpenRouter)."
            )
        if prof["remaining_seconds"] < 15:
            when = f" Se libera <t:{prof['reset_at']}:R>." if prof["reset_at"] else ""
            raise Denied(
                f"Cuota semanal de **Llamadas** agotada ({prof['limit_minutes']} min/sem).{when}"
            )
        return prof

    def voice_live_record(
        self,
        uid,
        *,
        guild_id: int = 0,
        bucket: str = "eco",
        model: str = "",
        seconds: int = 0,
        byok: bool = False,
    ) -> None:
        sec = max(0, int(seconds or 0))
        if sec <= 0:
            return
        clean_bucket = str(bucket or "eco").strip().lower()
        if clean_bucket not in ("eco", "standard", "grok"):
            clean_bucket = "eco"
        self.db.execute(
            "INSERT INTO voice_live_events(user_id, guild_id, ts, bucket, model, seconds, byok) "
            "VALUES(?,?,?,?,?,?,?)",
            (
                int(uid),
                int(guild_id or 0),
                int(time.time()),
                clean_bucket,
                str(model or "")[:80],
                sec,
                1 if byok else 0,
            ),
        )
        self.db.commit()
        self.mark_ai_user(uid)

    # ------------------------------------------------------------------
    # Mimic / GenAI inteligente (`/mimic`) — aprendizaje por servidor
    # ------------------------------------------------------------------

    def mimic_config(self, guild_id: int) -> dict:
        row = self.db.execute(
            "SELECT autogen, interval_msgs, random_interval, mention_users, auto_memes, meme_chance, "
            "webhook_url, mod_pii, mod_nsfw, updated_at "
            "FROM mimic_settings WHERE guild_id=?",
            (int(guild_id),),
        ).fetchone()
        if not row:
            return {
                "guild_id": int(guild_id),
                "autogen": False,
                "interval_msgs": 20,
                "random_interval": False,
                "mention_users": False,
                "auto_memes": False,
                "meme_chance": 10,
                "webhook_url": "",
                "mod_pii": True,
                "mod_nsfw": True,
                "updated_at": 0,
            }
        raw_chance = row["meme_chance"]
        chance = 10 if raw_chance is None else max(0, min(50, int(raw_chance)))
        return {
            "guild_id": int(guild_id),
            "autogen": bool(row["autogen"]),
            "interval_msgs": max(5, min(200, int(row["interval_msgs"] or 20))),
            "random_interval": bool(row["random_interval"]),
            "mention_users": bool(row["mention_users"]),
            "auto_memes": bool(row["auto_memes"]),
            "meme_chance": chance,
            "webhook_url": str(row["webhook_url"] or "").strip(),
            "mod_pii": True if row["mod_pii"] is None else bool(row["mod_pii"]),
            "mod_nsfw": True if row["mod_nsfw"] is None else bool(row["mod_nsfw"]),
            "updated_at": int(row["updated_at"] or 0),
        }

    def mimic_set_config(
        self,
        guild_id: int,
        *,
        autogen: bool | None = None,
        interval_msgs: int | None = None,
        random_interval: bool | None = None,
        mention_users: bool | None = None,
        auto_memes: bool | None = None,
        meme_chance: int | None = None,
        webhook_url: str | None = None,
        mod_pii: bool | None = None,
        mod_nsfw: bool | None = None,
    ) -> dict:
        cur = self.mimic_config(guild_id)
        if autogen is not None:
            cur["autogen"] = bool(autogen)
        if interval_msgs is not None:
            cur["interval_msgs"] = max(5, min(200, int(interval_msgs)))
        if random_interval is not None:
            cur["random_interval"] = bool(random_interval)
        if mention_users is not None:
            cur["mention_users"] = bool(mention_users)
        if meme_chance is not None:
            cur["meme_chance"] = max(0, min(50, int(meme_chance)))
            if auto_memes is None:
                cur["auto_memes"] = cur["meme_chance"] > 0
        if auto_memes is not None:
            cur["auto_memes"] = bool(auto_memes)
            if cur["auto_memes"] and cur["meme_chance"] <= 0:
                cur["meme_chance"] = 10
        if webhook_url is not None:
            cur["webhook_url"] = str(webhook_url).strip()[:300]
        if mod_pii is not None:
            cur["mod_pii"] = bool(mod_pii)
        if mod_nsfw is not None:
            cur["mod_nsfw"] = bool(mod_nsfw)
        now = int(time.time())
        cur["updated_at"] = now
        self.db.execute(
            "INSERT INTO mimic_settings(guild_id, autogen, interval_msgs, random_interval, mention_users, "
            "auto_memes, meme_chance, webhook_url, mod_pii, mod_nsfw, updated_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(guild_id) DO UPDATE SET "
            "autogen=excluded.autogen, interval_msgs=excluded.interval_msgs, "
            "random_interval=excluded.random_interval, mention_users=excluded.mention_users, "
            "auto_memes=excluded.auto_memes, meme_chance=excluded.meme_chance, "
            "webhook_url=excluded.webhook_url, mod_pii=excluded.mod_pii, "
            "mod_nsfw=excluded.mod_nsfw, updated_at=excluded.updated_at",
            (
                int(guild_id),
                1 if cur["autogen"] else 0,
                int(cur["interval_msgs"]),
                1 if cur["random_interval"] else 0,
                1 if cur["mention_users"] else 0,
                1 if cur["auto_memes"] else 0,
                int(cur["meme_chance"]),
                cur["webhook_url"],
                1 if cur["mod_pii"] else 0,
                1 if cur["mod_nsfw"] else 0,
                now,
            ),
        )
        self.db.commit()
        return cur

    # ------------------------------------------------------------------
    # Webhooks de servidor (`/webhook create`, `/webhook list`, `/webhook delete`)
    # ------------------------------------------------------------------

    def guild_webhook_save(
        self,
        guild_id: int,
        channel_id: int,
        webhook_id: int,
        webhook_token: str,
        name: str,
        *,
        avatar_url: str = "",
        created_by: int = 0,
    ) -> dict:
        now = int(time.time())
        self.db.execute(
            "INSERT OR REPLACE INTO guild_webhooks"
            "(guild_id, channel_id, webhook_id, webhook_token, name, avatar_url, created_by, created_at) "
            "VALUES(?,?,?,?,?,?,?,?)",
            (
                int(guild_id),
                int(channel_id),
                int(webhook_id),
                str(webhook_token or "").strip()[:200],
                str(name or "Webhook").strip()[:80],
                str(avatar_url or "").strip()[:400],
                int(created_by or 0),
                now,
            ),
        )
        self.db.commit()
        return {
            "guild_id": int(guild_id),
            "channel_id": int(channel_id),
            "webhook_id": int(webhook_id),
            "webhook_token": str(webhook_token or "").strip(),
            "name": str(name or "Webhook").strip()[:80],
            "avatar_url": str(avatar_url or "").strip()[:400],
            "created_by": int(created_by or 0),
            "created_at": now,
        }

    def guild_webhooks_list(self, guild_id: int, *, limit: int = 25) -> list[dict]:
        rows = self.db.execute(
            "SELECT guild_id, channel_id, webhook_id, webhook_token, name, avatar_url, created_by, created_at "
            "FROM guild_webhooks WHERE guild_id=? ORDER BY created_at DESC LIMIT ?",
            (int(guild_id), max(1, int(limit))),
        ).fetchall()
        return [dict(r) for r in rows]

    def guild_webhook_get(self, guild_id: int, webhook_id: int) -> dict | None:
        row = self.db.execute(
            "SELECT guild_id, channel_id, webhook_id, webhook_token, name, avatar_url, created_by, created_at "
            "FROM guild_webhooks WHERE guild_id=? AND webhook_id=?",
            (int(guild_id), int(webhook_id)),
        ).fetchone()
        return dict(row) if row else None

    def guild_webhook_delete(self, guild_id: int, webhook_id: int) -> bool:
        cur = self.db.execute(
            "DELETE FROM guild_webhooks WHERE guild_id=? AND webhook_id=?",
            (int(guild_id), int(webhook_id)),
        )
        self.db.commit()
        return cur.rowcount > 0

    def mimic_channels(self, guild_id: int) -> list[int]:
        rows = self.db.execute(
            "SELECT channel_id FROM mimic_channels WHERE guild_id=? ORDER BY added_at ASC",
            (int(guild_id),),
        ).fetchall()
        return [int(r["channel_id"]) for r in rows]

    def mimic_add_channel(
        self,
        guild_id: int,
        channel_id: int,
        *,
        webhook_url: str | None = None,
    ) -> list[int]:
        if webhook_url is None:
            self.db.execute(
                "INSERT OR IGNORE INTO mimic_channels(guild_id, channel_id, added_at, webhook_url) VALUES(?,?,?,'')",
                (int(guild_id), int(channel_id), int(time.time())),
            )
        else:
            self.db.execute(
                "INSERT INTO mimic_channels(guild_id, channel_id, added_at, webhook_url) VALUES(?,?,?,?) "
                "ON CONFLICT(guild_id, channel_id) DO UPDATE SET webhook_url=excluded.webhook_url",
                (int(guild_id), int(channel_id), int(time.time()), str(webhook_url or "").strip()),
            )
        self.db.commit()
        return self.mimic_channels(guild_id)

    def mimic_channel_webhooks(self, guild_id: int) -> dict[int, str]:
        rows = self.db.execute(
            "SELECT channel_id, webhook_url FROM mimic_channels WHERE guild_id=?",
            (int(guild_id),),
        ).fetchall()
        out: dict[int, str] = {}
        for r in rows:
            url = str(r["webhook_url"] or "").strip()
            if url:
                out[int(r["channel_id"])] = url
        return out

    def mimic_get_channel_webhook(self, guild_id: int, channel_id: int) -> str:
        row = self.db.execute(
            "SELECT webhook_url FROM mimic_channels WHERE guild_id=? AND channel_id=?",
            (int(guild_id), int(channel_id)),
        ).fetchone()
        return str((row["webhook_url"] if row else "") or "").strip()

    def mimic_set_channel_webhook(self, guild_id: int, channel_id: int, webhook_url: str) -> None:
        self.db.execute(
            "UPDATE mimic_channels SET webhook_url=? WHERE guild_id=? AND channel_id=?",
            (str(webhook_url or "").strip(), int(guild_id), int(channel_id)),
        )
        self.db.commit()

    def mimic_remove_channel(self, guild_id: int, channel_id: int) -> list[int]:
        self.db.execute(
            "DELETE FROM mimic_channels WHERE guild_id=? AND channel_id=?",
            (int(guild_id), int(channel_id)),
        )
        self.db.commit()
        return self.mimic_channels(guild_id)

    def mimic_filters(self, guild_id: int) -> list[str]:
        rows = self.db.execute(
            "SELECT word FROM mimic_filters WHERE guild_id=? ORDER BY word ASC",
            (int(guild_id),),
        ).fetchall()
        return [str(r["word"]) for r in rows]

    def mimic_add_filter(self, guild_id: int, word: str) -> list[str]:
        w = " ".join(str(word or "").strip().casefold().split())[:160]
        if w:
            self.db.execute(
                "INSERT OR IGNORE INTO mimic_filters(guild_id, word, added_at) VALUES(?,?,?)",
                (int(guild_id), w, int(time.time())),
            )
            self.db.commit()
        return self.mimic_filters(guild_id)

    def mimic_remove_filter(self, guild_id: int, word: str) -> list[str]:
        w = " ".join(str(word or "").strip().casefold().split())[:160]
        if w:
            self.db.execute(
                "DELETE FROM mimic_filters WHERE guild_id=? AND word=?",
                (int(guild_id), w),
            )
            self.db.commit()
        return self.mimic_filters(guild_id)

    def mimic_clear_filters(self, guild_id: int) -> int:
        cur = self.db.execute("DELETE FROM mimic_filters WHERE guild_id=?", (int(guild_id),))
        self.db.commit()
        return int(cur.rowcount or 0)

    def mimic_add_message(
        self,
        guild_id: int,
        channel_id: int,
        user_id: int,
        author_name: str,
        content: str,
        *,
        max_keep: int = 400,
    ) -> None:
        txt = str(content or "").strip()[:300]
        if not txt:
            return
        self.db.execute(
            "INSERT INTO mimic_messages(guild_id, channel_id, user_id, author_name, content, ts) "
            "VALUES(?,?,?,?,?,?)",
            (int(guild_id), int(channel_id), int(user_id), str(author_name or "")[:40], txt, int(time.time())),
        )
        # Mantiene una ventana rotativa compacta por servidor
        cnt = self.db.execute(
            "SELECT COUNT(*) AS c FROM mimic_messages WHERE guild_id=?",
            (int(guild_id),),
        ).fetchone()
        if cnt and int(cnt["c"]) > max_keep + 20:
            self.db.execute(
                "DELETE FROM mimic_messages WHERE guild_id=? AND id NOT IN "
                "(SELECT id FROM mimic_messages WHERE guild_id=? ORDER BY id DESC LIMIT ?)",
                (int(guild_id), int(guild_id), int(max_keep)),
            )
        self.db.commit()

    def mimic_messages(self, guild_id: int, *, limit: int = 400) -> list[dict]:
        rows = self.db.execute(
            "SELECT id, channel_id, user_id, author_name, content, ts FROM mimic_messages "
            "WHERE guild_id=? ORDER BY id DESC LIMIT ?",
            (int(guild_id), max(1, int(limit))),
        ).fetchall()
        return [dict(r) for r in rows]

    def mimic_message_count(self, guild_id: int) -> int:
        row = self.db.execute(
            "SELECT COUNT(*) AS c FROM mimic_messages WHERE guild_id=?",
            (int(guild_id),),
        ).fetchone()
        return int(row["c"]) if row else 0

    def mimic_wipe(self, guild_id: int, *, disable_autogen: bool = False) -> int:
        cnt = self.mimic_message_count(guild_id)
        self.db.execute("DELETE FROM mimic_messages WHERE guild_id=?", (int(guild_id),))
        self.db.execute("DELETE FROM mimic_gifs WHERE guild_id=?", (int(guild_id),))
        if disable_autogen:
            self.mimic_set_config(guild_id, autogen=False)
        else:
            self.db.commit()
        return cnt

    def mimic_add_gif(
        self,
        guild_id: int,
        url: str,
        added_by: int = 0,
        *,
        max_keep: int = 300,
    ) -> bool:
        clean = str(url or "").strip()[:500]
        if not clean:
            return False
        cur = self.db.execute(
            "INSERT OR IGNORE INTO mimic_gifs(guild_id, url, added_by, ts) VALUES(?,?,?,?)",
            (int(guild_id), clean, int(added_by or 0), int(time.time())),
        )
        inserted = cur.rowcount > 0
        if inserted:
            cnt = self.db.execute(
                "SELECT COUNT(*) AS c FROM mimic_gifs WHERE guild_id=?",
                (int(guild_id),),
            ).fetchone()
            if cnt and int(cnt["c"]) > max_keep + 10:
                self.db.execute(
                    "DELETE FROM mimic_gifs WHERE guild_id=? AND id NOT IN "
                    "(SELECT id FROM mimic_gifs WHERE guild_id=? ORDER BY id DESC LIMIT ?)",
                    (int(guild_id), int(guild_id), int(max_keep)),
                )
        self.db.commit()
        return inserted

    def mimic_gifs(self, guild_id: int, *, limit: int = 300) -> list[str]:
        rows = self.db.execute(
            "SELECT url FROM mimic_gifs WHERE guild_id=? ORDER BY id DESC LIMIT ?",
            (int(guild_id), max(1, int(limit))),
        ).fetchall()
        return [str(r["url"]) for r in rows]

    def mimic_gif_count(self, guild_id: int) -> int:
        row = self.db.execute(
            "SELECT COUNT(*) AS c FROM mimic_gifs WHERE guild_id=?",
            (int(guild_id),),
        ).fetchone()
        return int(row["c"]) if row else 0

    def mimic_today_count(self, guild_id: int, *, kind: str = "auto") -> int:
        now = int(time.time())
        g = time.gmtime(now)
        today_start = calendar.timegm((g.tm_year, g.tm_mon, g.tm_mday, 0, 0, 0))
        row = self.db.execute(
            "SELECT COUNT(*) AS c FROM mimic_events WHERE guild_id=? AND kind=? AND ts>=?",
            (int(guild_id), str(kind), today_start),
        ).fetchone()
        return int(row["c"]) if row else 0

    def mimic_record_event(self, guild_id: int, *, kind: str = "auto") -> None:
        self.db.execute(
            "INSERT INTO mimic_events(guild_id, ts, kind) VALUES(?,?,?)",
            (int(guild_id), int(time.time()), str(kind)[:20]),
        )
        self.db.commit()

    def mimic_remember_bot_message(self, guild_id: int, message_id: int) -> None:
        if not message_id:
            return
        now = int(time.time())
        self.db.execute(
            "INSERT OR REPLACE INTO mimic_bot_messages(message_id, guild_id, ts) VALUES(?,?,?)",
            (int(message_id), int(guild_id), now),
        )
        # Purga registros antiguos (> 48 h) para mantener la tabla ligera
        self.db.execute("DELETE FROM mimic_bot_messages WHERE ts < ?", (now - 172800,))
        self.db.commit()

    def mimic_is_bot_message(self, message_id: int | None) -> bool:
        if not message_id:
            return False
        row = self.db.execute(
            "SELECT 1 FROM mimic_bot_messages WHERE message_id=?",
            (int(message_id),),
        ).fetchone()
        return row is not None

    def image_strike_status(self, uid, *, max_strikes=3):
        """Devuelve el estado de strikes de moderación de imágenes para un usuario."""
        row = self.db.execute(
            "SELECT COUNT(*) AS events, COALESCE(SUM(CASE WHEN severe=1 THEN 2 ELSE 1 END), 0) AS points, "
            "COALESCE(SUM(severe), 0) AS severe FROM image_strikes WHERE user_id=?",
            (uid,),
        ).fetchone()
        u = self.user(uid)
        points = int(row["points"] or 0)
        blocked = bool(u.get("image_blocked")) and uid not in self.admins
        return {
            "points": points,
            "events": int(row["events"] or 0),
            "severe": int(row["severe"] or 0),
            "max_strikes": max_strikes,
            "blocked": blocked,
            "reason": u.get("image_block_reason"),
            "exempt": uid in self.admins,
        }

    def image_ensure_allowed(self, uid, *, max_strikes=3):
        """Lanza Denied si el usuario está bloqueado del comando de imágenes por strikes."""
        status = self.image_strike_status(uid, max_strikes=max_strikes)
        if status["blocked"]:
            raise Denied(
                "Has sido bloqueado automáticamente de la generación y edición de imágenes por "
                f"acumular {status['points']}/{max_strikes} strikes de seguridad. "
                "Contacta con administración si crees que es un error."
            )
        return status

    def image_add_strike(self, uid, layer, category, *, severe=False, max_strikes=3):
        """Registra un strike de moderación de imágenes y bloquea al superar el límite."""
        self.db.execute(
            "INSERT INTO image_strikes(user_id, ts, layer, category, severe) VALUES(?,?,?,?,?)",
            (uid, int(time.time()), str(layer)[:30], str(category)[:120], int(bool(severe))),
        )
        status = self.image_strike_status(uid, max_strikes=max_strikes)
        if not status["exempt"] and status["points"] >= max_strikes:
            reason = f"Bloqueo automático ({status['points']}/{max_strikes} strikes · {str(category)[:60]})"
            self.set_user(uid, image_blocked=1, image_block_reason=reason)
            status["blocked"] = True
            status["reason"] = reason
        return status

    def image_clear_strikes(self, uid):
        """Reinicia strikes y levanta el bloqueo de imágenes de un usuario."""
        self.db.execute("DELETE FROM image_strikes WHERE user_id=?", (uid,))
        self.set_user(uid, image_blocked=0, image_block_reason=None)

    def agent_profile(self, uid, *, quota=10, days=30, now=None):
        """Uso de la Agentic quota: `quota` ejecuciones en una ventana de `days` días."""
        now = int(time.time()) if now is None else now
        window = max(1, int(days)) * 86400
        rows = self.db.execute(
            "SELECT ts FROM agent_events WHERE user_id=? AND ts>? ORDER BY ts,id",
            (uid, now - window),
        ).fetchall()
        requests = len(rows)
        reset = rows[requests - quota]["ts"] + window if quota and requests >= quota else None
        return {
            "requests": requests,
            "quota": quota,
            "remaining": max(0, quota - requests),
            "reset_at": reset,
            "days": days,
            "exempt": False,
        }

    def agent_check(self, uid, *, quota=10, days=30):
        profile = self.agent_profile(uid, quota=quota, days=days)
        if profile["remaining"] <= 0:
            raise Denied(
                f"Agentic quota agotada ({profile['requests']}/{profile['quota']} usos en "
                f"{profile['days']} días); se libera <t:{profile['reset_at']}:R>."
            )
        return profile

    def agent_record(self, uid, mode="medium"):
        self.db.execute(
            "INSERT INTO agent_events(user_id, ts, mode, osint) VALUES(?,?,?,0)",
            (uid, int(time.time()), str(mode)[:16]),
        )
        self.mark_ai_user(uid)

    def agent_clear(self, uid):
        self.db.execute("DELETE FROM agent_events WHERE user_id=?", (uid,))

    def save_agent_thread(
        self, thread_id, uid, mode, summary, sources=None, *, model_key=None
    ):
        """Guarda contexto resumido de un hilo `/agent` para continuar la investigación."""
        payload = json.dumps(list(sources or [])[:12], ensure_ascii=False)[:12000]
        self.db.execute(
            "INSERT INTO agent_threads(thread_id, user_id, mode, summary, sources_json, updated_at, model_key, osint) "
            "VALUES(?,?,?,?,?,?,?,0) ON CONFLICT(thread_id) DO UPDATE SET "
            "mode=excluded.mode, summary=excluded.summary, sources_json=excluded.sources_json, "
            "updated_at=excluded.updated_at, "
            "model_key=COALESCE(excluded.model_key, agent_threads.model_key)",
            (
                int(thread_id),
                int(uid),
                str(mode)[:16],
                str(summary or "")[:6000],
                payload,
                int(time.time()),
                model_key,
            ),
        )

    def get_agent_thread(self, thread_id):
        row = self.db.execute(
            "SELECT thread_id, user_id, mode, summary, sources_json, updated_at, model_key "
            "FROM agent_threads WHERE thread_id=?",
            (int(thread_id),),
        ).fetchone()
        if not row:
            return None
        try:
            sources = json.loads(row["sources_json"] or "[]")
        except ValueError:
            sources = []
        return {
            "thread_id": int(row["thread_id"]),
            "user_id": int(row["user_id"]),
            "mode": row["mode"] or "medium",
            "summary": row["summary"] or "",
            "sources": sources,
            "updated_at": int(row["updated_at"]),
            "model_key": row["model_key"],
        }

    def save_chat_thread(
        self, thread_id, uid, *, title="", seed_user="", seed_assistant=""
    ):
        self.db.execute(
            "INSERT INTO chat_threads(thread_id, user_id, title, seed_user, seed_assistant, updated_at) "
            "VALUES(?,?,?,?,?,?) ON CONFLICT(thread_id) DO UPDATE SET "
            "title=excluded.title, seed_user=excluded.seed_user, "
            "seed_assistant=excluded.seed_assistant, updated_at=excluded.updated_at",
            (
                int(thread_id),
                int(uid),
                str(title or "")[:100],
                str(seed_user or "")[:4000],
                str(seed_assistant or "")[:6000],
                int(time.time()),
            ),
        )

    def get_chat_thread(self, thread_id):
        row = self.db.execute(
            "SELECT thread_id, user_id, title, seed_user, seed_assistant, updated_at "
            "FROM chat_threads WHERE thread_id=?",
            (int(thread_id),),
        ).fetchone()
        if not row:
            return None
        return {
            "thread_id": int(row["thread_id"]),
            "user_id": int(row["user_id"]),
            "title": row["title"] or "",
            "seed_user": row["seed_user"] or "",
            "seed_assistant": row["seed_assistant"] or "",
            "updated_at": int(row["updated_at"]),
        }

    def touch_chat_thread(self, thread_id):
        self.db.execute(
            "UPDATE chat_threads SET updated_at=? WHERE thread_id=?",
            (int(time.time()), int(thread_id)),
        )

    def add_alert(
        self,
        uid,
        channel_id,
        *,
        kind,
        target,
        condition="",
        threshold=None,
        interval_hours=24,
        interval_minutes=None,
        title="",
        keywords="",
        seen_keys="[]",
        etag="",
        last_modified="",
        mention_role_id=0,
        delivery="dm",
        guild_id=0,
        max_alerts=3,
    ):
        active = self.db.execute(
            "SELECT COUNT(*) FROM alerts WHERE user_id=? AND active=1", (int(uid),)
        ).fetchone()[0]
        if active >= max_alerts:
            raise Denied(f"Ya tienes el máximo de {max_alerts} alertas activas. Borra una con `/alerta borrar`.")
        now = int(time.time())
        ih = max(1, int(interval_hours or 24))
        im = max(5, int(interval_minutes)) if interval_minutes else (ih * 60)
        cur = self.db.execute(
            "INSERT INTO alerts(user_id, channel_id, kind, target, condition, threshold, "
            "interval_hours, interval_minutes, title, keywords, seen_keys, etag, last_modified, "
            "mention_role_id, delivery, guild_id, last_triggered, active, created_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,0,1,?)",
            (
                int(uid),
                int(channel_id or 0),
                str(kind)[:20],
                str(target)[:320],
                str(condition or "")[:32],
                float(threshold) if threshold is not None else None,
                ih,
                im,
                str(title or "")[:140],
                str(keywords or "")[:200],
                str(seen_keys or "[]"),
                str(etag or "")[:200],
                str(last_modified or "")[:120],
                int(mention_role_id or 0),
                "channel" if str(delivery or "").lower() == "channel" else "dm",
                int(guild_id or 0),
                now,
            ),
        )
        return int(cur.lastrowid)

    def list_alerts(self, uid):
        return [
            dict(r)
            for r in self.db.execute(
                "SELECT * FROM alerts WHERE user_id=? AND active=1 ORDER BY id", (int(uid),)
            ).fetchall()
        ]

    def list_guild_feed_alerts(self, guild_id):
        return [
            dict(r)
            for r in self.db.execute(
                "SELECT * FROM alerts WHERE guild_id=? AND delivery='channel' AND active=1 ORDER BY id",
                (int(guild_id),),
            ).fetchall()
        ]

    def delete_alert(self, uid, alert_id, *, guild_id=None, is_admin=False):
        cur = self.db.execute(
            "UPDATE alerts SET active=0 WHERE id=? AND user_id=? AND active=1",
            (int(alert_id), int(uid)),
        )
        if cur.rowcount > 0:
            return True
        if is_admin and guild_id:
            cur2 = self.db.execute(
                "UPDATE alerts SET active=0 WHERE id=? AND guild_id=? AND delivery='channel' AND active=1",
                (int(alert_id), int(guild_id)),
            )
            return cur2.rowcount > 0
        return False

    def active_alerts(self):
        return [
            dict(r)
            for r in self.db.execute(
                "SELECT * FROM alerts WHERE active=1 ORDER BY id LIMIT 500"
            ).fetchall()
        ]

    def mark_alert_triggered(self, alert_id, *, deactivate=False):
        if deactivate:
            self.db.execute(
                "UPDATE alerts SET last_triggered=?, active=0 WHERE id=?",
                (int(time.time()), int(alert_id)),
            )
        else:
            self.db.execute(
                "UPDATE alerts SET last_triggered=? WHERE id=?",
                (int(time.time()), int(alert_id)),
            )

    def update_alert_feed_state(
        self,
        alert_id,
        *,
        seen_keys: str | None = None,
        etag: str | None = None,
        last_modified: str | None = None,
        title: str | None = None,
        triggered: bool = False,
    ):
        sets = []
        vals = []
        if seen_keys is not None:
            sets.append("seen_keys=?")
            vals.append(str(seen_keys))
        if etag is not None:
            sets.append("etag=?")
            vals.append(str(etag)[:200])
        if last_modified is not None:
            sets.append("last_modified=?")
            vals.append(str(last_modified)[:120])
        if title:
            sets.append("title=?")
            vals.append(str(title)[:140])
        if triggered:
            sets.append("last_triggered=?")
            vals.append(int(time.time()))
        if not sets:
            return
        vals.append(int(alert_id))
        self.db.execute(f"UPDATE alerts SET {', '.join(sets)} WHERE id=?", tuple(vals))

    def get_guild_alert_channels(self, guild_id) -> dict[str, int]:
        row = self.db.execute(
            "SELECT rss_channel_id, social_channel_id FROM guild_alert_channels WHERE guild_id=?",
            (int(guild_id),),
        ).fetchone()
        if not row:
            return {"rss_channel_id": 0, "social_channel_id": 0}
        return {
            "rss_channel_id": int(row["rss_channel_id"] or 0),
            "social_channel_id": int(row["social_channel_id"] or 0),
        }

    def set_guild_alert_channel(self, guild_id, kind: str, channel_id: int) -> dict[str, int]:
        gid = int(guild_id)
        cid = int(channel_id or 0)
        cur = self.get_guild_alert_channels(gid)
        rss_cid = cid if kind in ("rss", "ambos") else cur["rss_channel_id"]
        soc_cid = cid if kind in ("social", "ambos") else cur["social_channel_id"]
        now = int(time.time())
        self.db.execute(
            "INSERT INTO guild_alert_channels(guild_id, rss_channel_id, social_channel_id, updated_at) "
            "VALUES(?,?,?,?) ON CONFLICT(guild_id) DO UPDATE SET "
            "rss_channel_id=excluded.rss_channel_id, social_channel_id=excluded.social_channel_id, "
            "updated_at=excluded.updated_at",
            (gid, rss_cid, soc_cid, now),
        )
        return {"rss_channel_id": rss_cid, "social_channel_id": soc_cid}

    def global_metrics(self, *, days=14, now=None):
        """Métricas globales del bot para `/admin metricas` (solo datos de uso, sin datos del equipo)."""
        now = int(time.time()) if now is None else int(now)
        days = max(3, min(int(days or 14), 30))
        g = time.gmtime(now)
        today_start = calendar.timegm((g.tm_year, g.tm_mon, g.tm_mday, 0, 0, 0))
        start_day = today_start - (days - 1) * 86400
        month_start = self.month_start()

        buckets = {}
        for offset in range(days):
            day_ts = start_day + offset * 86400
            buckets[day_ts] = {
                "ts": day_ts,
                "day": time.strftime("%d/%m", time.gmtime(day_ts)),
                "requests": 0,
                "images": 0,
                "tokens": 0,
            }

        for row in self.db.execute(
            "SELECT ts, total_tokens, kind FROM usage_events WHERE ts>=?", (start_day,)
        ):
            ts = int(row["ts"])
            day_ts = ts - (ts % 86400)
            b = buckets.get(day_ts)
            if b is None:
                continue
            b["tokens"] += int(row["total_tokens"] or 0)
            if row["kind"] not in SKIP_KINDS:
                b["requests"] += 1

        for row in self.db.execute("SELECT ts FROM image_events WHERE ts>=?", (start_day,)):
            ts = int(row["ts"])
            day_ts = ts - (ts % 86400)
            b = buckets.get(day_ts)
            if b is not None:
                b["images"] += 1

        daily = [buckets[k] for k in sorted(buckets)]

        total_requests = self.db.execute(
            "SELECT COUNT(*) FROM usage_events WHERE kind NOT IN ('search_round','continue','error')"
        ).fetchone()[0]
        requests_24h = self.db.execute(
            "SELECT COUNT(*) FROM usage_events WHERE ts>? AND kind NOT IN ('search_round','continue','error')",
            (now - 86400,),
        ).fetchone()[0]
        total_tokens = self.db.execute(
            "SELECT COALESCE(SUM(total_tokens), 0) FROM usage_events"
        ).fetchone()[0]
        tokens_24h = self.db.execute(
            "SELECT COALESCE(SUM(total_tokens), 0) FROM usage_events WHERE ts>?", (now - 86400,)
        ).fetchone()[0]
        month_row = self.db.execute(
            "SELECT COALESCE(SUM(prompt_tokens), 0) AS pin, "
            "COALESCE(SUM(completion_tokens), 0) AS pout, "
            "COALESCE(SUM(total_tokens), 0) AS tot FROM usage_events WHERE ts>=?",
            (month_start,),
        ).fetchone()

        by_model = [
            (r["model"], int(r["reqs"]), int(r["toks"]))
            for r in self.db.execute(
                "SELECT model, "
                "SUM(CASE WHEN kind NOT IN ('search_round','continue','error') THEN 1 ELSE 0 END) AS reqs, "
                "COALESCE(SUM(total_tokens), 0) AS toks "
                "FROM usage_events WHERE ts>=? GROUP BY model ORDER BY toks DESC LIMIT 8",
                (start_day,),
            )
        ]

        users_total = self.ai_users_count()
        users_active_24h = self.db.execute(
            "SELECT COUNT(DISTINCT user_id) FROM usage_events WHERE ts>?", (now - 86400,)
        ).fetchone()[0]
        users_active_7d = self.db.execute(
            "SELECT COUNT(DISTINCT user_id) FROM usage_events WHERE ts>?", (now - 7 * 86400,)
        ).fetchone()[0]
        users_banned = self.db.execute("SELECT COUNT(*) FROM users WHERE banned=1").fetchone()[0]
        users_premium_db = self.db.execute("SELECT COUNT(*) FROM users WHERE premium=1").fetchone()[0]

        images_total = self.db.execute("SELECT COUNT(*) FROM image_events").fetchone()[0]
        images_today = self.db.execute(
            "SELECT COUNT(*) FROM image_events WHERE ts>=?", (today_start,)
        ).fetchone()[0]
        image_strikes_total = self.db.execute("SELECT COUNT(*) FROM image_strikes").fetchone()[0]
        image_blocked_users = self.db.execute(
            "SELECT COUNT(*) FROM users WHERE image_blocked=1"
        ).fetchone()[0]
        searches_24h = self.db.execute(
            "SELECT COUNT(*) FROM search_events WHERE ts>?", (now - 86400,)
        ).fetchone()[0]

        return {
            "days": days,
            "daily": daily,
            "total_requests": int(total_requests),
            "requests_24h": int(requests_24h),
            "total_tokens": int(total_tokens),
            "tokens_24h": int(tokens_24h),
            "prompt_tokens_month": int(month_row["pin"]),
            "completion_tokens_month": int(month_row["pout"]),
            "total_tokens_month": int(month_row["tot"]),
            "by_model": by_model,
            "users_total": int(users_total),
            "users_active_24h": int(users_active_24h),
            "users_active_7d": int(users_active_7d),
            "users_banned": int(users_banned),
            "users_premium_db": int(users_premium_db),
            "images_total": int(images_total),
            "images_today": int(images_today),
            "image_strikes_total": int(image_strikes_total),
            "image_blocked_users": int(image_blocked_users),
            "searches_24h": int(searches_24h),
            "deep_month": int(self.deep_month()),
            "month_spend": self.month_spend(),
        }

    def warn_once(self):
        key = f"budget_warning:{self.month_start()}"
        if self.budget and nano(self.month_spend()) >= self.budget * 8 // 10:
            cur = self.db.execute("INSERT OR IGNORE INTO flags VALUES(?,?)", (key, "1"))
            return cur.rowcount == 1
        return False

    def record_extra_tokens(
        self,
        uid,
        model_key: str,
        usage: dict | None,
        *,
        kind: str = "aux",
    ) -> int:
        """Registra tokens devueltos por llamadas auxiliares (OpenRouter/NVIDIA/Gemini) sin descontar cuota de chat."""
        if not isinstance(usage, dict):
            return 0
        prompt_tok = int(usage.get("prompt_tokens") or usage.get("input_tokens") or 0)
        comp_tok = int(usage.get("completion_tokens") or usage.get("output_tokens") or 0)
        total_tok = int(usage.get("total_tokens") or (prompt_tok + comp_tok) or 0)
        if total_tok <= 0:
            return 0
        safe_kind = kind if kind in SKIP_KINDS else "aux"
        self.db.execute(
            "INSERT INTO usage_events(user_id, ts, model, prompt_tokens, completion_tokens, total_tokens, cost_nano, kind) "
            "VALUES(?, ?, ?, ?, ?, ?, 0, ?)",
            (
                int(uid or 0),
                int(time.time()),
                str(model_key or "aux")[:120],
                max(0, prompt_tok),
                max(0, comp_tok),
                max(0, total_tok),
                safe_kind,
            ),
        )
        if int(uid or 0) > 0:
            self.mark_ai_user(uid)
        return total_tok

    def presence_media_stats(self) -> dict[str, float | int]:
        """Contadores acumulados de imagen, vídeo, GIF, audio y agente para el estado rotativo."""
        images_n = int(self.db.execute("SELECT COUNT(*) FROM image_events").fetchone()[0] or 0)
        videos_n = int(
            self.db.execute("SELECT COUNT(*) FROM video_events WHERE kind='video'").fetchone()[0] or 0
        )
        gifs_n = int(
            self.db.execute("SELECT COUNT(*) FROM video_events WHERE kind='animate'").fetchone()[0] or 0
        )
        aud_row = self.db.execute(
            "SELECT COUNT(*) AS n, COALESCE(SUM(seconds), 0) AS sec FROM audio_events"
        ).fetchone()
        agents_n = int(self.db.execute("SELECT COUNT(*) FROM agent_events").fetchone()[0] or 0)
        return {
            "images": images_n,
            "videos": videos_n,
            "gifs": gifs_n,
            "audio_count": int(aud_row["n"] or 0),
            "audio_seconds": float(aud_row["sec"] or 0.0),
            "agents": agents_n,
        }

    def presence_stats(self) -> tuple[int, int]:
        """Devuelve `(total_tokens_historico, total_usuarios)` para el estado del bot."""
        row = self.db.execute(
            "SELECT value FROM flags WHERE key='lifetime_archived_tokens'"
        ).fetchone()
        archived = int(row["value"]) if row and str(row["value"]).isdigit() else 0
        recent = int(
            self.db.execute("SELECT COALESCE(SUM(total_tokens), 0) FROM usage_events").fetchone()[0]
        )
        users = self.ai_users_count()
        return archived + recent, users

    def guild_language(self, guild_id) -> str:
        """Idioma configurado para un servidor (`es` por defecto)."""
        if not guild_id:
            return "es"
        row = self.db.execute(
            "SELECT language FROM guild_settings WHERE guild_id=?", (int(guild_id),)
        ).fetchone()
        lang = str(row["language"]).strip().lower() if row and row["language"] else "es"
        return lang if lang in ("es", "en", "fr", "zh", "ja", "pt", "de") else "es"

    def set_guild_language(self, guild_id, language: str) -> str:
        """Guarda el idioma (`es`, `en`, `fr`, `zh`, `ja`, `pt`, `de`) para un servidor."""
        code = str(language or "es").strip().lower()[:2]
        if code not in ("es", "en", "fr", "zh", "ja", "pt", "de"):
            raise ValueError("Idioma no soportado.")
        self.db.execute(
            "INSERT INTO guild_settings(guild_id, language, prefix, updated_at) VALUES(?,?,'.',?) "
            "ON CONFLICT(guild_id) DO UPDATE SET language=excluded.language, updated_at=excluded.updated_at",
            (int(guild_id), code, int(time.time())),
        )
        return code

    def guild_prefix(self, guild_id) -> str:
        """Prefijo de comandos de texto configurado para un servidor (`.` por defecto)."""
        if not guild_id:
            return "."
        row = self.db.execute(
            "SELECT prefix FROM guild_settings WHERE guild_id=?", (int(guild_id),)
        ).fetchone()
        pref = str(row["prefix"]).strip() if row and row["prefix"] else "."
        return pref if 1 <= len(pref) <= 5 else "."

    def is_guild_uncensored_enabled(self, guild_id) -> bool:
        """True en DMs (`guild_id=None`); en servidores solo si un admin activó `/uncensored`."""
        if not guild_id:
            return True
        row = self.db.execute(
            "SELECT uncensored_enabled FROM guild_settings WHERE guild_id=?",
            (int(guild_id),),
        ).fetchone()
        return bool(row and row["uncensored_enabled"])

    def set_guild_uncensored(self, guild_id, enabled: bool) -> bool:
        """Activa o desactiva los modelos sin censura (Abliterated) en un servidor."""
        val = 1 if enabled else 0
        self.db.execute(
            "INSERT INTO guild_settings(guild_id, language, prefix, uncensored_enabled, updated_at) "
            "VALUES(?, 'es', '.', ?, ?) "
            "ON CONFLICT(guild_id) DO UPDATE SET uncensored_enabled=excluded.uncensored_enabled, "
            "updated_at=excluded.updated_at",
            (int(guild_id), val, int(time.time())),
        )
        self.db.commit()
        return bool(val)

    def is_guild_ranking_servers_enabled(self, guild_id) -> bool:
        """True por defecto para todos los servidores; False solo si el dueño ejecutó `/mod rankingservers off`."""
        if not guild_id:
            return True
        row = self.db.execute(
            "SELECT ranking_servers_enabled FROM guild_settings WHERE guild_id=?",
            (int(guild_id),),
        ).fetchone()
        if row is None or row["ranking_servers_enabled"] is None:
            return True
        return bool(int(row["ranking_servers_enabled"]))

    def set_guild_ranking_servers_enabled(self, guild_id, enabled: bool) -> bool:
        """Activa o desactiva que el servidor aparezca listado en `/ranking servers`."""
        val = 1 if enabled else 0
        self.db.execute(
            "INSERT INTO guild_settings(guild_id, language, prefix, uncensored_enabled, ranking_servers_enabled, updated_at) "
            "VALUES(?, 'es', '.', 0, ?, ?) "
            "ON CONFLICT(guild_id) DO UPDATE SET ranking_servers_enabled=excluded.ranking_servers_enabled, "
            "updated_at=excluded.updated_at",
            (int(guild_id), val, int(time.time())),
        )
        self.db.commit()
        return bool(val)

    def ranking_servers_opted_out(self) -> set[int]:
        """Devuelve el conjunto de `guild_id` que desactivaron aparecer en `/ranking servers`."""
        rows = self.db.execute(
            "SELECT guild_id FROM guild_settings WHERE ranking_servers_enabled = 0"
        ).fetchall()
        return {int(r["guild_id"]) for r in rows}

    def guild_module_states(self, guild_id) -> dict[str, bool]:
        """Devuelve el mapa `{module_key: bool}` efectivo del servidor (aplicando valores por defecto)."""
        from .modules import DEFAULT_MODULE_STATE

        states = dict(DEFAULT_MODULE_STATE)
        gid = int(guild_id or 0)
        if gid <= 0:
            return {k: True for k in states}
        rows = self.db.execute(
            "SELECT module_key, enabled FROM guild_modules WHERE guild_id=?",
            (gid,),
        ).fetchall()
        for r in rows:
            key = str(r["module_key"] or "").strip().lower()
            if key in states:
                states[key] = bool(int(r["enabled"]))
        return states

    def is_guild_module_enabled(self, guild_id, module_key: str) -> bool:
        """True en DMs (`guild_id=None/0`); en servidores respeta `guild_modules` o el valor por defecto."""
        from .modules import DEFAULT_MODULE_STATE

        key = str(module_key or "").strip().lower()
        if key not in DEFAULT_MODULE_STATE:
            return True
        gid = int(guild_id or 0)
        if gid <= 0:
            return True
        row = self.db.execute(
            "SELECT enabled FROM guild_modules WHERE guild_id=? AND module_key=?",
            (gid, key),
        ).fetchone()
        if row is None:
            return bool(DEFAULT_MODULE_STATE[key])
        return bool(int(row["enabled"]))

    def set_guild_module(self, guild_id, module_key: str, enabled: bool, *, updated_by: int = 0) -> bool:
        from .modules import DEFAULT_MODULE_STATE

        key = str(module_key or "").strip().lower()
        if key not in DEFAULT_MODULE_STATE:
            raise ValueError(f"Módulo desconocido: {module_key}")
        gid = int(guild_id)
        val = 1 if enabled else 0
        self.db.execute(
            "INSERT INTO guild_modules(guild_id, module_key, enabled, updated_by, updated_at) "
            "VALUES(?,?,?,?,?) "
            "ON CONFLICT(guild_id, module_key) DO UPDATE SET "
            "enabled=excluded.enabled, updated_by=excluded.updated_by, updated_at=excluded.updated_at",
            (gid, key, val, int(updated_by or 0), int(time.time())),
        )
        self.db.commit()
        return bool(val)

    def set_guild_modules_bulk(
        self,
        guild_id,
        states: dict[str, bool],
        *,
        updated_by: int = 0,
    ) -> dict[str, bool]:
        from .modules import DEFAULT_MODULE_STATE

        gid = int(guild_id)
        now_ts = int(time.time())
        by_uid = int(updated_by or 0)
        for raw_key, enabled in (states or {}).items():
            key = str(raw_key or "").strip().lower()
            if key not in DEFAULT_MODULE_STATE:
                continue
            self.db.execute(
                "INSERT INTO guild_modules(guild_id, module_key, enabled, updated_by, updated_at) "
                "VALUES(?,?,?,?,?) "
                "ON CONFLICT(guild_id, module_key) DO UPDATE SET "
                "enabled=excluded.enabled, updated_by=excluded.updated_by, updated_at=excluded.updated_at",
                (gid, key, 1 if enabled else 0, by_uid, now_ts),
            )
        self.db.commit()
        return self.guild_module_states(gid)

    def reset_guild_modules(self, guild_id, *, updated_by: int = 0) -> dict[str, bool]:
        gid = int(guild_id)
        self.db.execute("DELETE FROM guild_modules WHERE guild_id=?", (gid,))
        self.db.commit()
        return self.guild_module_states(gid)

    def guild_record_ask(self, guild_id, count: int = 1, *, commit: bool = True) -> None:
        gid = int(guild_id or 0)
        n = int(count or 0)
        if gid <= 0 or n <= 0:
            return
        self.db.execute(
            "INSERT INTO guild_activity_stats(guild_id, ask_count, image_count, updated_at) "
            "VALUES(?, ?, 0, ?) "
            "ON CONFLICT(guild_id) DO UPDATE SET ask_count = ask_count + excluded.ask_count, "
            "updated_at = excluded.updated_at",
            (gid, n, int(time.time())),
        )
        if commit:
            self.db.commit()

    def guild_record_image(self, guild_id, count: int = 1, *, commit: bool = True) -> None:
        gid = int(guild_id or 0)
        n = int(count or 0)
        if gid <= 0 or n <= 0:
            return
        self.db.execute(
            "INSERT INTO guild_activity_stats(guild_id, ask_count, image_count, updated_at) "
            "VALUES(?, 0, ?, ?) "
            "ON CONFLICT(guild_id) DO UPDATE SET image_count = image_count + excluded.image_count, "
            "updated_at = excluded.updated_at",
            (gid, n, int(time.time())),
        )
        if commit:
            self.db.commit()

    def ranking_servers_snapshot(
        self,
        guild_ids: list[int] | None = None,
        *,
        xp_by_guild: dict[int, int] | None = None,
    ) -> list[dict]:
        """Devuelve métricas agregadas (`total_xp`, `ask_count`, `image_count`) excluyendo servidores opt-out."""
        opted_out = self.ranking_servers_opted_out()
        xp_map: dict[int, int] = {int(k): int(v or 0) for k, v in (xp_by_guild or {}).items()}

        act_map: dict[int, tuple[int, int]] = {}
        for r in self.db.execute(
            "SELECT guild_id, COALESCE(ask_count, 0) AS asks, COALESCE(image_count, 0) AS imgs "
            "FROM guild_activity_stats"
        ).fetchall():
            act_map[int(r["guild_id"])] = (int(r["asks"] or 0), int(r["imgs"] or 0))

        if guild_ids is not None:
            target_ids = [int(g) for g in dict.fromkeys(guild_ids) if int(g) not in opted_out]
        else:
            all_ids = (set(xp_map.keys()) | set(act_map.keys())) - opted_out
            target_ids = sorted(all_ids)

        out: list[dict] = []
        for gid in target_ids:
            asks, imgs = act_map.get(gid, (0, 0))
            out.append(
                {
                    "guild_id": gid,
                    "total_xp": xp_map.get(gid, 0),
                    "ask_count": asks,
                    "image_count": imgs,
                }
            )
        return out

    def openrouter_check(self, *, rpm=16, daily=850, now=None):
        """Protección global contra rate limits de OpenRouter (:free) con countdown Discord `<t:ts:R>`."""
        now = int(time.time()) if now is None else int(now)
        self.db.execute("BEGIN IMMEDIATE")
        try:
            self.db.execute("DELETE FROM openrouter_inflight WHERE ts <= ?", (now - 60,))
            minute_rows = self.db.execute(
                "SELECT ts FROM usage_events WHERE model LIKE 'or/%:free' AND COALESCE(cost_nano, 0)=0 AND ts>? ORDER BY ts ASC",
                (now - 60,),
            ).fetchall()
            inflight_rows = self.db.execute(
                "SELECT ts FROM openrouter_inflight WHERE ts>? ORDER BY ts ASC",
                (now - 60,),
            ).fetchall()
            minute_ts = sorted(
                [int(r["ts"]) for r in minute_rows] + [int(r["ts"]) for r in inflight_rows]
            )
            if len(minute_ts) >= rpm:
                reset_ts = minute_ts[len(minute_ts) - rpm] + 60
                raise Denied(
                    f"Límite por minuto de OpenRouter alcanzado ({rpm} req/min globales en modelos gratuitos). "
                    f"Podrás volver a usarlo <t:{reset_ts}:R> (<t:{reset_ts}:t>) o cambiar de modelo en `/modelo`."
                )
            g = time.gmtime(now)
            day_start = calendar.timegm((g.tm_year, g.tm_mon, g.tm_mday, 0, 0, 0))
            day_count = self.db.execute(
                "SELECT COUNT(*) FROM usage_events WHERE model LIKE 'or/%:free' AND COALESCE(cost_nano, 0)=0 AND ts>=?",
                (day_start,),
            ).fetchone()[0]
            inflight_day = self.db.execute(
                "SELECT COUNT(*) FROM openrouter_inflight WHERE ts>=?",
                (day_start,),
            ).fetchone()[0]
            if day_count + inflight_day >= daily:
                reset_ts = day_start + 86400
                raise Denied(
                    f"Límite diario gratuito de OpenRouter alcanzado ({daily} req/día globales). "
                    f"Se reinicia <t:{reset_ts}:R> (<t:{reset_ts}:t>). "
                    "Mientras tanto puedes elegir otro modelo en `/modelo`."
                )
            or_rid = uuid.uuid4().hex
            self.db.execute("INSERT INTO openrouter_inflight(id, ts) VALUES(?,?)", (or_rid, now))
            self.db.execute("COMMIT")
            return or_rid
        except BaseException:
            if self.db.in_transaction:
                self.db.execute("ROLLBACK")
            raise

    def openrouter_release(self, rid):
        if rid:
            self.db.execute("DELETE FROM openrouter_inflight WHERE id=?", (rid,))

    def needs_model_onboarding(self, uid) -> bool:
        """True si el usuario todavía no ha visto el selector inicial de modelo (1 sola vez)."""
        row = self.db.execute(
            "SELECT model_onboarded FROM users WHERE user_id=?", (int(uid),)
        ).fetchone()
        return not bool(row and row["model_onboarded"])

    def mark_model_onboarded(self, uid) -> None:
        """Marca que el usuario ya vio/completó la elección inicial de modelo."""
        self.db.execute(
            "INSERT INTO users(user_id, allowed, created_at, model_onboarded) VALUES(?, 0, ?, 1) "
            "ON CONFLICT(user_id) DO UPDATE SET model_onboarded=1",
            (int(uid), int(time.time())),
        )

    def set_guild_prefix(self, guild_id, prefix: str) -> str:
        """Guarda un prefijo válido (1-5 caracteres sin espacios ni menciones)."""
        pref = str(prefix or "").strip()
        if not (1 <= len(pref) <= 5) or any(c.isspace() for c in pref) or any(c in pref for c in "@<>`"):
            raise ValueError("Prefijo inválido: usa entre 1 y 5 caracteres sin espacios ni `@<>`.")
        self.db.execute(
            "INSERT INTO guild_settings(guild_id, language, prefix, updated_at) VALUES(?,'es',?,?) "
            "ON CONFLICT(guild_id) DO UPDATE SET prefix=excluded.prefix, updated_at=excluded.updated_at",
            (int(guild_id), pref, int(time.time())),
        )
        return pref

    _RANKING_COLUMNS = frozenset({
        "channel_id",
        "enabled",
        "weekly_enabled",
        "monthly_enabled",
        "weekly_day",
        "post_hour",
        "top_n",
        "count_afk",
        "ignored_channels",
        "embed_color",
        "title_weekly",
        "title_monthly",
        "description",
        "messages_title",
        "voice_title",
        "footer_text",
        "thumbnail_url",
        "image_url",
        "medals",
        "show_bars",
        "show_timestamp",
        "last_weekly_key",
        "last_monthly_key",
        "live_mode",
        "live_message_id",
        "role_scope",
        "role_source",
        "role_top1_id",
        "role_top2_id",
        "role_top3_id",
        "role_holders",
        "role_rules",
        "notice_message_id",
        "notice_delete_at",
    })

    @staticmethod
    def _row_to_ranking_cfg(row) -> dict | None:
        if row is None:
            return None
        d = dict(row)
        try:
            raw = json.loads(d.get("ignored_channels") or "[]")
            d["ignored_channels"] = [int(x) for x in raw if str(x).isdigit()]
        except (ValueError, TypeError):
            d["ignored_channels"] = []
        try:
            rh = json.loads(d.get("role_holders") or "{}")
            d["role_holders"] = {
                str(k): [int(u) for u in (v or []) if str(u).isdigit()]
                for k, v in (rh.items() if isinstance(rh, dict) else ())
            }
        except (ValueError, TypeError):
            d["role_holders"] = {}
        try:
            rr = json.loads(d.get("role_rules") or "{}")
            d["role_rules"] = rr if isinstance(rr, dict) else {}
        except (ValueError, TypeError):
            d["role_rules"] = {}
        return d

    def ranking_config(self, guild_id) -> dict | None:
        if not guild_id:
            return None
        row = self.db.execute(
            "SELECT * FROM ranking_configs WHERE guild_id=?", (int(guild_id),)
        ).fetchone()
        return self._row_to_ranking_cfg(row)

    def ranking_all_enabled(self) -> list[dict]:
        rows = self.db.execute(
            "SELECT * FROM ranking_configs WHERE enabled=1 AND channel_id>0"
        ).fetchall()
        return [self._row_to_ranking_cfg(r) for r in rows]

    def ranking_upsert(self, guild_id, **fields) -> dict:
        gid = int(guild_id)
        now = int(time.time())
        clean = {}
        for k, v in fields.items():
            if k not in self._RANKING_COLUMNS:
                raise ValueError(f"Campo de ranking no válido: {k}")
            if k == "ignored_channels":
                if isinstance(v, (list, tuple, set)):
                    v = json.dumps(sorted({int(x) for x in v if str(x).isdigit()}))
                elif not isinstance(v, str):
                    v = "[]"
            elif k == "role_holders":
                if isinstance(v, dict):
                    v = json.dumps(
                        {str(rk): sorted({int(u) for u in (uv or [])}) for rk, uv in v.items()}
                    )
                elif not isinstance(v, str):
                    v = "{}"
            elif k == "role_rules":
                if isinstance(v, dict):
                    v = json.dumps(v)
                elif not isinstance(v, str):
                    v = "{}"
            clean[k] = v
        if "role_rules" not in clean and any(
            k in clean for k in ("role_scope", "role_source", "role_top1_id", "role_top2_id", "role_top3_id")
        ):
            clean["role_rules"] = "{}"
        self.db.execute(
            "INSERT OR IGNORE INTO ranking_configs(guild_id, updated_at) VALUES(?, ?)",
            (gid, now),
        )
        if clean:
            clean["updated_at"] = now
            sets = ", ".join(f"{k}=?" for k in clean)
            self.db.execute(
                f"UPDATE ranking_configs SET {sets} WHERE guild_id=?",
                (*clean.values(), gid),
            )
        return self.ranking_config(gid)

    def ranking_reset_style(self, guild_id) -> dict:
        return self.ranking_upsert(
            guild_id,
            embed_color=0xF0F0F0,
            title_weekly="",
            title_monthly="",
            description="",
            messages_title="",
            voice_title="",
            footer_text="",
            thumbnail_url="server",
            image_url="",
            medals="",
            show_bars=0,
            show_timestamp=1,
        )

    def ranking_set_ignored_channel(self, guild_id, channel_id: int, *, ignore: bool) -> list[int]:
        gid = int(guild_id)
        cid = int(channel_id)
        cfg = self.ranking_config(gid)
        current = set(cfg["ignored_channels"]) if cfg else set()
        if ignore:
            current.add(cid)
        else:
            current.discard(cid)
        updated = sorted(current)
        if cfg is None:
            self.ranking_upsert(gid, enabled=0, channel_id=0, ignored_channels=updated)
        else:
            self.ranking_upsert(gid, ignored_channels=updated)
        return updated

    def ranking_mark_posted(self, guild_id, kind: str, period_key: str) -> None:
        col = "last_weekly_key" if kind == "weekly" else "last_monthly_key"
        self.ranking_upsert(guild_id, **{col: str(period_key)})

    def ranking_add_message(self, guild_id, user_id, day: str, count: int = 1) -> None:
        if not guild_id or not user_id or count <= 0:
            return
        self.db.execute(
            "INSERT INTO ranking_daily(guild_id, user_id, day, messages, voice_seconds) VALUES(?,?,?, ?,0) "
            "ON CONFLICT(guild_id, user_id, day) DO UPDATE SET messages = messages + excluded.messages",
            (int(guild_id), int(user_id), str(day), int(count)),
        )

    def ranking_add_voice_seconds(self, guild_id, user_id, day: str, seconds: int) -> None:
        sec = int(seconds)
        if not guild_id or not user_id or sec <= 0:
            return
        self.db.execute(
            "INSERT INTO ranking_daily(guild_id, user_id, day, messages, voice_seconds) VALUES(?,?,?,0,?) "
            "ON CONFLICT(guild_id, user_id, day) DO UPDATE SET voice_seconds = voice_seconds + excluded.voice_seconds",
            (int(guild_id), int(user_id), str(day), sec),
        )

    def ranking_voice_start(self, guild_id, user_id, channel_id, joined_at: int | None = None) -> None:
        ts = int(time.time()) if joined_at is None else int(joined_at)
        self.db.execute(
            "INSERT INTO ranking_voice_sessions(guild_id, user_id, channel_id, joined_at) VALUES(?,?,?,?) "
            "ON CONFLICT(guild_id, user_id) DO UPDATE SET channel_id=excluded.channel_id, joined_at=excluded.joined_at",
            (int(guild_id), int(user_id), int(channel_id), ts),
        )

    def ranking_voice_get(self, guild_id, user_id) -> dict | None:
        row = self.db.execute(
            "SELECT * FROM ranking_voice_sessions WHERE guild_id=? AND user_id=?",
            (int(guild_id), int(user_id)),
        ).fetchone()
        return dict(row) if row else None

    def ranking_voice_delete(self, guild_id, user_id) -> dict | None:
        existing = self.ranking_voice_get(guild_id, user_id)
        if existing:
            self.db.execute(
                "DELETE FROM ranking_voice_sessions WHERE guild_id=? AND user_id=?",
                (int(guild_id), int(user_id)),
            )
        return existing

    def ranking_voice_sessions(self, guild_id=None) -> list[dict]:
        if guild_id is not None:
            rows = self.db.execute(
                "SELECT * FROM ranking_voice_sessions WHERE guild_id=?", (int(guild_id),)
            ).fetchall()
        else:
            rows = self.db.execute("SELECT * FROM ranking_voice_sessions").fetchall()
        return [dict(r) for r in rows]

    def ranking_voice_update_joined(
        self, guild_id, user_id, joined_at: int, channel_id: int | None = None
    ) -> None:
        if channel_id is not None:
            self.db.execute(
                "UPDATE ranking_voice_sessions SET joined_at=?, channel_id=? WHERE guild_id=? AND user_id=?",
                (int(joined_at), int(channel_id), int(guild_id), int(user_id)),
            )
        else:
            self.db.execute(
                "UPDATE ranking_voice_sessions SET joined_at=? WHERE guild_id=? AND user_id=?",
                (int(joined_at), int(guild_id), int(user_id)),
            )

    def ranking_query(
        self,
        guild_id,
        start_day: str,
        end_day: str,
        *,
        limit: int = 10,
        live_voice: dict[int, int] | None = None,
    ) -> dict:
        gid = int(guild_id)
        rows = self.db.execute(
            "SELECT user_id, SUM(messages) AS msgs, SUM(voice_seconds) AS vsec "
            "FROM ranking_daily WHERE guild_id=? AND day>=? AND day<=? GROUP BY user_id",
            (gid, str(start_day), str(end_day)),
        ).fetchall()
        msg_map: dict[int, int] = {}
        voice_map: dict[int, int] = {}
        for r in rows:
            uid = int(r["user_id"])
            m = int(r["msgs"] or 0)
            v = int(r["vsec"] or 0)
            if m > 0:
                msg_map[uid] = m
            if v > 0:
                voice_map[uid] = v
        if live_voice:
            for uid, extra in live_voice.items():
                sec = int(extra or 0)
                if sec > 0:
                    voice_map[int(uid)] = voice_map.get(int(uid), 0) + sec
        top_messages = sorted(msg_map.items(), key=lambda kv: (-kv[1], kv[0]))[: max(1, int(limit))]
        top_voice = sorted(voice_map.items(), key=lambda kv: (-kv[1], kv[0]))[: max(1, int(limit))]
        return {
            "top_messages": top_messages,
            "top_voice": top_voice,
            "total_messages": sum(msg_map.values()),
            "total_voice": sum(voice_map.values()),
            "active_message_users": len(msg_map),
            "active_voice_users": len(voice_map),
        }

    def ranking_reset(
        self,
        guild_id,
        *,
        start_day: str | None = None,
        end_day: str | None = None,
        now_ts: int | None = None,
    ) -> int:
        """Reinicia registros de `ranking_daily` del servidor (periodo o todo) y resetea el contador vivo de voz."""
        gid = int(guild_id)
        ts = int(time.time()) if now_ts is None else int(now_ts)
        if start_day and end_day:
            cur = self.db.execute(
                "DELETE FROM ranking_daily WHERE guild_id=? AND day>=? AND day<=?",
                (gid, str(start_day), str(end_day)),
            )
        else:
            cur = self.db.execute("DELETE FROM ranking_daily WHERE guild_id=?", (gid,))
        # Quienes sigan conectados en voz empiezan a contar desde cero a partir de `ts`
        self.db.execute(
            "UPDATE ranking_voice_sessions SET joined_at=? WHERE guild_id=?",
            (ts, gid),
        )
        return int(cur.rowcount or 0)

    # ------------------------------------------------------------------
    # Ranking de Bumps (/bump ranking · /ranking bump)
    # ------------------------------------------------------------------

    _BUMP_RANKING_COLUMNS = frozenset({
        "channel_id",
        "enabled",
        "weekly_enabled",
        "monthly_enabled",
        "weekly_day",
        "post_hour",
        "top_n",
        "embed_color",
        "title_weekly",
        "title_monthly",
        "description",
        "bumps_title",
        "footer_text",
        "thumbnail_url",
        "image_url",
        "medals",
        "show_timestamp",
        "last_weekly_key",
        "last_monthly_key",
        "live_mode",
        "live_message_id",
        "role_scope",
        "role_source",
        "role_top1_id",
        "role_top2_id",
        "role_top3_id",
        "role_holders",
        "role_rules",
        "notice_message_id",
        "notice_delete_at",
    })

    @staticmethod
    def _row_to_bump_ranking_cfg(row) -> dict | None:
        if row is None:
            return None
        d = dict(row)
        try:
            rh = json.loads(d.get("role_holders") or "{}")
            d["role_holders"] = {
                str(k): [int(u) for u in (v or []) if str(u).isdigit()]
                for k, v in (rh.items() if isinstance(rh, dict) else ())
            }
        except (ValueError, TypeError):
            d["role_holders"] = {}
        try:
            rr = json.loads(d.get("role_rules") or "{}")
            d["role_rules"] = rr if isinstance(rr, dict) else {}
        except (ValueError, TypeError):
            d["role_rules"] = {}
        return d

    def bump_ranking_config(self, guild_id) -> dict | None:
        if not guild_id:
            return None
        row = self.db.execute(
            "SELECT * FROM bump_ranking_configs WHERE guild_id=?", (int(guild_id),)
        ).fetchone()
        return self._row_to_bump_ranking_cfg(row)

    def bump_ranking_all_enabled(self) -> list[dict]:
        rows = self.db.execute(
            "SELECT * FROM bump_ranking_configs WHERE enabled=1 AND channel_id>0"
        ).fetchall()
        return [self._row_to_bump_ranking_cfg(r) for r in rows]

    def bump_ranking_upsert(self, guild_id, **fields) -> dict:
        gid = int(guild_id)
        now = int(time.time())
        clean = {}
        for k, v in fields.items():
            if k not in self._BUMP_RANKING_COLUMNS:
                raise ValueError(f"Campo de ranking de bumps no válido: {k}")
            if k == "role_holders":
                if isinstance(v, dict):
                    v = json.dumps(
                        {str(rk): sorted({int(u) for u in (uv or [])}) for rk, uv in v.items()}
                    )
                elif not isinstance(v, str):
                    v = "{}"
            elif k == "role_rules":
                if isinstance(v, dict):
                    v = json.dumps(v)
                elif not isinstance(v, str):
                    v = "{}"
            clean[k] = v
        if "role_rules" not in clean and any(
            k in clean for k in ("role_scope", "role_source", "role_top1_id", "role_top2_id", "role_top3_id")
        ):
            clean["role_rules"] = "{}"
        self.db.execute(
            "INSERT OR IGNORE INTO bump_ranking_configs(guild_id, updated_at) VALUES(?, ?)",
            (gid, now),
        )
        if clean:
            clean["updated_at"] = now
            sets = ", ".join(f"{k}=?" for k in clean)
            self.db.execute(
                f"UPDATE bump_ranking_configs SET {sets} WHERE guild_id=?",
                (*clean.values(), gid),
            )
        return self.bump_ranking_config(gid)

    def bump_ranking_reset_style(self, guild_id) -> dict:
        return self.bump_ranking_upsert(
            guild_id,
            embed_color=0xF0F0F0,
            title_weekly="",
            title_monthly="",
            description="",
            bumps_title="",
            footer_text="",
            thumbnail_url="server",
            image_url="",
            medals="",
            show_timestamp=1,
        )

    def bump_ranking_mark_posted(self, guild_id, kind: str, period_key: str) -> None:
        col = "last_weekly_key" if kind == "weekly" else "last_monthly_key"
        self.bump_ranking_upsert(guild_id, **{col: str(period_key)})

    def bump_ranking_query(
        self,
        guild_id,
        start_ts: int,
        end_ts: int,
        *,
        limit: int = 10,
    ) -> dict:
        gid = int(guild_id)
        rows = self.db.execute(
            "SELECT user_id, COUNT(*) AS cnt FROM bump_events "
            "WHERE guild_id=? AND ts>=? AND ts<=? GROUP BY user_id ORDER BY cnt DESC, MAX(ts) ASC",
            (gid, int(start_ts), int(end_ts)),
        ).fetchall()
        all_items = [(int(r["user_id"]), int(r["cnt"])) for r in rows if int(r["cnt"] or 0) > 0]
        top_bumps = all_items[: max(1, int(limit))]
        return {
            "top_bumps": top_bumps,
            "total_bumps": sum(v for _, v in all_items),
            "active_bumpers": len(all_items),
        }

    def bump_ranking_reset(
        self,
        guild_id,
        *,
        start_ts: int | None = None,
        end_ts: int | None = None,
    ) -> int:
        gid = int(guild_id)
        if start_ts is not None and end_ts is not None:
            cur = self.db.execute(
                "DELETE FROM bump_events WHERE guild_id=? AND ts>=? AND ts<=?",
                (gid, int(start_ts), int(end_ts)),
            )
        elif start_ts is not None:
            cur = self.db.execute(
                "DELETE FROM bump_events WHERE guild_id=? AND ts>=?",
                (gid, int(start_ts)),
            )
        else:
            cur = self.db.execute("DELETE FROM bump_events WHERE guild_id=?", (gid,))
        return int(cur.rowcount or 0)

    # ------------------------------------------------------------------
    # Roleplay (/roleplay) — contexto global + memoria personal
    # ------------------------------------------------------------------

    _ROLEPLAY_COLUMNS = frozenset({
        "enabled",
        "webhook_id",
        "webhook_token",
        "webhook_name",
        "avatar_url",
        "personality",
        "objective",
        "model_key",
        "created_by",
        "global_summary",
        "msg_count",
        "summary_at_count",
    })

    def roleplay_get(self, channel_id) -> dict | None:
        if not channel_id:
            return None
        row = self.db.execute(
            "SELECT * FROM roleplay_channels WHERE channel_id=?", (int(channel_id),)
        ).fetchone()
        return dict(row) if row else None

    def roleplay_list(self, guild_id) -> list[dict]:
        if not guild_id:
            return []
        rows = self.db.execute(
            "SELECT * FROM roleplay_channels WHERE guild_id=? ORDER BY created_at ASC, channel_id ASC",
            (int(guild_id),),
        ).fetchall()
        return [dict(r) for r in rows]

    def roleplay_upsert(self, channel_id, guild_id, **fields) -> dict:
        cid = int(channel_id)
        gid = int(guild_id)
        now = int(time.time())
        clean = {}
        for k, v in fields.items():
            if k not in self._ROLEPLAY_COLUMNS:
                raise ValueError(f"Campo de roleplay no válido: {k}")
            clean[k] = v
        self.db.execute(
            "INSERT OR IGNORE INTO roleplay_channels(channel_id, guild_id, created_at, updated_at) "
            "VALUES(?, ?, ?, ?)",
            (cid, gid, now, now),
        )
        clean["updated_at"] = now
        sets = ", ".join(f"{k}=?" for k in clean)
        self.db.execute(
            f"UPDATE roleplay_channels SET {sets} WHERE channel_id=?",
            (*clean.values(), cid),
        )
        return self.roleplay_get(cid)

    def roleplay_delete(self, channel_id) -> bool:
        cid = int(channel_id)
        cur = self.db.execute("DELETE FROM roleplay_channels WHERE channel_id=?", (cid,))
        self.db.execute("DELETE FROM roleplay_messages WHERE channel_id=?", (cid,))
        self.db.execute("DELETE FROM roleplay_user_memory WHERE channel_id=?", (cid,))
        return cur.rowcount > 0

    def roleplay_move_channel(self, old_channel_id, new_channel_id) -> dict | None:
        """Mueve un roleplay (config, historial y memoria personal) de `old_channel_id` a `new_channel_id`."""
        old_cid = int(old_channel_id)
        new_cid = int(new_channel_id)
        if old_cid == new_cid:
            return self.roleplay_get(new_cid)
        old_cfg = self.roleplay_get(old_cid)
        if old_cfg is None:
            return self.roleplay_get(new_cid)
        now = int(time.time())
        self.db.execute("BEGIN IMMEDIATE")
        try:
            # Limpia destino previo si existía para evitar colisiones de clave primaria
            self.db.execute("DELETE FROM roleplay_channels WHERE channel_id=?", (new_cid,))
            self.db.execute("DELETE FROM roleplay_messages WHERE channel_id=?", (new_cid,))
            self.db.execute("DELETE FROM roleplay_user_memory WHERE channel_id=?", (new_cid,))
            self.db.execute(
                "UPDATE roleplay_channels SET channel_id=?, webhook_id=0, webhook_token='', updated_at=? "
                "WHERE channel_id=?",
                (new_cid, now, old_cid),
            )
            self.db.execute(
                "UPDATE roleplay_messages SET channel_id=? WHERE channel_id=?", (new_cid, old_cid)
            )
            self.db.execute(
                "UPDATE roleplay_user_memory SET channel_id=? WHERE channel_id=?", (new_cid, old_cid)
            )
            self.db.execute("COMMIT")
        except BaseException:
            if self.db.in_transaction:
                self.db.execute("ROLLBACK")
            raise
        return self.roleplay_get(new_cid)

    def roleplay_add_message(
        self,
        channel_id,
        guild_id,
        author_id,
        author_name: str,
        role: str,
        content: str,
        *,
        keep: int = 60,
    ) -> int:
        cid = int(channel_id)
        now = int(time.time())
        clean_name = " ".join(str(author_name or "Usuario").split())[:60] or "Usuario"
        clean_text = str(content or "").strip()[:1600]
        if not clean_text:
            return 0
        cur = self.db.execute(
            "INSERT INTO roleplay_messages(channel_id, guild_id, author_id, author_name, role, content, ts) "
            "VALUES(?,?,?,?,?,?,?)",
            (cid, int(guild_id), int(author_id or 0), clean_name, str(role), clean_text, now),
        )
        if role == "user":
            self.db.execute(
                "UPDATE roleplay_channels SET msg_count = msg_count + 1, updated_at=? WHERE channel_id=?",
                (now, cid),
            )
        self.db.execute(
            "DELETE FROM roleplay_messages WHERE channel_id=? AND id NOT IN "
            "(SELECT id FROM roleplay_messages WHERE channel_id=? ORDER BY id DESC LIMIT ?)",
            (cid, cid, max(10, int(keep))),
        )
        return int(cur.lastrowid or 0)

    def roleplay_recent_messages(self, channel_id, *, limit: int = 18) -> list[dict]:
        rows = self.db.execute(
            "SELECT * FROM roleplay_messages WHERE channel_id=? ORDER BY id DESC LIMIT ?",
            (int(channel_id), max(1, int(limit))),
        ).fetchall()
        return [dict(r) for r in reversed(rows)]

    def roleplay_user_messages(self, channel_id, user_id, *, limit: int = 8) -> list[dict]:
        rows = self.db.execute(
            "SELECT * FROM roleplay_messages WHERE channel_id=? AND author_id=? ORDER BY id DESC LIMIT ?",
            (int(channel_id), int(user_id), max(1, int(limit))),
        ).fetchall()
        return [dict(r) for r in reversed(rows)]

    def roleplay_get_user_memory(self, channel_id, user_id) -> dict | None:
        row = self.db.execute(
            "SELECT * FROM roleplay_user_memory WHERE channel_id=? AND user_id=?",
            (int(channel_id), int(user_id)),
        ).fetchone()
        return dict(row) if row else None

    def roleplay_touch_user_memory(self, channel_id, user_id, display_name: str = "") -> dict:
        cid = int(channel_id)
        uid = int(user_id)
        now = int(time.time())
        clean_name = " ".join(str(display_name or "").split())[:60]
        self.db.execute(
            "INSERT INTO roleplay_user_memory(channel_id, user_id, display_name, notes, interactions, last_summary_at, updated_at) "
            "VALUES(?, ?, ?, '', 1, 0, ?) "
            "ON CONFLICT(channel_id, user_id) DO UPDATE SET "
            "display_name=CASE WHEN excluded.display_name != '' THEN excluded.display_name ELSE display_name END, "
            "interactions=interactions + 1, updated_at=excluded.updated_at",
            (cid, uid, clean_name, now),
        )
        self.mark_ai_user(uid)
        return self.roleplay_get_user_memory(cid, uid)

    def roleplay_save_user_memory(
        self, channel_id, user_id, notes: str, *, display_name: str | None = None, summarized_at: int | None = None
    ) -> None:
        cid = int(channel_id)
        uid = int(user_id)
        now = int(time.time())
        clean_notes = " ".join(str(notes or "").split())[:350]
        existing = self.roleplay_get_user_memory(cid, uid)
        if existing is None:
            self.db.execute(
                "INSERT INTO roleplay_user_memory(channel_id, user_id, display_name, notes, interactions, last_summary_at, updated_at) "
                "VALUES(?, ?, ?, ?, 1, ?, ?)",
                (cid, uid, (display_name or "")[:60], clean_notes, int(summarized_at or 1), now),
            )
            return
        last_s = int(summarized_at) if summarized_at is not None else int(existing.get("interactions") or 0)
        self.db.execute(
            "UPDATE roleplay_user_memory SET notes=?, last_summary_at=?, updated_at=?, "
            "display_name=COALESCE(NULLIF(?, ''), display_name) WHERE channel_id=? AND user_id=?",
            (clean_notes, last_s, now, (display_name or "")[:60], cid, uid),
        )

    def roleplay_user_count(self, channel_id) -> int:
        row = self.db.execute(
            "SELECT COUNT(*) FROM roleplay_user_memory WHERE channel_id=?", (int(channel_id),)
        ).fetchone()
        return int(row[0]) if row else 0

    def roleplay_reset_memory(self, channel_id, *, scope: str = "todo") -> None:
        cid = int(channel_id)
        if scope in ("global", "todo"):
            self.db.execute("DELETE FROM roleplay_messages WHERE channel_id=?", (cid,))
            self.db.execute(
                "UPDATE roleplay_channels SET global_summary='', msg_count=0, summary_at_count=0, updated_at=? "
                "WHERE channel_id=?",
                (int(time.time()), cid),
            )
        if scope in ("personal", "todo"):
            self.db.execute("DELETE FROM roleplay_user_memory WHERE channel_id=?", (cid,))

    # ------------------------------------------------------------------
    # Bienvenidas con IA (/bienvenida)
    # ------------------------------------------------------------------

    _WELCOME_COLUMNS = frozenset({
        "channel_id",
        "enabled",
        "webhook_id",
        "webhook_token",
        "webhook_name",
        "avatar_url",
        "personality",
        "extra_prompt",
        "sent_count",
    })

    def welcome_get(self, guild_id) -> dict | None:
        if not guild_id:
            return None
        row = self.db.execute(
            "SELECT * FROM welcome_configs WHERE guild_id=?", (int(guild_id),)
        ).fetchone()
        return dict(row) if row else None

    def welcome_upsert(self, guild_id, **fields) -> dict:
        gid = int(guild_id)
        now = int(time.time())
        clean = {}
        for k, v in fields.items():
            if k not in self._WELCOME_COLUMNS:
                raise ValueError(f"Campo de bienvenida no válido: {k}")
            clean[k] = v
        self.db.execute(
            "INSERT OR IGNORE INTO welcome_configs(guild_id, updated_at) VALUES(?, ?)",
            (gid, now),
        )
        if clean:
            clean["updated_at"] = now
            sets = ", ".join(f"{k}=?" for k in clean)
            self.db.execute(
                f"UPDATE welcome_configs SET {sets} WHERE guild_id=?",
                (*clean.values(), gid),
            )
        return self.welcome_get(gid)

    def welcome_inc_sent(self, guild_id) -> None:
        self.db.execute(
            "UPDATE welcome_configs SET sent_count = sent_count + 1, updated_at=? WHERE guild_id=?",
            (int(time.time()), int(guild_id)),
        )

    def welcome_delete(self, guild_id) -> bool:
        cur = self.db.execute("DELETE FROM welcome_configs WHERE guild_id=?", (int(guild_id),))
        return cur.rowcount > 0

    # ------------------------------------------------------------------
    # Logs de prompts por servidor (/logs)
    # ------------------------------------------------------------------

    _GUILD_LOG_COLUMNS = frozenset({
        "channel_id",
        "enabled",
        "webhook_id",
        "webhook_token",
    })

    def guild_log_get(self, guild_id) -> dict | None:
        if not guild_id:
            return None
        row = self.db.execute(
            "SELECT * FROM guild_log_configs WHERE guild_id=?", (int(guild_id),)
        ).fetchone()
        return dict(row) if row else None

    def guild_log_upsert(self, guild_id, **fields) -> dict:
        gid = int(guild_id)
        now = int(time.time())
        clean = {}
        for k, v in fields.items():
            if k not in self._GUILD_LOG_COLUMNS:
                raise ValueError(f"Campo de logs no válido: {k}")
            clean[k] = v
        self.db.execute(
            "INSERT OR IGNORE INTO guild_log_configs(guild_id, updated_at) VALUES(?, ?)",
            (gid, now),
        )
        if clean:
            clean["updated_at"] = now
            sets = ", ".join(f"{k}=?" for k in clean)
            self.db.execute(
                f"UPDATE guild_log_configs SET {sets} WHERE guild_id=?",
                (*clean.values(), gid),
            )
        return self.guild_log_get(gid)

    # ------------------------------------------------------------------
    # Registro de mensajes generados por la IA (para reply-to-AI + límite 10 min)
    # ------------------------------------------------------------------

    def record_ai_message(self, message_id: int, channel_id: int = 0, *, ts: int | None = None) -> None:
        mid = int(message_id or 0)
        if mid <= 0:
            return
        now = int(ts if ts is not None else time.time())
        cid = int(channel_id or 0)
        cache = getattr(self, "_ai_message_cache", None)
        if cache is None:
            cache = {}
            self._ai_message_cache = cache
        cache[mid] = now
        if len(cache) > 4000:
            cutoff = now - 86400
            for k in [k for k, v in cache.items() if v < cutoff]:
                cache.pop(k, None)
        self.db.execute(
            "INSERT OR REPLACE INTO ai_messages(message_id, channel_id, ts) VALUES(?, ?, ?)",
            (mid, cid, now),
        )
        # Limpieza periódica ligera (> 24 h)
        last_prune = getattr(self, "_ai_msg_last_prune", 0)
        if now - last_prune >= 3600:
            self._ai_msg_last_prune = now
            self.db.execute("DELETE FROM ai_messages WHERE ts < ?", (now - 86400,))

    def get_ai_message_ts(self, message_id: int) -> int | None:
        mid = int(message_id or 0)
        if mid <= 0:
            return None
        cache = getattr(self, "_ai_message_cache", None)
        if cache is not None and mid in cache:
            return int(cache[mid])
        row = self.db.execute(
            "SELECT ts FROM ai_messages WHERE message_id=?",
            (mid,),
        ).fetchone()
        if not row:
            return None
        ts_val = int(row["ts"])
        if cache is None:
            self._ai_message_cache = {mid: ts_val}
        else:
            cache[mid] = ts_val
        return ts_val

    # ------------------------------------------------------------------
    # BYOK cifrado en reposo (solo ciphertext autenticado AES-256-GCM)
    # ------------------------------------------------------------------

    def byok_get(self, user_id: int) -> dict | None:
        uid = int(user_id or 0)
        if uid <= 0:
            return None
        row = self.db.execute(
            "SELECT user_id, provider, model_id, key_ciphertext, key_hint, enabled, recent_models, updated_at "
            "FROM user_byok WHERE user_id=?",
            (uid,),
        ).fetchone()
        return dict(row) if row else None

    def byok_upsert(
        self,
        user_id: int,
        *,
        provider: str,
        model_id: str,
        key_ciphertext: str,
        key_hint: str,
        enabled: bool = True,
        recent_models: str = "[]",
    ) -> dict:
        uid = int(user_id)
        now = int(time.time())
        self.db.execute(
            "INSERT OR REPLACE INTO user_byok("
            "user_id, provider, model_id, key_ciphertext, key_hint, enabled, recent_models, updated_at"
            ") VALUES(?, ?, ?, ?, ?, ?, ?, ?)",
            (
                uid,
                str(provider).strip().lower(),
                str(model_id or "").strip()[:160],
                str(key_ciphertext),
                str(key_hint or "")[:32],
                1 if enabled else 0,
                str(recent_models or "[]"),
                now,
            ),
        )
        return self.byok_get(uid) or {}

    def byok_set_model(self, user_id: int, model_id: str, *, recent_models: str = "[]") -> bool:
        cur = self.db.execute(
            "UPDATE user_byok SET model_id=?, recent_models=?, updated_at=? WHERE user_id=?",
            (str(model_id or "").strip()[:160], str(recent_models or "[]"), int(time.time()), int(user_id)),
        )
        return cur.rowcount > 0

    def byok_set_enabled(self, user_id: int, enabled: bool) -> bool:
        cur = self.db.execute(
            "UPDATE user_byok SET enabled=?, updated_at=? WHERE user_id=?",
            (1 if enabled else 0, int(time.time()), int(user_id)),
        )
        return cur.rowcount > 0

    def byok_delete(self, user_id: int) -> bool:
        cur = self.db.execute("DELETE FROM user_byok WHERE user_id=?", (int(user_id),))
        return cur.rowcount > 0

    # ------------------------------------------------------------------
    # Blacklist permanente de enlaces ilegales detectados (/screenshot)
    # ------------------------------------------------------------------

    @staticmethod
    def _url_fingerprint(url: str) -> tuple[str, str]:
        import hashlib
        from urllib.parse import urlsplit

        raw = str(url or "").strip().lower().rstrip("/")
        parts = urlsplit(raw)
        host = (parts.hostname or "").strip().lower().rstrip(".")
        canon = f"{host}{parts.path or ''}" + (f"?{parts.query}" if parts.query else "")
        h = hashlib.sha256(canon.encode("utf-8")).hexdigest()
        return h, host

    def blocked_url_add(
        self,
        url: str,
        *,
        category: str,
        severe: bool = False,
        reported_by: int = 0,
    ) -> None:
        h, host = self._url_fingerprint(url)
        if not host:
            return
        now = int(time.time())
        self.db.execute(
            "INSERT OR REPLACE INTO blocked_urls(url_hash, host, category, severe, reported_by, ts) "
            "VALUES(?, ?, ?, ?, ?, ?)",
            (h, host, str(category or "illegal")[:120], 1 if severe else 0, int(reported_by or 0), now),
        )

    def blocked_url_check(self, url: str) -> dict | None:
        """Devuelve el registro si la URL exacta está en blacklist, o si el host `.onion` tuvo bloqueo severo."""
        h, host = self._url_fingerprint(url)
        if not host:
            return None
        row = self.db.execute(
            "SELECT url_hash, host, category, severe, reported_by, ts FROM blocked_urls WHERE url_hash=?",
            (h,),
        ).fetchone()
        if row:
            return dict(row)
        if host.endswith(".onion"):
            row_host = self.db.execute(
                "SELECT url_hash, host, category, severe, reported_by, ts FROM blocked_urls "
                "WHERE host=? AND severe=1 LIMIT 1",
                (host,),
            ).fetchone()
            if row_host:
                return dict(row_host)
        return None

    # ------------------------------------------------------------------
    # Control de acceso temporal a generación de imagen/vídeo/GIF por servidor
    # ------------------------------------------------------------------

    def is_guild_media_enabled(self, guild_id: int | None) -> bool:
        """True por defecto para todos los servidores; solo False si un admin lo desactivó explícitamente."""
        gid = int(guild_id or 0)
        if gid <= 0:
            return True
        row = self.db.execute(
            "SELECT enabled FROM guild_media_access WHERE guild_id=?",
            (gid,),
        ).fetchone()
        if row is None:
            return True
        return int(row["enabled"] or 0) == 1

    def set_guild_media_enabled(
        self,
        guild_id: int,
        enabled: bool,
        *,
        by_uid: int = 0,
        note: str = "",
    ) -> dict:
        gid = int(guild_id)
        now = int(time.time())
        clean_note = str(note or "").strip()[:240]
        self.db.execute(
            "INSERT OR REPLACE INTO guild_media_access(guild_id, enabled, updated_by, updated_at, note) "
            "VALUES(?, ?, ?, ?, ?)",
            (gid, 1 if enabled else 0, int(by_uid or 0), now, clean_note),
        )
        return {
            "guild_id": gid,
            "enabled": bool(enabled),
            "updated_by": int(by_uid or 0),
            "updated_at": now,
            "note": clean_note,
        }

    def list_media_enabled_guilds(self) -> list[dict]:
        rows = self.db.execute(
            "SELECT guild_id, enabled, updated_by, updated_at, note "
            "FROM guild_media_access WHERE enabled=1 ORDER BY updated_at DESC"
        ).fetchall()
        return [dict(r) for r in rows]

    # ------------------------------------------------------------------
    # Excepción oculta Skyoe: Frontier (Haiku 5.5 / GPT-6 Luna) 10/24h
    # ------------------------------------------------------------------

    def skyoe_frontier_used(
        self,
        user_id: int,
        guild_id: int,
        *,
        window_seconds: int = 86400,
    ) -> int:
        cutoff = int(time.time()) - max(60, int(window_seconds))
        row = self.db.execute(
            "SELECT COUNT(*) FROM skyoe_frontier_events "
            "WHERE user_id=? AND guild_id=? AND ts>=?",
            (int(user_id), int(guild_id), cutoff),
        ).fetchone()
        return int(row[0] or 0) if row else 0

    def skyoe_frontier_record(self, user_id: int, guild_id: int, model_key: str) -> None:
        now = int(time.time())
        self.db.execute(
            "INSERT INTO skyoe_frontier_events(user_id, guild_id, model_key, ts) "
            "VALUES(?, ?, ?, ?)",
            (int(user_id), int(guild_id), str(model_key or "")[:120], now),
        )
        # Limpieza oportunista de eventos antiguos (> 48 h)
        self.db.execute(
            "DELETE FROM skyoe_frontier_events WHERE ts < ?",
            (now - 172800,),
        )

    # ------------------------------------------------------------------
    # Rangos personales (freemium/basic/premium/ultra) y de servidor (none/pro/max)
    # ------------------------------------------------------------------

    def user_tier(self, uid: int) -> str:
        from .config import normalize_tier

        u = self.user(uid)
        raw = str(u.get("tier") or "").strip().lower()
        if raw in ("basic", "premium", "ultra"):
            return raw
        if int(uid) in self.admins or int(uid) in self.premium_ids or bool(u.get("premium")):
            return "premium"
        return normalize_tier(raw)

    def set_user_tier(self, uid: int, tier: str) -> str:
        from .config import normalize_tier

        clean = normalize_tier(tier)
        prem_flag = 1 if clean in ("premium", "ultra") else 0
        self.set_user(int(uid), tier=clean, premium=prem_flag)
        return clean

    def guild_tier(self, guild_id: int | None) -> str:
        from .config import normalize_server_tier

        gid = int(guild_id or 0)
        if gid <= 0:
            return "none"
        row = self.db.execute(
            "SELECT tier FROM guild_tiers WHERE guild_id=?",
            (gid,),
        ).fetchone()
        return normalize_server_tier(row["tier"] if row else "none")

    def set_guild_tier(
        self,
        guild_id: int,
        tier: str,
        *,
        by_uid: int = 0,
        note: str = "",
    ) -> dict:
        from .config import normalize_server_tier

        gid = int(guild_id)
        clean = normalize_server_tier(tier)
        now = int(time.time())
        clean_note = str(note or "").strip()[:240]
        self.db.execute(
            "INSERT OR REPLACE INTO guild_tiers(guild_id, tier, updated_by, updated_at, note) "
            "VALUES(?, ?, ?, ?, ?)",
            (gid, clean, int(by_uid or 0), now, clean_note),
        )
        if clean in ("pro", "max"):
            self.set_guild_media_enabled(gid, True, by_uid=by_uid, note=clean_note or f"server tier {clean}")
        return {
            "guild_id": gid,
            "tier": clean,
            "updated_by": int(by_uid or 0),
            "updated_at": now,
            "note": clean_note,
        }

    def list_guild_tiers(self) -> list[dict]:
        rows = self.db.execute(
            "SELECT guild_id, tier, updated_by, updated_at, note "
            "FROM guild_tiers WHERE tier != 'none' ORDER BY updated_at DESC"
        ).fetchall()
        return [dict(r) for r in rows]
