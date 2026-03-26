from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional

import hashlib
import hmac
import secrets
import sqlite3

from .config import settings

BAN_LIMIT = 3


@dataclass
class DatabaseAdapter:
    name: str

    def init_db(self) -> None:
        raise NotImplementedError

    def get_config_overrides(self) -> Dict[str, str]:
        raise NotImplementedError

    def set_config_overrides(self, values: Dict[str, str]) -> None:
        raise NotImplementedError

    def bootstrap_admin(self) -> None:
        raise NotImplementedError

    def list_users(self) -> List[Dict[str, str]]:
        raise NotImplementedError

    def list_cloud_accounts(self, vendor: Optional[str] = None, enabled_only: bool = False) -> List[Dict[str, str]]:
        raise NotImplementedError

    def create_cloud_account(
        self,
        vendor: str,
        account_name: str,
        access_key: str,
        secret_key: str,
        region: str,
        enabled: bool = True,
        show_on_dashboard: bool = True,
    ) -> int:
        raise NotImplementedError

    def update_cloud_account(
        self,
        account_id: int,
        account_name: str,
        access_key: str,
        secret_key: str,
        region: str,
    ) -> None:
        raise NotImplementedError

    def set_cloud_account_enabled(self, account_id: int, enabled: bool) -> None:
        raise NotImplementedError

    def set_cloud_account_dashboard_visible(self, account_id: int, visible: bool) -> None:
        raise NotImplementedError

    def delete_cloud_account(self, account_id: int) -> None:
        raise NotImplementedError

    def purge_default_account_data(self, vendor: Optional[str] = None) -> None:
        raise NotImplementedError

    def save_cloud_account_state(
        self, vendor: str, account_id: int, account_name: str, balance: str, status: str, message: str
    ) -> None:
        raise NotImplementedError

    def list_cloud_account_states(self, vendor: Optional[str] = None) -> List[Dict[str, str]]:
        raise NotImplementedError

    def get_cloud_account_credentials(self, account_id: int) -> Optional[Dict[str, str]]:
        raise NotImplementedError


class UnsupportedAdapter(DatabaseAdapter):
    def __init__(self, database_url: str):
        super().__init__(name="unsupported")
        self.database_url = database_url

    def init_db(self) -> None:
        return

    def get_config_overrides(self) -> Dict[str, str]:
        return {}

    def set_config_overrides(self, values: Dict[str, str]) -> None:
        return

    def bootstrap_admin(self) -> None:
        return

    def list_users(self) -> List[Dict[str, str]]:
        return []

    def list_cloud_accounts(self, vendor: Optional[str] = None, enabled_only: bool = False) -> List[Dict[str, str]]:
        return []

    def create_cloud_account(
        self,
        vendor: str,
        account_name: str,
        access_key: str,
        secret_key: str,
        region: str,
        enabled: bool = True,
        show_on_dashboard: bool = True,
    ) -> int:
        raise RuntimeError("cloud account storage is not supported by this database backend")

    def update_cloud_account(
        self,
        account_id: int,
        account_name: str,
        access_key: str,
        secret_key: str,
        region: str,
    ) -> None:
        raise RuntimeError("cloud account storage is not supported by this database backend")

    def set_cloud_account_enabled(self, account_id: int, enabled: bool) -> None:
        raise RuntimeError("cloud account storage is not supported by this database backend")

    def set_cloud_account_dashboard_visible(self, account_id: int, visible: bool) -> None:
        raise RuntimeError("cloud account storage is not supported by this database backend")

    def delete_cloud_account(self, account_id: int) -> None:
        raise RuntimeError("cloud account storage is not supported by this database backend")

    def purge_default_account_data(self, vendor: Optional[str] = None) -> None:
        return

    def save_cloud_account_state(
        self, vendor: str, account_id: int, account_name: str, balance: str, status: str, message: str
    ) -> None:
        return

    def list_cloud_account_states(self, vendor: Optional[str] = None) -> List[Dict[str, str]]:
        return []

    def get_cloud_account_credentials(self, account_id: int) -> Optional[Dict[str, str]]:
        return None


