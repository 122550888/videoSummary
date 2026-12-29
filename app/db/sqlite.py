import json
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

DB_PATH = Path("work/bili_note.db")

_ALLOWED_UPDATE_FIELDS = frozenset(
    {
        "video_id",
        "platform",
        "title",
        "status",
        "transcript_source",
        "chunk_count",
        "screenshots_json",
        "markdown_path",
        "elapsed_sec",
        "error",
    }
)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def mask_api_key(key: str) -> str:
    if not key:
        return ""
    if len(key) <= 8:
        return "****"
    return f"{key[:3]}****{key[-4:]}"


def _infer_provider_name(base_url: str) -> str:
    host = (urlparse(base_url).hostname or "").lower()
    if "deepseek" in host:
        return "DeepSeek (env)"
    if "groq" in host:
        return "Groq (env)"
    if "googleapis" in host:
        return "Gemini (env)"
    if "openrouter" in host:
        return "OpenRouter (env)"
    if "openai.com" in host:
        return "OpenAI (env)"
    if host in ("localhost", "127.0.0.1"):
        return "Local / Ollama (env)"
    return "Default Provider (env)"


@contextmanager
def get_conn():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=10.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db() -> None:
    """初始化 SQLite（WAL 模式 + 外键级联）并创建三张核心表。"""
    with get_conn() as conn:
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA busy_timeout=5000;")
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS video_tasks (
                task_id           TEXT PRIMARY KEY,
                video_url         TEXT NOT NULL,
                video_id          TEXT DEFAULT '',
                platform          TEXT DEFAULT '',
                title             TEXT DEFAULT '',
                style             TEXT DEFAULT 'detailed',
                model_name        TEXT DEFAULT '',
                status            TEXT NOT NULL,
                transcript_source TEXT DEFAULT '',
                chunk_count       INTEGER DEFAULT 0,
                screenshots_json  TEXT DEFAULT '[]',
                markdown_path     TEXT DEFAULT '',
                elapsed_sec       REAL DEFAULT 0.0,
                error             TEXT DEFAULT '',
                created_at        TEXT NOT NULL,
                updated_at        TEXT NOT NULL
            )
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_video_tasks_created_at ON video_tasks(created_at DESC)"
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS providers (
                id         INTEGER PRIMARY KEY AUTOINCREMENT,
                name       TEXT NOT NULL,
                base_url   TEXT NOT NULL,
                api_key    TEXT NOT NULL,
                enabled    INTEGER DEFAULT 1,
                created_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS models (
                id           INTEGER PRIMARY KEY AUTOINCREMENT,
                provider_id  INTEGER NOT NULL,
                model_name   TEXT NOT NULL,
                display_name TEXT DEFAULT '',
                is_default   INTEGER DEFAULT 0,
                created_at   TEXT NOT NULL,
                FOREIGN KEY (provider_id) REFERENCES providers(id) ON DELETE CASCADE
            )
            """
        )


def seed_default_from_env() -> bool:
    """若 providers 表为空且 .env 中存在 LLM_* 配置，自动种子化一条默认供应商与模型。"""
    api_key = os.getenv("LLM_API_KEY", "").strip()
    base_url = os.getenv("LLM_BASE_URL", "").strip()
    model_name = os.getenv("LLM_MODEL", "").strip()

    with get_conn() as conn:
        count = conn.execute("SELECT COUNT(*) FROM providers").fetchone()[0]
        if count > 0 or not (api_key and base_url and model_name):
            return False

        now = _now_iso()
        cur = conn.execute(
            "INSERT INTO providers (name, base_url, api_key, enabled, created_at) VALUES (?, ?, ?, 1, ?)",
            (_infer_provider_name(base_url), base_url, api_key, now),
        )
        provider_id = cur.lastrowid
        conn.execute(
            """
            INSERT INTO models (provider_id, model_name, display_name, is_default, created_at)
            VALUES (?, ?, ?, 1, ?)
            """,
            (provider_id, model_name, model_name, now),
        )
        return True


# ==================== video_tasks DAO ====================

def _row_to_task(row: sqlite3.Row) -> dict[str, Any]:
    data = dict(row)
    try:
        data["screenshots"] = json.loads(data.pop("screenshots_json") or "[]")
    except json.JSONDecodeError:
        data["screenshots"] = []
    return data


def create_task(
    task_id: str,
    video_url: str,
    style: str = "detailed",
    model_name: str = "",
) -> dict[str, Any]:
    now = _now_iso()
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO video_tasks (task_id, video_url, style, model_name, status, created_at, updated_at)
            VALUES (?, ?, ?, ?, 'PENDING', ?, ?)
            """,
            (task_id, video_url, style, model_name, now, now),
        )
    return get_task(task_id) or {}


def update_task(task_id: str, **fields: Any) -> None:
    if not fields:
        return
    if "screenshots" in fields:
        fields["screenshots_json"] = json.dumps(fields.pop("screenshots"), ensure_ascii=False)

    invalid = set(fields.keys()) - _ALLOWED_UPDATE_FIELDS
    if invalid:
        raise ValueError(f"不允许更新的字段: {invalid}")

    fields["updated_at"] = _now_iso()
    assignments = ", ".join(f"{col} = ?" for col in fields.keys())
    values = list(fields.values()) + [task_id]

    with get_conn() as conn:
        conn.execute(f"UPDATE video_tasks SET {assignments} WHERE task_id = ?", values)


def list_tasks(limit: int = 50) -> list[dict[str, Any]]:
    safe_limit = max(1, min(200, int(limit)))
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM video_tasks ORDER BY created_at DESC LIMIT ?",
            (safe_limit,),
        ).fetchall()
    return [_row_to_task(r) for r in rows]


