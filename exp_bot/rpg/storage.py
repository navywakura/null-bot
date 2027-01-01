"""SQLite WAL atomic storage layer for Null v2.4.2 RPG & Economy (`data/rpg.sqlite3`)."""

from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator, Union

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS global_users (
    user_id INTEGER PRIMARY KEY,
    credits INTEGER NOT NULL DEFAULT 0,
    shards INTEGER NOT NULL DEFAULT 0,
    xp INTEGER NOT NULL DEFAULT 0,
    chat_activity_xp INTEGER NOT NULL DEFAULT 0,
    level INTEGER NOT NULL DEFAULT 1,
    daily_streak INTEGER NOT NULL DEFAULT 0,
    last_daily_at INTEGER NOT NULL DEFAULT 0,
    active_pet_id INTEGER,
    equipped_bg TEXT NOT NULL DEFAULT 'bg_default',
    equipped_badge TEXT,
    card_accent_hex TEXT NOT NULL DEFAULT '',
    card_dark_mode INTEGER NOT NULL DEFAULT 0,
    equipped_badges_json TEXT NOT NULL DEFAULT '[]',
    custom_bg_path TEXT NOT NULL DEFAULT '',
    pvp_elo INTEGER NOT NULL DEFAULT 1000,
    pvp_wins INTEGER NOT NULL DEFAULT 0,
    pvp_losses INTEGER NOT NULL DEFAULT 0,
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS daily_quests (
    user_id INTEGER NOT NULL,
    utc_date TEXT NOT NULL,
    slot_idx INTEGER NOT NULL,
    quest_key TEXT NOT NULL,
    target INTEGER NOT NULL,
    progress INTEGER NOT NULL DEFAULT 0,
    reward_credits INTEGER NOT NULL DEFAULT 0,
    reward_shards INTEGER NOT NULL DEFAULT 0,
    claimed INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (user_id, utc_date, slot_idx),
    FOREIGN KEY (user_id) REFERENCES global_users(user_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS fish_inventory (
    user_id INTEGER NOT NULL,
    fish_id TEXT NOT NULL,
    qty INTEGER NOT NULL DEFAULT 0,
    first_caught_at INTEGER NOT NULL,
    PRIMARY KEY (user_id, fish_id),
    FOREIGN KEY (user_id) REFERENCES global_users(user_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS fish_rare_dex (
    user_id INTEGER NOT NULL,
    fish_id TEXT NOT NULL,
    caught_at INTEGER NOT NULL,
    best_weight_g INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (user_id, fish_id),
    FOREIGN KEY (user_id) REFERENCES global_users(user_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS mine_inventory (
    user_id INTEGER NOT NULL,
    ore_id TEXT NOT NULL,
    qty INTEGER NOT NULL DEFAULT 0,
    first_mined_at INTEGER NOT NULL,
    PRIMARY KEY (user_id, ore_id),
    FOREIGN KEY (user_id) REFERENCES global_users(user_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS mine_rare_dex (
    user_id INTEGER NOT NULL,
    ore_id TEXT NOT NULL,
    mined_at INTEGER NOT NULL,
    best_weight_g INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (user_id, ore_id),
    FOREIGN KEY (user_id) REFERENCES global_users(user_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS pets (
    pet_id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    species_id TEXT NOT NULL,
    nickname TEXT NOT NULL DEFAULT '',
    rarity TEXT NOT NULL,
    level INTEGER NOT NULL DEFAULT 1,
    xp INTEGER NOT NULL DEFAULT 0,
    affection INTEGER NOT NULL DEFAULT 80,
    hunger INTEGER NOT NULL DEFAULT 80,
    hygiene INTEGER NOT NULL DEFAULT 80,
    stat_atk INTEGER NOT NULL,
    stat_def INTEGER NOT NULL,
    stat_hunt INTEGER NOT NULL,
    stat_res INTEGER NOT NULL,
    stat_points INTEGER NOT NULL DEFAULT 0,
    visual_variant TEXT NOT NULL DEFAULT 'normal',
    custom_avatar_path TEXT NOT NULL DEFAULT '',
    last_care_at INTEGER NOT NULL,
    created_at INTEGER NOT NULL,
    FOREIGN KEY (user_id) REFERENCES global_users(user_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_pets_user ON pets (user_id);

CREATE TABLE IF NOT EXISTS pet_eggs (
    egg_id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    egg_type TEXT NOT NULL,
    started_at INTEGER NOT NULL,
    hatch_at INTEGER NOT NULL,
    hatched INTEGER NOT NULL DEFAULT 0,
    FOREIGN KEY (user_id) REFERENCES global_users(user_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_pet_eggs_user ON pet_eggs (user_id, hatched);

CREATE TABLE IF NOT EXISTS pet_explorations (
    exploration_id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    pet_id INTEGER NOT NULL,
    zone_id TEXT NOT NULL,
    started_at INTEGER NOT NULL,
    ends_at INTEGER NOT NULL,
    claimed INTEGER NOT NULL DEFAULT 0,
    notify_channel_id INTEGER NOT NULL DEFAULT 0,
    notified INTEGER NOT NULL DEFAULT 0,
    FOREIGN KEY (user_id) REFERENCES global_users(user_id) ON DELETE CASCADE,
    FOREIGN KEY (pet_id) REFERENCES pets(pet_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_pet_explorations_user ON pet_explorations (user_id, claimed, ends_at);

CREATE TABLE IF NOT EXISTS global_inventory (
    user_id INTEGER NOT NULL,
    item_id TEXT NOT NULL,
    qty INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (user_id, item_id),
    FOREIGN KEY (user_id) REFERENCES global_users(user_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS guild_eco_settings (
    guild_id INTEGER PRIMARY KEY,
    enabled INTEGER NOT NULL DEFAULT 0,
    currency_name TEXT NOT NULL DEFAULT 'Coins',
    currency_symbol TEXT NOT NULL DEFAULT '$',
    starting_cash INTEGER NOT NULL DEFAULT 500,
    work_min INTEGER NOT NULL DEFAULT 60,
    work_max INTEGER NOT NULL DEFAULT 180,
    work_cd INTEGER NOT NULL DEFAULT 1800,
    adv_min INTEGER NOT NULL DEFAULT 120,
    adv_max INTEGER NOT NULL DEFAULT 400,
    adv_cd INTEGER NOT NULL DEFAULT 3600,
    crime_min INTEGER NOT NULL DEFAULT 200,
    crime_max INTEGER NOT NULL DEFAULT 650,
    crime_fine_pct REAL NOT NULL DEFAULT 0.25,
    crime_fail_rate REAL NOT NULL DEFAULT 0.45,
    crime_cd INTEGER NOT NULL DEFAULT 3600,
    rob_cd INTEGER NOT NULL DEFAULT 5400,
    rob_fine_pct REAL NOT NULL DEFAULT 0.20,
    rob_fail_rate REAL NOT NULL DEFAULT 0.50,
    levelup_card_enabled INTEGER NOT NULL DEFAULT 1,
    levelup_channel_id INTEGER,
    custom_work_texts_json TEXT NOT NULL DEFAULT '[]',
    custom_crime_texts_json TEXT NOT NULL DEFAULT '[]',
    xp_boost_channels_json TEXT NOT NULL DEFAULT '[]',
    xp_boost_mult REAL NOT NULL DEFAULT 1.0,
    xp_weekend_mult REAL NOT NULL DEFAULT 1.0,
    global_xp_enabled INTEGER NOT NULL DEFAULT 1,
    server_xp_enabled INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS guild_users (
    guild_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    cash INTEGER NOT NULL DEFAULT 0,
    bank INTEGER NOT NULL DEFAULT 0,
    server_xp INTEGER NOT NULL DEFAULT 0,
    server_level INTEGER NOT NULL DEFAULT 1,
    last_work_at INTEGER NOT NULL DEFAULT 0,
    last_adv_at INTEGER NOT NULL DEFAULT 0,
    last_crime_at INTEGER NOT NULL DEFAULT 0,
    last_rob_at INTEGER NOT NULL DEFAULT 0,
    last_income_at INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (guild_id, user_id),
    FOREIGN KEY (guild_id) REFERENCES guild_eco_settings(guild_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_guild_users_xp ON guild_users (guild_id, server_xp DESC);
CREATE INDEX IF NOT EXISTS idx_guild_users_wealth ON guild_users (guild_id, cash DESC, bank DESC);

CREATE TABLE IF NOT EXISTS guild_role_incomes (
    guild_id INTEGER NOT NULL,
    role_id INTEGER NOT NULL,
    amount INTEGER NOT NULL,
    cooldown_sec INTEGER NOT NULL DEFAULT 86400,
    PRIMARY KEY (guild_id, role_id),
    FOREIGN KEY (guild_id) REFERENCES guild_eco_settings(guild_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS guild_level_roles (
    guild_id INTEGER NOT NULL,
    level INTEGER NOT NULL,
    role_id INTEGER NOT NULL,
    PRIMARY KEY (guild_id, level),
    FOREIGN KEY (guild_id) REFERENCES guild_eco_settings(guild_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS guild_shop_items (
    item_id INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id INTEGER NOT NULL,
    name TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    price INTEGER NOT NULL,
    role_id INTEGER,
    stock INTEGER,
    usable INTEGER NOT NULL DEFAULT 0,
    created_by INTEGER NOT NULL DEFAULT 0,
    created_at INTEGER NOT NULL,
    FOREIGN KEY (guild_id) REFERENCES guild_eco_settings(guild_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_guild_shop_guild ON guild_shop_items (guild_id);

CREATE TABLE IF NOT EXISTS guild_inventory (
    guild_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    item_id INTEGER NOT NULL,
    qty INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (guild_id, user_id, item_id),
    FOREIGN KEY (guild_id) REFERENCES guild_eco_settings(guild_id) ON DELETE CASCADE,
    FOREIGN KEY (item_id) REFERENCES guild_shop_items(item_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS global_casino_daily (
    user_id INTEGER NOT NULL,
    utc_date TEXT NOT NULL,
    wagered INTEGER NOT NULL DEFAULT 0,
    net_won INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (user_id, utc_date),
    FOREIGN KEY (user_id) REFERENCES global_users(user_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS cooldowns (
    scope_key TEXT NOT NULL,
    user_id INTEGER NOT NULL,
    action TEXT NOT NULL,
    ready_at INTEGER NOT NULL,
    PRIMARY KEY (scope_key, user_id, action)
);

CREATE TABLE IF NOT EXISTS rpg_bans (
    user_id INTEGER PRIMARY KEY,
    reason TEXT NOT NULL DEFAULT '',
    banned_by INTEGER NOT NULL DEFAULT 0,
    banned_at INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_global_users_xp ON global_users (xp DESC);
CREATE INDEX IF NOT EXISTS idx_global_users_chat_xp ON global_users (chat_activity_xp DESC);
CREATE INDEX IF NOT EXISTS idx_global_users_elo ON global_users (pvp_elo DESC);
"""


def _row_to_dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
    return dict(row) if row is not None else None


class RpgStorage:
    """Persistent SQLite WAL store for Null RPG & Hybrid Economy.

    Uses explicit `BEGIN IMMEDIATE` transactions (via `transaction()`) for all
    balance/item/bet/transfer mutations to prevent double-spend race conditions.
    """

    def __init__(self, path: Union[Path, str] = "data/rpg.sqlite3") -> None:
        self.path = Path(path)
        self._is_memory = str(path) == ":memory:"
        if not self._is_memory:
            self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        self._lock = threading.RLock()
        self._tx_depth = 0
        self._conn = sqlite3.connect(
            str(self.path),
            timeout=5.0,
            isolation_level=None,
            check_same_thread=False,
        )
        self._conn.row_factory = sqlite3.Row
        if not self._is_memory and self.path.exists():
            try:
                os.chmod(self.path, 0o600)
            except OSError:
                pass
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL;")
            self._conn.execute("PRAGMA foreign_keys=ON;")
            self._conn.execute("PRAGMA busy_timeout=5000;")
            self._conn.execute("PRAGMA synchronous=NORMAL;")
            self._conn.executescript(SCHEMA_SQL)
            self._migrate_schema()

    def _table_columns(self, table_name: str) -> set[str]:
        return {
            str(r["name"])
            for r in self._conn.execute(f"PRAGMA table_info({table_name})").fetchall()
        }

    def _migrate_schema(self) -> None:
        # 1. global_users visual customization columns
        g_cols = self._table_columns("global_users")
        for col_name, col_ddl in (
            ("card_accent_hex", "TEXT NOT NULL DEFAULT ''"),
            ("card_dark_mode", "INTEGER NOT NULL DEFAULT 0"),
            ("equipped_badges_json", "TEXT NOT NULL DEFAULT '[]'"),
            ("custom_bg_path", "TEXT NOT NULL DEFAULT ''"),
        ):
            if col_name not in g_cols:
                self._conn.execute(f"ALTER TABLE global_users ADD COLUMN {col_name} {col_ddl}")

        # Sync legacy single `equipped_badge` into `equipped_badges_json` when empty
        legacy_badges = self._conn.execute(
            """
            SELECT user_id, equipped_badge FROM global_users
            WHERE equipped_badge IS NOT NULL AND equipped_badge != ''
              AND (equipped_badges_json = '[]' OR equipped_badges_json = '')
            """
        ).fetchall()
        if legacy_badges:
            with self.transaction() as con:
                for row in legacy_badges:
                    con.execute(
                        "UPDATE global_users SET equipped_badges_json = ? WHERE user_id = ?",
                        (json.dumps([str(row["equipped_badge"])]), int(row["user_id"])),
                    )

        # 2. pets visual variant & custom avatar columns
        p_cols = self._table_columns("pets")
        for col_name, col_ddl in (
            ("visual_variant", "TEXT NOT NULL DEFAULT 'normal'"),
            ("custom_avatar_path", "TEXT NOT NULL DEFAULT ''"),
        ):
            if col_name not in p_cols:
                self._conn.execute(f"ALTER TABLE pets ADD COLUMN {col_name} {col_ddl}")

        # 3. guild_eco_settings `[MAX]` custom lore & local server XP boost columns
        gs_cols = self._table_columns("guild_eco_settings")
        for col_name, col_ddl in (
            ("custom_work_texts_json", "TEXT NOT NULL DEFAULT '[]'"),
            ("custom_crime_texts_json", "TEXT NOT NULL DEFAULT '[]'"),
            ("xp_boost_channels_json", "TEXT NOT NULL DEFAULT '[]'"),
            ("xp_boost_mult", "REAL NOT NULL DEFAULT 1.0"),
            ("xp_weekend_mult", "REAL NOT NULL DEFAULT 1.0"),
            ("global_xp_enabled", "INTEGER NOT NULL DEFAULT 1"),
            ("server_xp_enabled", "INTEGER NOT NULL DEFAULT 1"),
        ):
            if col_name not in gs_cols:
                self._conn.execute(
                    f"ALTER TABLE guild_eco_settings ADD COLUMN {col_name} {col_ddl}"
                )

        # 4. pet_explorations migration -> multi-row concurrent explorations (`exploration_id`)
        e_cols = self._table_columns("pet_explorations")
        if "notify_channel_id" not in e_cols:
            self._conn.execute(
                "ALTER TABLE pet_explorations ADD COLUMN notify_channel_id INTEGER NOT NULL DEFAULT 0"
            )
        if "notified" not in e_cols:
            self._conn.execute(
                "ALTER TABLE pet_explorations ADD COLUMN notified INTEGER NOT NULL DEFAULT 0"
            )
        if "exploration_id" not in e_cols:
            self._conn.execute("PRAGMA foreign_keys=OFF;")
            try:
                with self.transaction() as con:
                    con.execute(
                        """
                        CREATE TABLE pet_explorations_new (
                            exploration_id INTEGER PRIMARY KEY AUTOINCREMENT,
                            user_id INTEGER NOT NULL,
                            pet_id INTEGER NOT NULL,
                            zone_id TEXT NOT NULL,
                            started_at INTEGER NOT NULL,
                            ends_at INTEGER NOT NULL,
                            claimed INTEGER NOT NULL DEFAULT 0,
                            notify_channel_id INTEGER NOT NULL DEFAULT 0,
                            notified INTEGER NOT NULL DEFAULT 0,
                            FOREIGN KEY (user_id) REFERENCES global_users(user_id) ON DELETE CASCADE,
                            FOREIGN KEY (pet_id) REFERENCES pets(pet_id) ON DELETE CASCADE
                        )
                        """
                    )
                    con.execute(
                        """
                        INSERT INTO pet_explorations_new (
                            user_id, pet_id, zone_id, started_at, ends_at,
                            claimed, notify_channel_id, notified
                        )
                        SELECT
                            user_id, pet_id, zone_id, started_at, ends_at,
                            COALESCE(claimed, 0), COALESCE(notify_channel_id, 0), COALESCE(notified, 0)
                        FROM pet_explorations
                        ORDER BY started_at ASC, user_id ASC
                        """
                    )
                    con.execute("DROP TABLE pet_explorations")
                    con.execute("ALTER TABLE pet_explorations_new RENAME TO pet_explorations")
            finally:
                self._conn.execute("PRAGMA foreign_keys=ON;")
        self._conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_pet_explorations_user "
            "ON pet_explorations (user_id, claimed, ends_at)"
        )

    @property
    def conn(self) -> sqlite3.Connection:
        return self._conn

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """Atomic `BEGIN IMMEDIATE` context manager with safe re-entrant savepoints."""
        with self._lock:
            if self._tx_depth == 0:
                self._conn.execute("BEGIN IMMEDIATE")
                self._tx_depth += 1
                try:
                    yield self._conn
                except BaseException:
                    self._tx_depth -= 1
                    try:
                        self._conn.execute("ROLLBACK")
                    except sqlite3.Error:
                        pass
                    raise
                else:
                    self._tx_depth -= 1
                    self._conn.execute("COMMIT")
            else:
                sp = f"rpg_sp_{self._tx_depth}"
                self._conn.execute(f"SAVEPOINT {sp}")
                self._tx_depth += 1
                try:
                    yield self._conn
                except BaseException:
                    self._tx_depth -= 1
                    try:
                        self._conn.execute(f"ROLLBACK TO SAVEPOINT {sp}")
                        self._conn.execute(f"RELEASE SAVEPOINT {sp}")
                    except sqlite3.Error:
                        pass
                    raise
                else:
                    self._tx_depth -= 1
                    self._conn.execute(f"RELEASE SAVEPOINT {sp}")

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def __enter__(self) -> "RpgStorage":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    # ------------------------------------------------------------------
    # Global Layer Primitives (`user_id` scope)
    # ------------------------------------------------------------------

    def ensure_global_user(self, user_id: int, *, now: int | None = None) -> dict[str, Any]:
        uid = int(user_id)
        ts = int(now if now is not None else time.time())
        with self.transaction() as con:
            con.execute(
                """
                INSERT OR IGNORE INTO global_users (user_id, created_at, updated_at)
                VALUES (?, ?, ?)
                """,
                (uid, ts, ts),
            )
            row = con.execute("SELECT * FROM global_users WHERE user_id = ?", (uid,)).fetchone()
            assert row is not None
            return dict(row)

    def get_global_user(self, user_id: int) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM global_users WHERE user_id = ?",
                (int(user_id),),
            ).fetchone()
            return _row_to_dict(row)

    # ------------------------------------------------------------------
    # Local Guild Sandbox Layer Primitives (`(guild_id, user_id)` scope)
    # ------------------------------------------------------------------

    def ensure_guild_settings(self, guild_id: int) -> dict[str, Any]:
        gid = int(guild_id)
        with self.transaction() as con:
            con.execute(
                "INSERT OR IGNORE INTO guild_eco_settings (guild_id) VALUES (?)",
                (gid,),
            )
            row = con.execute(
                "SELECT * FROM guild_eco_settings WHERE guild_id = ?",
                (gid,),
            ).fetchone()
            assert row is not None
            return dict(row)

    def get_guild_settings(self, guild_id: int) -> dict[str, Any]:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM guild_eco_settings WHERE guild_id = ?",
                (int(guild_id),),
            ).fetchone()
            if row is not None:
                return dict(row)
        return self.ensure_guild_settings(guild_id)

    def ensure_guild_user(self, guild_id: int, user_id: int) -> dict[str, Any]:
        gid = int(guild_id)
        uid = int(user_id)
        with self.transaction() as con:
            con.execute(
                "INSERT OR IGNORE INTO guild_eco_settings (guild_id) VALUES (?)",
                (gid,),
            )
            settings = con.execute(
                "SELECT starting_cash FROM guild_eco_settings WHERE guild_id = ?",
                (gid,),
            ).fetchone()
            starting_cash = int(settings["starting_cash"]) if settings else 500
            con.execute(
                """
                INSERT OR IGNORE INTO guild_users (guild_id, user_id, cash)
                VALUES (?, ?, ?)
                """,
                (gid, uid, starting_cash),
            )
            row = con.execute(
                "SELECT * FROM guild_users WHERE guild_id = ? AND user_id = ?",
                (gid, uid),
            ).fetchone()
            assert row is not None
            return dict(row)

    def get_guild_user(self, guild_id: int, user_id: int) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM guild_users WHERE guild_id = ? AND user_id = ?",
                (int(guild_id), int(user_id)),
            ).fetchone()
            return _row_to_dict(row)

    # ------------------------------------------------------------------
    # Cooldowns
    # ------------------------------------------------------------------

    def get_cooldown_remaining(
        self,
        scope_key: str,
        user_id: int,
        action: str,
        *,
        now: int | None = None,
    ) -> int:
        ts = int(now if now is not None else time.time())
        with self._lock:
            row = self._conn.execute(
                "SELECT ready_at FROM cooldowns WHERE scope_key = ? AND user_id = ? AND action = ?",
                (str(scope_key), int(user_id), str(action)),
            ).fetchone()
            if row is None:
                return 0
            return max(0, int(row["ready_at"]) - ts)

    def set_cooldown(
        self,
        scope_key: str,
        user_id: int,
        action: str,
        duration_seconds: int,
        *,
        now: int | None = None,
    ) -> int:
        ts = int(now if now is not None else time.time())
        ready_at = ts + max(0, int(duration_seconds))
        with self.transaction() as con:
            con.execute(
                """
                INSERT INTO cooldowns (scope_key, user_id, action, ready_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(scope_key, user_id, action) DO UPDATE SET ready_at = excluded.ready_at
                """,
                (str(scope_key), int(user_id), str(action), ready_at),
            )
        return ready_at

    # ------------------------------------------------------------------
    # Inventory Helpers
    # ------------------------------------------------------------------

    def add_global_item(self, user_id: int, item_id: str, qty: int = 1) -> int:
        uid = int(user_id)
        if isinstance(qty, bool):
            raise ValueError("qty must be an integer, not bool")
        amount = int(qty)
        if amount <= 0:
            raise ValueError("qty must be positive")
        clean_id = str(item_id or "").strip()
        if not clean_id:
            raise ValueError("item_id must not be empty")
        with self.transaction() as con:
            self.ensure_global_user(uid)
            con.execute(
                """
                INSERT INTO global_inventory (user_id, item_id, qty)
                VALUES (?, ?, ?)
                ON CONFLICT(user_id, item_id) DO UPDATE SET qty = qty + excluded.qty
                """,
                (uid, clean_id, amount),
            )
            row = con.execute(
                "SELECT qty FROM global_inventory WHERE user_id = ? AND item_id = ?",
                (uid, clean_id),
            ).fetchone()
            return int(row["qty"]) if row else 0

    def consume_global_item(self, user_id: int, item_id: str, qty: int = 1) -> bool:
        uid = int(user_id)
        if isinstance(qty, bool):
            raise ValueError("qty must be an integer, not bool")
        amount = int(qty)
        if amount <= 0:
            raise ValueError("qty must be positive")
        clean_id = str(item_id or "").strip()
        if not clean_id:
            return False
        with self.transaction() as con:
            row = con.execute(
                "SELECT qty FROM global_inventory WHERE user_id = ? AND item_id = ?",
                (uid, clean_id),
            ).fetchone()
            if row is None or int(row["qty"]) < amount:
                return False
            remaining = int(row["qty"]) - amount
            if remaining <= 0:
                con.execute(
                    "DELETE FROM global_inventory WHERE user_id = ? AND item_id = ?",
                    (uid, clean_id),
                )
            else:
                con.execute(
                    "UPDATE global_inventory SET qty = ? WHERE user_id = ? AND item_id = ?",
                    (remaining, uid, clean_id),
                )
            return True

    def get_global_inventory(self, user_id: int) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT item_id, qty FROM global_inventory WHERE user_id = ? AND qty > 0 ORDER BY item_id ASC",
                (int(user_id),),
            ).fetchall()
            return [dict(r) for r in rows]

    def has_global_item(self, user_id: int, item_id: str, qty: int = 1) -> bool:
        clean_id = str(item_id or "").strip()
        if not clean_id or int(qty) <= 0:
            return False
        with self._lock:
            row = self._conn.execute(
                "SELECT qty FROM global_inventory WHERE user_id = ? AND item_id = ?",
                (int(user_id), clean_id),
            ).fetchone()
            return row is not None and int(row["qty"]) >= int(qty)

    # ------------------------------------------------------------------
    # Global RPG Bans (NullAdmin moderation)
    # ------------------------------------------------------------------

    def get_rpg_ban(self, user_id: int) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT user_id, reason, banned_by, banned_at FROM rpg_bans WHERE user_id = ?",
                (int(user_id),),
            ).fetchone()
            return _row_to_dict(row)

    def set_rpg_ban(
        self,
        user_id: int,
        reason: str = "",
        *,
        banned_by: int = 0,
        now: int | None = None,
    ) -> dict[str, Any]:
        uid = int(user_id)
        ts = int(now if now is not None else time.time())
        clean_reason = str(reason or "").strip()[:240]
        with self.transaction() as con:
            con.execute(
                """
                INSERT INTO rpg_bans (user_id, reason, banned_by, banned_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(user_id) DO UPDATE SET
                    reason = excluded.reason,
                    banned_by = excluded.banned_by,
                    banned_at = excluded.banned_at
                """,
                (uid, clean_reason, int(banned_by), ts),
            )
            row = con.execute(
                "SELECT user_id, reason, banned_by, banned_at FROM rpg_bans WHERE user_id = ?",
                (uid,),
            ).fetchone()
            return dict(row)

    def remove_rpg_ban(self, user_id: int) -> bool:
        with self.transaction() as con:
            cur = con.execute("DELETE FROM rpg_bans WHERE user_id = ?", (int(user_id),))
            return cur.rowcount > 0

    def list_rpg_bans(self, limit: int = 50) -> list[dict[str, Any]]:
        lim = max(1, min(200, int(limit)))
        with self._lock:
            rows = self._conn.execute(
                "SELECT user_id, reason, banned_by, banned_at FROM rpg_bans ORDER BY banned_at DESC LIMIT ?",
                (lim,),
            ).fetchall()
            return [dict(r) for r in rows]

    def all_rpg_banned_ids(self) -> set[int]:
        with self._lock:
            rows = self._conn.execute("SELECT user_id FROM rpg_bans").fetchall()
            return {int(r["user_id"]) for r in rows}

    def get_all_guilds_total_server_xp(self) -> dict[int, int]:
        """Devuelve `{guild_id: sum(server_xp)}` sumando el XP de mensajes de todos los usuarios por servidor."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT guild_id, COALESCE(SUM(server_xp), 0) AS total_xp FROM guild_users GROUP BY guild_id"
            ).fetchall()
            return {int(r["guild_id"]): int(r["total_xp"] or 0) for r in rows}