class SQLiteAdapter(DatabaseAdapter):
    def __init__(self, db_path: Path):
        super().__init__(name="sqlite")
        self.db_path = db_path

    def _ensure_db(self) -> None:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        if not self.db_path.exists():
            self.db_path.touch()

    def _connect(self) -> sqlite3.Connection:
        self._ensure_db()
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def init_db(self) -> None:
        self._ensure_db()
        self._ensure_config_table()
        self._ensure_users_table()
        self._ensure_security_events_table()
        self._ensure_assets_table()
        self._ensure_vendor_state_table()
        self._ensure_cloud_accounts_table()
        self._ensure_cloud_account_state_table()
        self._ensure_weekly_reports_table()

    def _ensure_config_table(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS config_store (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            conn.commit()

    def _ensure_column(self, conn: sqlite3.Connection, table: str, column_def: str) -> None:
        column_name = column_def.split()[0]
        row_set = conn.execute(f"PRAGMA table_info({table})").fetchall()
        existing = {row["name"] for row in row_set}
        if column_name not in existing:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column_def}")

    def _ensure_users_table(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS users (
                    username TEXT PRIMARY KEY,
                    password_hash TEXT NOT NULL,
                    salt TEXT NOT NULL,
                    role TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'active',
                    forbidden_count INTEGER NOT NULL DEFAULT 0,
                    banned_at TEXT,
                    banned_reason TEXT,
                    created_at TEXT NOT NULL
                )
                """
            )
            self._ensure_column(conn, "users", "status TEXT NOT NULL DEFAULT 'active'")
            self._ensure_column(conn, "users", "forbidden_count INTEGER NOT NULL DEFAULT 0")
            self._ensure_column(conn, "users", "banned_at TEXT")
            self._ensure_column(conn, "users", "banned_reason TEXT")
            conn.commit()

    def _ensure_security_events_table(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS security_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    username TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    detail TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
                """
            )
            conn.commit()

    def _ensure_assets_table(self) -> None:
        with self._connect() as conn:
            # If the old schema exists (vendor, resource_id as PK), migrate to account-aware schema.
            exists = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='assets'"
            ).fetchone()
            if exists:
                cols = {row["name"] for row in conn.execute("PRAGMA table_info(assets)").fetchall()}
                if "account_id" not in cols:
                    conn.execute("ALTER TABLE assets RENAME TO assets_legacy")
                    conn.execute(
                        """
                        CREATE TABLE assets (
                            vendor TEXT NOT NULL,
                            account_id INTEGER NOT NULL DEFAULT 0,
                            account_name TEXT NOT NULL DEFAULT '',
                            resource_id TEXT NOT NULL,
                            resource_type TEXT NOT NULL,
                            name TEXT NOT NULL,
                            region TEXT NOT NULL,
                            status TEXT NOT NULL,
                            expired_at TEXT,
                            raw_json TEXT NOT NULL,
                            updated_at TEXT NOT NULL,
                            PRIMARY KEY(vendor, account_id, resource_id)
                        )
                        """
                    )
                    conn.execute(
                        """
                        INSERT INTO assets (
                            vendor, account_id, account_name,
                            resource_id, resource_type, name, region, status, expired_at, raw_json, updated_at
                        )
                        SELECT
                            vendor, 0, '默认账号',
                            resource_id, resource_type, name, region, status, expired_at, raw_json, updated_at
                        FROM assets_legacy
                        """
                    )
                    conn.execute("DROP TABLE assets_legacy")
                    conn.commit()
                    return

            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS assets (
                    vendor TEXT NOT NULL,
                    account_id INTEGER NOT NULL DEFAULT 0,
                    account_name TEXT NOT NULL DEFAULT '',
                    resource_id TEXT NOT NULL,
                    resource_type TEXT NOT NULL,
                    name TEXT NOT NULL,
                    region TEXT NOT NULL,
                    status TEXT NOT NULL,
                    expired_at TEXT,
                    raw_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY(vendor, account_id, resource_id)
                )
                """
            )
            conn.commit()

    def _ensure_cloud_accounts_table(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS cloud_accounts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    vendor TEXT NOT NULL,
                    account_name TEXT NOT NULL,
                    access_key TEXT NOT NULL,
                    secret_key TEXT NOT NULL,
                    region TEXT NOT NULL,
                    enabled INTEGER NOT NULL DEFAULT 1,
                    show_on_dashboard INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            cols = [row["name"] for row in conn.execute("PRAGMA table_info(cloud_accounts)").fetchall()]
            if "show_on_dashboard" not in cols:
                conn.execute("ALTER TABLE cloud_accounts ADD COLUMN show_on_dashboard INTEGER NOT NULL DEFAULT 1")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_cloud_accounts_vendor ON cloud_accounts(vendor)")
            conn.commit()

    def _ensure_cloud_account_state_table(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS cloud_account_state (
                    vendor TEXT NOT NULL,
                    account_id INTEGER NOT NULL,
                    account_name TEXT NOT NULL,
                    balance TEXT,
                    status TEXT NOT NULL,
                    message TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY(vendor, account_id)
                )
                """
            )
            conn.commit()

    def _ensure_vendor_state_table(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS vendor_state (
                    vendor TEXT PRIMARY KEY,
                    balance TEXT,
                    status TEXT NOT NULL,
                    message TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            conn.commit()

    def _ensure_weekly_reports_table(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS weekly_reports (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    report_start TEXT NOT NULL,
                    report_end TEXT NOT NULL,
                    summary_text TEXT NOT NULL,
                    email_status TEXT NOT NULL,
                    email_detail TEXT NOT NULL,
                    webhook_status TEXT NOT NULL,
                    webhook_detail TEXT NOT NULL,
                    created_by TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
                """
            )
            conn.commit()

    def get_config_overrides(self) -> Dict[str, str]:
        self._ensure_config_table()
        with self._connect() as conn:
            rows = conn.execute("SELECT key, value FROM config_store").fetchall()
            return {row["key"]: row["value"] for row in rows}

    def set_config_overrides(self, values: Dict[str, str]) -> None:
        self._ensure_config_table()
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            for key, value in values.items():
                conn.execute(
                    """
                    INSERT INTO config_store (key, value, updated_at)
                    VALUES (?, ?, ?)
                    ON CONFLICT(key) DO UPDATE SET
                        value=excluded.value,
                        updated_at=excluded.updated_at
                    """,
                    (key, value, now),
                )
            conn.commit()

    def _normalize_username(self, username: str) -> str:
        return (username or "").strip().lower()

    def _hash_password(self, password: str, salt: str) -> str:
        payload = (salt + password).encode("utf-8")
        return hashlib.sha256(payload).hexdigest()

    def get_user(self, username: str) -> Optional[sqlite3.Row]:
        self._ensure_users_table()
        with self._connect() as conn:
            return conn.execute(
                """
                SELECT username, password_hash, salt, role, status, forbidden_count, banned_at, banned_reason, created_at
                FROM users
                WHERE username = ?
                """,
                (self._normalize_username(username),),
            ).fetchone()

    def create_user(self, username: str, password: str, role: str = "user") -> Dict[str, str]:
        username = self._normalize_username(username)
        password = (password or "").strip()
        if not username:
            return {"ok": "false", "message": "用户名不能为空。"}
        if not password:
            return {"ok": "false", "message": "密码不能为空。"}

        self._ensure_users_table()
        if self.get_user(username):
            return {"ok": "false", "message": "用户已存在。"}

        role = role if role in {"user", "admin"} else "user"
        salt = secrets.token_hex(16)
        password_hash = self._hash_password(password, salt)
        created_at = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO users (username, password_hash, salt, role, status, forbidden_count, created_at)
                VALUES (?, ?, ?, ?, 'active', 0, ?)
                """,
                (username, password_hash, salt, role, created_at),
            )
            conn.commit()

        return {"ok": "true", "message": "用户创建成功。"}

    def bootstrap_admin(self) -> None:
        username = self._normalize_username(settings.admin_bootstrap_user)
        password = (settings.admin_bootstrap_pass or "").strip()
        if not username or not password:
            return
        if self.get_user(username):
            return
        self.create_user(username, password, role="admin")

    def list_users(self) -> List[Dict[str, str]]:
        self._ensure_users_table()
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT username, role, status, forbidden_count, banned_at, created_at
                FROM users
                ORDER BY created_at ASC
                """
            ).fetchall()
            return [dict(row) for row in rows]

    def authenticate_user(self, username: str, password: str) -> Dict[str, object]:
        username = self._normalize_username(username)
        password = (password or "").strip()
        if not username or not password:
            return {"ok": False, "reason": "invalid_credentials"}

        row = self.get_user(username)
        if not row:
            return {"ok": False, "reason": "invalid_credentials"}

        if row["status"] == "banned":
            return {"ok": False, "reason": "banned"}

        expected = row["password_hash"]
        computed = self._hash_password(password, row["salt"])
        if not hmac.compare_digest(expected, computed):
            return {"ok": False, "reason": "invalid_credentials"}

        return {
            "ok": True,
            "reason": "ok",
            "user": {
                "username": row["username"],
                "role": row["role"],
                "status": row["status"],
            },
        }

    def record_forbidden_access(self, username: str, limit: int = BAN_LIMIT) -> Dict[str, object]:
        username = self._normalize_username(username)
        self._ensure_users_table()
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            row = conn.execute(
                "SELECT username, forbidden_count, status FROM users WHERE username = ?",
                (username,),
            ).fetchone()
            if not row:
                return {"count": 0, "banned": False}

            count = int(row["forbidden_count"] or 0) + 1
            banned = count >= limit
            if banned:
                conn.execute(
                    """
                    UPDATE users
                    SET forbidden_count = ?, status = 'banned', banned_at = ?, banned_reason = 'forbidden_access_limit'
                    WHERE username = ?
                    """,
                    (count, now, username),
                )
            else:
                conn.execute(
                    "UPDATE users SET forbidden_count = ? WHERE username = ?",
                    (count, username),
                )
            conn.commit()

        self.log_security_event(
            username=username,
            event_type="forbidden_access",
            detail=f"count={count}; limit={limit}; banned={str(banned).lower()}",
        )
        return {"count": count, "banned": banned}

    def ban_user(self, username: str, reason: str = "manual") -> Dict[str, str]:
        username = self._normalize_username(username)
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            row = conn.execute("SELECT username FROM users WHERE username = ?", (username,)).fetchone()
            if not row:
                return {"ok": "false", "message": "用户不存在。"}

            conn.execute(
                """
                UPDATE users
                SET status = 'banned', banned_at = ?, banned_reason = ?
                WHERE username = ?
                """,
                (now, reason, username),
            )
            conn.commit()

        self.log_security_event(username=username, event_type="ban", detail=f"reason={reason}")
        return {"ok": "true", "message": "用户已封禁。"}

    def unban_user(self, username: str) -> Dict[str, str]:
        username = self._normalize_username(username)
        with self._connect() as conn:
            row = conn.execute("SELECT username FROM users WHERE username = ?", (username,)).fetchone()
            if not row:
                return {"ok": "false", "message": "用户不存在。"}

            conn.execute(
                """
                UPDATE users
                SET status = 'active', forbidden_count = 0, banned_at = NULL, banned_reason = NULL
                WHERE username = ?
                """,
                (username,),
            )
            conn.commit()

        self.log_security_event(username=username, event_type="unban", detail="manual")
        return {"ok": "true", "message": "用户已解封。"}

    def reset_forbidden_count(self, username: str) -> Dict[str, str]:
        username = self._normalize_username(username)
        with self._connect() as conn:
            row = conn.execute("SELECT username FROM users WHERE username = ?", (username,)).fetchone()
            if not row:
                return {"ok": "false", "message": "用户不存在。"}

            conn.execute(
                "UPDATE users SET forbidden_count = 0 WHERE username = ?",
                (username,),
            )
            conn.commit()

        self.log_security_event(username=username, event_type="forbidden_count_reset", detail="manual")
        return {"ok": "true", "message": "违规次数已重置。"}

    def get_user_brief(self, username: str) -> Optional[Dict[str, str]]:
        row = self.get_user(username)
        if not row:
            return None
        return {
            "username": row["username"],
            "role": row["role"],
            "status": row["status"],
            "forbidden_count": str(row["forbidden_count"] or 0),
        }

    def log_security_event(self, username: str, event_type: str, detail: str) -> None:
        self._ensure_security_events_table()
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO security_events (username, event_type, detail, created_at)
                VALUES (?, ?, ?, ?)
                """,
                (self._normalize_username(username), event_type, detail, now),
            )
            conn.commit()

    def list_security_events(self, limit: int = 100) -> List[Dict[str, str]]:
        self._ensure_security_events_table()
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT id, username, event_type, detail, created_at
                FROM security_events
                ORDER BY id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
            return [dict(row) for row in rows]

    def save_assets(self, vendor: str, resources: List[Dict[str, str]], account_id: int = 0, account_name: str = "") -> None:
        self._ensure_assets_table()
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            conn.execute("DELETE FROM assets WHERE vendor = ? AND account_id = ?", (vendor, int(account_id)))
            for item in resources:
                conn.execute(
                    """
                    INSERT INTO assets (
                        vendor, account_id, account_name, resource_id, resource_type, name, region, status, expired_at, raw_json, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        vendor,
                        int(account_id),
                        str(account_name or ""),
                        str(item.get("resource_id", "")),
                        str(item.get("resource_type", "ecs")),
                        str(item.get("name", "")),
                        str(item.get("region", "")),
                        str(item.get("status", "")),
                        str(item.get("expired_at", "")) if item.get("expired_at") else None,
                        str(item.get("raw_json", "{}")),
                        now,
                    ),
                )
            conn.commit()

    def list_assets(self, vendor: Optional[str] = None) -> List[Dict[str, str]]:
        self._ensure_assets_table()
        with self._connect() as conn:
            if vendor:
                rows = conn.execute(
                    """
                    SELECT vendor, account_id, account_name, resource_id, resource_type, name, region, status, expired_at, updated_at
                    FROM assets
                    WHERE vendor = ?
                    ORDER BY account_id ASC, resource_id ASC
                    """,
                    (vendor,),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT vendor, account_id, account_name, resource_id, resource_type, name, region, status, expired_at, updated_at
                    FROM assets
                    ORDER BY vendor ASC, account_id ASC, resource_id ASC
                    """
                ).fetchall()
            return [dict(row) for row in rows]

    def get_asset_by_id(
        self, resource_id: str, vendor: Optional[str] = None, account_id: Optional[int] = None
    ) -> Optional[Dict[str, str]]:
        self._ensure_assets_table()
        with self._connect() as conn:
            if vendor:
                if account_id is None:
                    row = conn.execute(
                        """
                        SELECT vendor, account_id, account_name, resource_id, resource_type, name, region, status, expired_at, raw_json, updated_at
                        FROM assets
                        WHERE vendor = ? AND resource_id = ?
                        ORDER BY account_id ASC
                        LIMIT 1
                        """,
                        (vendor, resource_id),
                    ).fetchone()
                else:
                    row = conn.execute(
                        """
                        SELECT vendor, account_id, account_name, resource_id, resource_type, name, region, status, expired_at, raw_json, updated_at
                        FROM assets
                        WHERE vendor = ? AND account_id = ? AND resource_id = ?
                        """,
                        (vendor, int(account_id), resource_id),
                    ).fetchone()
            else:
                row = conn.execute(
                    """
                    SELECT vendor, account_id, account_name, resource_id, resource_type, name, region, status, expired_at, raw_json, updated_at
                    FROM assets
                    WHERE resource_id = ?
                    LIMIT 1
                    """,
                    (resource_id,),
                ).fetchone()
            return dict(row) if row else None

    def list_cloud_accounts(self, vendor: Optional[str] = None, enabled_only: bool = False) -> List[Dict[str, str]]:
        self._ensure_cloud_accounts_table()
        with self._connect() as conn:
            if vendor:
                if enabled_only:
                    rows = conn.execute(
                        """
                        SELECT id, vendor, account_name, access_key, region, enabled, show_on_dashboard, created_at, updated_at
                        FROM cloud_accounts
                        WHERE vendor = ? AND enabled = 1
                        ORDER BY id ASC
                        """,
                        (vendor,),
                    ).fetchall()
                else:
                    rows = conn.execute(
                        """
                        SELECT id, vendor, account_name, access_key, region, enabled, show_on_dashboard, created_at, updated_at
                        FROM cloud_accounts
                        WHERE vendor = ?
                        ORDER BY id ASC
                        """,
                        (vendor,),
                    ).fetchall()
            else:
                if enabled_only:
                    rows = conn.execute(
                        """
                        SELECT id, vendor, account_name, access_key, region, enabled, show_on_dashboard, created_at, updated_at
                        FROM cloud_accounts
                        WHERE enabled = 1
                        ORDER BY vendor ASC, id ASC
                        """
                    ).fetchall()
                else:
                    rows = conn.execute(
                        """
                        SELECT id, vendor, account_name, access_key, region, enabled, show_on_dashboard, created_at, updated_at
                        FROM cloud_accounts
                        ORDER BY vendor ASC, id ASC
                        """
                    ).fetchall()
            return [dict(row) for row in rows]

    def get_cloud_account_credentials(self, account_id: int) -> Optional[Dict[str, str]]:
        self._ensure_cloud_accounts_table()
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT id, vendor, account_name, access_key, secret_key, region, enabled, created_at, updated_at
                FROM cloud_accounts
                WHERE id = ?
                """,
                (int(account_id),),
            ).fetchone()
            return dict(row) if row else None

    def create_cloud_account(
        self,
        vendor: str,
        account_name: str,
        access_key: str,
        secret_key: str,
        region: str,
        enabled: bool = True,
        show_on_dashboard: bool = True,
    ) -> int:
        self._ensure_cloud_accounts_table()
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            cursor = conn.execute(
                """
                INSERT INTO cloud_accounts (
                    vendor, account_name, access_key, secret_key, region, enabled, show_on_dashboard, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(vendor),
                    str(account_name),
                    str(access_key),
                    str(secret_key),
                    str(region),
                    1 if enabled else 0,
                    1 if show_on_dashboard else 0,
                    now,
                    now,
                ),
            )
            conn.commit()
            return int(cursor.lastrowid)

    def update_cloud_account(
        self,
        account_id: int,
        account_name: str,
        access_key: str,
        secret_key: str,
        region: str,
    ) -> None:
        self._ensure_cloud_accounts_table()
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            if secret_key:
                conn.execute(
                    """
                    UPDATE cloud_accounts
                    SET account_name = ?, access_key = ?, secret_key = ?, region = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (str(account_name), str(access_key), str(secret_key), str(region), now, int(account_id)),
                )
            else:
                conn.execute(
                    """
                    UPDATE cloud_accounts
                    SET account_name = ?, access_key = ?, region = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (str(account_name), str(access_key), str(region), now, int(account_id)),
                )
            conn.commit()

    def set_cloud_account_enabled(self, account_id: int, enabled: bool) -> None:
        self._ensure_cloud_accounts_table()
        self._ensure_cloud_account_state_table()
        self._ensure_assets_table()
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            conn.execute("UPDATE cloud_accounts SET enabled = ?, updated_at = ? WHERE id = ?", (1 if enabled else 0, now, int(account_id)))
            if not enabled:
                row = conn.execute("SELECT vendor FROM cloud_accounts WHERE id = ?", (int(account_id),)).fetchone()
                if row:
                    vendor = str(row["vendor"])
                    conn.execute("DELETE FROM cloud_account_state WHERE vendor = ? AND account_id = ?", (vendor, int(account_id)))
                    conn.execute("DELETE FROM assets WHERE vendor = ? AND account_id = ?", (vendor, int(account_id)))
            conn.commit()

    def set_cloud_account_dashboard_visible(self, account_id: int, visible: bool) -> None:
        self._ensure_cloud_accounts_table()
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            conn.execute(
                "UPDATE cloud_accounts SET show_on_dashboard = ?, updated_at = ? WHERE id = ?",
                (1 if visible else 0, now, int(account_id)),
            )
            conn.commit()

    def delete_cloud_account(self, account_id: int) -> None:
        self._ensure_cloud_accounts_table()
        self._ensure_cloud_account_state_table()
        self._ensure_assets_table()
        with self._connect() as conn:
            row = conn.execute("SELECT id, vendor FROM cloud_accounts WHERE id = ?", (int(account_id),)).fetchone()
            if not row:
                return
            vendor = str(row["vendor"])
            conn.execute("DELETE FROM cloud_accounts WHERE id = ?", (int(account_id),))
            conn.execute("DELETE FROM cloud_account_state WHERE vendor = ? AND account_id = ?", (vendor, int(account_id)))
            conn.execute("DELETE FROM assets WHERE vendor = ? AND account_id = ?", (vendor, int(account_id)))
            conn.commit()

    def purge_default_account_data(self, vendor: Optional[str] = None) -> None:
        self._ensure_cloud_account_state_table()
        self._ensure_assets_table()
        with self._connect() as conn:
            if vendor:
                conn.execute("DELETE FROM cloud_account_state WHERE vendor = ? AND account_id = 0", (str(vendor),))
                conn.execute("DELETE FROM assets WHERE vendor = ? AND account_id = 0", (str(vendor),))
            else:
                conn.execute("DELETE FROM cloud_account_state WHERE account_id = 0")
                conn.execute("DELETE FROM assets WHERE account_id = 0")
            conn.commit()

    def save_cloud_account_state(
        self, vendor: str, account_id: int, account_name: str, balance: str, status: str, message: str
    ) -> None:
        self._ensure_cloud_account_state_table()
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO cloud_account_state (vendor, account_id, account_name, balance, status, message, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(vendor, account_id) DO UPDATE SET
                    account_name = excluded.account_name,
                    balance = excluded.balance,
                    status = excluded.status,
                    message = excluded.message,
                    updated_at = excluded.updated_at
                """,
                (vendor, int(account_id), str(account_name), str(balance), str(status), str(message), now),
            )
            conn.commit()

    def list_cloud_account_states(self, vendor: Optional[str] = None) -> List[Dict[str, str]]:
        self._ensure_cloud_account_state_table()
        with self._connect() as conn:
            if vendor:
                rows = conn.execute(
                    """
                    SELECT vendor, account_id, account_name, balance, status, message, updated_at
                    FROM cloud_account_state
                    WHERE vendor = ?
                    ORDER BY account_id ASC
                    """,
                    (vendor,),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT vendor, account_id, account_name, balance, status, message, updated_at
                    FROM cloud_account_state
                    ORDER BY vendor ASC, account_id ASC
                    """
                ).fetchall()
            return [dict(row) for row in rows]

    def save_vendor_state(self, vendor: str, balance: str, status: str, message: str) -> None:
        self._ensure_vendor_state_table()
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO vendor_state (vendor, balance, status, message, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(vendor) DO UPDATE SET
                    balance = excluded.balance,
                    status = excluded.status,
                    message = excluded.message,
                    updated_at = excluded.updated_at
                """,
                (vendor, balance, status, message, now),
            )
            conn.commit()

    def get_vendor_states(self) -> Dict[str, Dict[str, str]]:
        self._ensure_vendor_state_table()
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT vendor, balance, status, message, updated_at FROM vendor_state"
            ).fetchall()
            return {
                row["vendor"]: {
                    "balance": row["balance"] or "--",
                    "status": row["status"],
                    "message": row["message"],
                    "updated_at": row["updated_at"],
                }
                for row in rows
            }

    def create_weekly_report_log(
        self,
        report_start: str,
        report_end: str,
        summary_text: str,
        email_status: str,
        email_detail: str,
        webhook_status: str,
        webhook_detail: str,
        created_by: str,
    ) -> int:
        self._ensure_weekly_reports_table()
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            cursor = conn.execute(
                """
                INSERT INTO weekly_reports (
                    report_start, report_end, summary_text,
                    email_status, email_detail, webhook_status, webhook_detail,
                    created_by, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    report_start,
                    report_end,
                    summary_text,
                    email_status,
                    email_detail,
                    webhook_status,
                    webhook_detail,
                    created_by,
                    now,
                ),
            )
            conn.commit()
            return int(cursor.lastrowid)

    def list_weekly_reports(self, limit: int = 50) -> List[Dict[str, str]]:
        self._ensure_weekly_reports_table()
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT
                    id, report_start, report_end, summary_text,
                    email_status, email_detail, webhook_status, webhook_detail,
                    created_by, created_at
                FROM weekly_reports
                ORDER BY id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
            return [dict(row) for row in rows]


def _sqlite_path(database_url: str) -> Optional[Path]:
    if not database_url.startswith("sqlite"):
        return None
    if database_url.startswith("sqlite:///:memory:"):
        return None
    if not database_url.startswith("sqlite:///"):
        return None

    path = database_url[len("sqlite:///") :]
    if not path or path == ":memory:":
        return None
    path = path.split("?", 1)[0]
    if not path:
        return None

    return Path(path)


def _build_adapter() -> DatabaseAdapter:
    db_path = _sqlite_path(settings.database_url)
    if db_path is not None:
        return SQLiteAdapter(db_path)
    return UnsupportedAdapter(settings.database_url)


_ADAPTER = _build_adapter()


def init_db() -> None:
    _ADAPTER.init_db()


def get_config_overrides() -> Dict[str, str]:
    return _ADAPTER.get_config_overrides()


def set_config_overrides(values: Dict[str, str]) -> None:
    _ADAPTER.set_config_overrides(values)


def bootstrap_admin() -> None:
    _ADAPTER.bootstrap_admin()


def list_users() -> List[Dict[str, str]]:
    return _ADAPTER.list_users()


def create_user(username: str, password: str, role: str = "user") -> Dict[str, str]:
    if not isinstance(_ADAPTER, SQLiteAdapter):
        return {"ok": "false", "message": "当前数据库适配器不支持用户创建。"}
    return _ADAPTER.create_user(username, password, role)


def authenticate_user(username: str, password: str) -> Dict[str, object]:
    if not isinstance(_ADAPTER, SQLiteAdapter):
        return {"ok": False, "reason": "db_not_supported"}
    return _ADAPTER.authenticate_user(username, password)


def get_user_brief(username: str) -> Optional[Dict[str, str]]:
    if not isinstance(_ADAPTER, SQLiteAdapter):
        return None
    return _ADAPTER.get_user_brief(username)


def record_forbidden_access(username: str, limit: int = BAN_LIMIT) -> Dict[str, object]:
    if not isinstance(_ADAPTER, SQLiteAdapter):
        return {"count": 0, "banned": False}
    return _ADAPTER.record_forbidden_access(username, limit)


def ban_user(username: str, reason: str = "manual") -> Dict[str, str]:
    if not isinstance(_ADAPTER, SQLiteAdapter):
        return {"ok": "false", "message": "当前数据库适配器不支持封禁操作。"}
    return _ADAPTER.ban_user(username, reason)


def unban_user(username: str) -> Dict[str, str]:
    if not isinstance(_ADAPTER, SQLiteAdapter):
        return {"ok": "false", "message": "当前数据库适配器不支持解封操作。"}
    return _ADAPTER.unban_user(username)


def reset_forbidden_count(username: str) -> Dict[str, str]:
    if not isinstance(_ADAPTER, SQLiteAdapter):
        return {"ok": "false", "message": "当前数据库适配器不支持重置违规次数。"}
    return _ADAPTER.reset_forbidden_count(username)


def log_security_event(username: str, event_type: str, detail: str) -> None:
    if not isinstance(_ADAPTER, SQLiteAdapter):
        return
    _ADAPTER.log_security_event(username, event_type, detail)


def list_security_events(limit: int = 100) -> List[Dict[str, str]]:
    if not isinstance(_ADAPTER, SQLiteAdapter):
        return []
    return _ADAPTER.list_security_events(limit=limit)


def save_assets(vendor: str, resources: List[Dict[str, str]], account_id: int = 0, account_name: str = "") -> None:
    if not isinstance(_ADAPTER, SQLiteAdapter):
        return
    _ADAPTER.save_assets(vendor=vendor, resources=resources, account_id=account_id, account_name=account_name)


def list_assets(vendor: Optional[str] = None) -> List[Dict[str, str]]:
    if not isinstance(_ADAPTER, SQLiteAdapter):
        return []
    return _ADAPTER.list_assets(vendor=vendor)


def get_asset_by_id(resource_id: str, vendor: Optional[str] = None, account_id: Optional[int] = None) -> Optional[Dict[str, str]]:
    if not isinstance(_ADAPTER, SQLiteAdapter):
        return None
    return _ADAPTER.get_asset_by_id(resource_id=resource_id, vendor=vendor, account_id=account_id)


def save_vendor_state(vendor: str, balance: str, status: str, message: str) -> None:
    if not isinstance(_ADAPTER, SQLiteAdapter):
        return
    _ADAPTER.save_vendor_state(vendor=vendor, balance=balance, status=status, message=message)


def get_vendor_states() -> Dict[str, Dict[str, str]]:
    if not isinstance(_ADAPTER, SQLiteAdapter):
        return {}
    return _ADAPTER.get_vendor_states()


def list_cloud_accounts(vendor: Optional[str] = None, enabled_only: bool = False) -> List[Dict[str, str]]:
    if not isinstance(_ADAPTER, SQLiteAdapter):
        return []
    return _ADAPTER.list_cloud_accounts(vendor=vendor, enabled_only=enabled_only)


def create_cloud_account(
    vendor: str,
    account_name: str,
    access_key: str,
    secret_key: str,
    region: str,
    enabled: bool = True,
    show_on_dashboard: bool = True,
) -> int:
    if not isinstance(_ADAPTER, SQLiteAdapter):
        return 0
    return _ADAPTER.create_cloud_account(
        vendor=vendor,
        account_name=account_name,
        access_key=access_key,
        secret_key=secret_key,
        region=region,
        enabled=enabled,
        show_on_dashboard=show_on_dashboard,
    )

def update_cloud_account(
    account_id: int,
    account_name: str,
    access_key: str,
    secret_key: str,
    region: str,
) -> None:
    if not isinstance(_ADAPTER, SQLiteAdapter):
        return
    _ADAPTER.update_cloud_account(
        account_id=account_id,
        account_name=account_name,
        access_key=access_key,
        secret_key=secret_key,
        region=region,
    )


def set_cloud_account_enabled(account_id: int, enabled: bool) -> None:
    if not isinstance(_ADAPTER, SQLiteAdapter):
        return
    _ADAPTER.set_cloud_account_enabled(account_id=account_id, enabled=enabled)

def set_cloud_account_dashboard_visible(account_id: int, visible: bool) -> None:
    if not isinstance(_ADAPTER, SQLiteAdapter):
        return
    _ADAPTER.set_cloud_account_dashboard_visible(account_id=account_id, visible=visible)


def delete_cloud_account(account_id: int) -> None:
    if not isinstance(_ADAPTER, SQLiteAdapter):
        return
    _ADAPTER.delete_cloud_account(account_id=account_id)

def purge_default_account_data(vendor: Optional[str] = None) -> None:
    if not isinstance(_ADAPTER, SQLiteAdapter):
        return
    _ADAPTER.purge_default_account_data(vendor=vendor)


def save_cloud_account_state(
    vendor: str, account_id: int, account_name: str, balance: str, status: str, message: str
) -> None:
    if not isinstance(_ADAPTER, SQLiteAdapter):
        return
    _ADAPTER.save_cloud_account_state(
        vendor=vendor,
        account_id=account_id,
        account_name=account_name,
        balance=balance,
        status=status,
        message=message,
    )


def list_cloud_account_states(vendor: Optional[str] = None) -> List[Dict[str, str]]:
    if not isinstance(_ADAPTER, SQLiteAdapter):
        return []
    return _ADAPTER.list_cloud_account_states(vendor=vendor)


def get_cloud_account_credentials(account_id: int) -> Optional[Dict[str, str]]:
    if not isinstance(_ADAPTER, SQLiteAdapter):
        return None
    return _ADAPTER.get_cloud_account_credentials(account_id=account_id)


def create_weekly_report_log(
    report_start: str,
    report_end: str,
    summary_text: str,
    email_status: str,
    email_detail: str,
    webhook_status: str,
    webhook_detail: str,
    created_by: str,
) -> int:
    if not isinstance(_ADAPTER, SQLiteAdapter):
        return 0
    return _ADAPTER.create_weekly_report_log(
        report_start=report_start,
        report_end=report_end,
        summary_text=summary_text,
        email_status=email_status,
        email_detail=email_detail,
        webhook_status=webhook_status,
        webhook_detail=webhook_detail,
        created_by=created_by,
    )


def list_weekly_reports(limit: int = 50) -> List[Dict[str, str]]:
    if not isinstance(_ADAPTER, SQLiteAdapter):
        return []
    return _ADAPTER.list_weekly_reports(limit=limit)


def verify_user(username: str, password: str) -> Optional[Dict[str, str]]:
    result = authenticate_user(username, password)
    if not result.get("ok"):
        return None
    return result["user"]