def get_task(task_id: str) -> dict[str, Any] | None:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM video_tasks WHERE task_id = ?",
            (task_id,),
        ).fetchone()
    return _row_to_task(row) if row else None


def delete_task(task_id: str) -> dict[str, Any] | None:
    existing = get_task(task_id)
    if not existing:
        return None
    with get_conn() as conn:
        conn.execute("DELETE FROM video_tasks WHERE task_id = ?", (task_id,))
    return existing


# ==================== providers DAO ====================

def _row_to_provider(row: sqlite3.Row) -> dict[str, Any]:
    data = dict(row)
    data["api_key_masked"] = mask_api_key(data.pop("api_key", ""))
    data["enabled"] = bool(data.get("enabled", 1))
    return data


def list_providers() -> list[dict[str, Any]]:
    with get_conn() as conn:
        rows = conn.execute("SELECT * FROM providers ORDER BY id ASC").fetchall()
    return [_row_to_provider(r) for r in rows]


def create_provider(name: str, base_url: str, api_key: str) -> dict[str, Any]:
    now = _now_iso()
    with get_conn() as conn:
        cur = conn.execute(
            "INSERT INTO providers (name, base_url, api_key, enabled, created_at) VALUES (?, ?, ?, 1, ?)",
            (name, base_url, api_key, now),
        )
        row = conn.execute("SELECT * FROM providers WHERE id = ?", (cur.lastrowid,)).fetchone()
    return _row_to_provider(row)


def delete_provider(provider_id: int) -> bool:
    with get_conn() as conn:
        cur = conn.execute("DELETE FROM providers WHERE id = ?", (provider_id,))
        deleted = cur.rowcount > 0
        # 若删掉了含默认模型的供应商，自动把剩余第一个模型提升为默认
        if deleted:
            has_default = conn.execute("SELECT 1 FROM models WHERE is_default = 1 LIMIT 1").fetchone()
            if not has_default:
                first = conn.execute("SELECT id FROM models ORDER BY id ASC LIMIT 1").fetchone()
                if first:
                    conn.execute("UPDATE models SET is_default = 1 WHERE id = ?", (first["id"],))
        return deleted


# ==================== models DAO ====================

def list_models() -> list[dict[str, Any]]:
    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT m.id, m.provider_id, m.model_name, m.display_name, m.is_default, m.created_at,
                   p.name AS provider_name, p.base_url AS base_url
            FROM models m
            JOIN providers p ON m.provider_id = p.id
            WHERE p.enabled = 1
            ORDER BY m.is_default DESC, m.id ASC
            """
        ).fetchall()
    result = []
    for r in rows:
        d = dict(r)
        d["is_default"] = bool(d["is_default"])
        result.append(d)
    return result


def create_model(
    provider_id: int,
    model_name: str,
    display_name: str = "",
    is_default: bool = False,
) -> dict[str, Any] | None:
    now = _now_iso()
    with get_conn() as conn:
        exists = conn.execute("SELECT id FROM providers WHERE id = ?", (provider_id,)).fetchone()
        if not exists:
            return None

        total_models = conn.execute("SELECT COUNT(*) FROM models").fetchone()[0]
        make_default = is_default or total_models == 0
        if make_default:
            conn.execute("UPDATE models SET is_default = 0")

        cur = conn.execute(
            """
            INSERT INTO models (provider_id, model_name, display_name, is_default, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (provider_id, model_name, display_name or model_name, int(make_default), now),
        )
        row = conn.execute(
            """
            SELECT m.id, m.provider_id, m.model_name, m.display_name, m.is_default, m.created_at,
                   p.name AS provider_name, p.base_url AS base_url
            FROM models m
            JOIN providers p ON m.provider_id = p.id
            WHERE m.id = ?
            """,
            (cur.lastrowid,),
        ).fetchone()
    d = dict(row)
    d["is_default"] = bool(d["is_default"])
    return d


def set_default_model(model_id: int) -> bool:
    with get_conn() as conn:
        exists = conn.execute("SELECT id FROM models WHERE id = ?", (model_id,)).fetchone()
        if not exists:
            return False
        conn.execute("UPDATE models SET is_default = 0")
        conn.execute("UPDATE models SET is_default = 1 WHERE id = ?", (model_id,))
        return True


def delete_model(model_id: int) -> bool:
    with get_conn() as conn:
        target = conn.execute("SELECT id, is_default FROM models WHERE id = ?", (model_id,)).fetchone()
        if not target:
            return False
        conn.execute("DELETE FROM models WHERE id = ?", (model_id,))
        if target["is_default"]:
            first = conn.execute("SELECT id FROM models ORDER BY id ASC LIMIT 1").fetchone()
            if first:
                conn.execute("UPDATE models SET is_default = 1 WHERE id = ?", (first["id"],))
        return True


def resolve_model_config(model_id: int | None = None) -> dict[str, Any] | None:
    """仅限后端内部调用：解析真实 api_key / base_url / model_name，切勿直接返回给前端。"""
    with get_conn() as conn:
        if model_id is not None:
            row = conn.execute(
                """
                SELECT m.id AS model_id, m.model_name, m.display_name,
                       p.name AS provider_name, p.base_url, p.api_key
                FROM models m
                JOIN providers p ON m.provider_id = p.id
                WHERE m.id = ? AND p.enabled = 1
                """,
                (model_id,),
            ).fetchone()
        else:
            row = conn.execute(
                """
                SELECT m.id AS model_id, m.model_name, m.display_name,
                       p.name AS provider_name, p.base_url, p.api_key
                FROM models m
                JOIN providers p ON m.provider_id = p.id
                WHERE p.enabled = 1
                ORDER BY m.is_default DESC, m.id ASC
                LIMIT 1
                """
            ).fetchone()
    return dict(row) if row else None