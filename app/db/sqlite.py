import json
import os
import sqlite3
import threading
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

_ALLOWED_COLORS = frozenset({"amber", "rose", "sage", "blue"})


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


_init_local = threading.local()


def _connect():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=10.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    return conn


def _tables_ready(conn) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='video_tasks'"
    ).fetchone()
    return row is not None


@contextmanager
def get_conn():
    conn = _connect()
    # 自愈：若 work/bili_note.db 被外部删除/替换成了空库，自动重建表结构，避免接口持续 500
    if not getattr(_init_local, "in_init", False) and not _tables_ready(conn):
        conn.close()
        init_db()
        conn = _connect()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db() -> None:
    _init_local.in_init = True
    try:
        _init_db_inner()
    finally:
        _init_local.in_init = False


def _init_db_inner() -> None:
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
                updated_at        TEXT NOT NULL,
                graph_x           REAL,
                graph_y           REAL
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
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS note_links (
                id             INTEGER PRIMARY KEY AUTOINCREMENT,
                source_task_id TEXT NOT NULL,
                target_task_id TEXT NOT NULL,
                relation_label TEXT DEFAULT '',
                created_at     TEXT NOT NULL,
                CHECK (source_task_id != target_task_id),
                UNIQUE (source_task_id, target_task_id),
                FOREIGN KEY (source_task_id) REFERENCES video_tasks(task_id) ON DELETE CASCADE,
                FOREIGN KEY (target_task_id) REFERENCES video_tasks(task_id) ON DELETE CASCADE
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS note_annotations (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                task_id     TEXT NOT NULL,
                anchor_text TEXT NOT NULL,
                note_text   TEXT DEFAULT '',
                color       TEXT DEFAULT 'amber',
                created_at  TEXT NOT NULL,
                FOREIGN KEY (task_id) REFERENCES video_tasks(task_id) ON DELETE CASCADE
            )
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_annotations_task_id ON note_annotations(task_id)"
        )

        cols = {r["name"] for r in conn.execute("PRAGMA table_info(video_tasks)").fetchall()}
        if "graph_x" not in cols:
            conn.execute("ALTER TABLE video_tasks ADD COLUMN graph_x REAL")
        if "graph_y" not in cols:
            conn.execute("ALTER TABLE video_tasks ADD COLUMN graph_y REAL")


def seed_default_from_env() -> bool:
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


def rename_task(task_id: str, title: str) -> dict[str, Any] | None:
    existing = get_task(task_id)
    if not existing:
        return None
    update_task(task_id, title=title)
    return get_task(task_id)


def list_tasks(limit: int = 50) -> list[dict[str, Any]]:
    safe_limit = max(1, min(200, int(limit)))
    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT t.*,
              (SELECT COUNT(*) FROM note_annotations a WHERE a.task_id = t.task_id) AS annotation_count,
              (SELECT COUNT(*) FROM note_links l WHERE l.source_task_id = t.task_id OR l.target_task_id = t.task_id) AS link_count
            FROM video_tasks t
            ORDER BY t.created_at DESC
            LIMIT ?
            """,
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


def list_note_links(task_id: str) -> list[dict[str, Any]]:
    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT
                l.id, l.source_task_id, l.target_task_id, l.relation_label, l.created_at,
                CASE WHEN l.source_task_id = ? THEN l.target_task_id ELSE l.source_task_id END AS peer_task_id,
                CASE WHEN l.source_task_id = ? THEN 'out' ELSE 'in' END AS direction,
                t.title AS peer_title,
                t.video_url AS peer_video_url,
                t.platform AS peer_platform,
                t.status AS peer_status
            FROM note_links l
            JOIN video_tasks t
              ON t.task_id = CASE WHEN l.source_task_id = ? THEN l.target_task_id ELSE l.source_task_id END
            WHERE l.source_task_id = ? OR l.target_task_id = ?
            ORDER BY l.created_at DESC
            """,
            (task_id, task_id, task_id, task_id, task_id),
        ).fetchall()
    return [dict(r) for r in rows]


def create_note_link(
    source_task_id: str,
    target_task_id: str,
    relation_label: str = "",
) -> dict[str, Any]:
    if source_task_id == target_task_id:
        raise ValueError("不能将笔记关联到它自己")

    with get_conn() as conn:
        src = conn.execute("SELECT task_id FROM video_tasks WHERE task_id = ?", (source_task_id,)).fetchone()
        dst = conn.execute("SELECT task_id FROM video_tasks WHERE task_id = ?", (target_task_id,)).fetchone()
        if not src or not dst:
            raise LookupError("源笔记或目标笔记不存在")

        dup = conn.execute(
            """
            SELECT id FROM note_links
            WHERE (source_task_id = ? AND target_task_id = ?)
               OR (source_task_id = ? AND target_task_id = ?)
            """,
            (source_task_id, target_task_id, target_task_id, source_task_id),
        ).fetchone()
        if dup:
            raise ValueError("这两份笔记已经建立过关联了")

        now = _now_iso()
        cur = conn.execute(
            """
            INSERT INTO note_links (source_task_id, target_task_id, relation_label, created_at)
            VALUES (?, ?, ?, ?)
            """,
            (source_task_id, target_task_id, relation_label.strip()[:40], now),
        )
        link_id = cur.lastrowid

    links = list_note_links(source_task_id)
    for item in links:
        if item["id"] == link_id:
            return item
    return {"id": link_id, "source_task_id": source_task_id, "target_task_id": target_task_id}


def delete_note_link(link_id: int) -> bool:
    with get_conn() as conn:
        cur = conn.execute("DELETE FROM note_links WHERE id = ?", (link_id,))
        return cur.rowcount > 0

def update_task_position(task_id: str, x: float, y: float) -> bool:
    with get_conn() as conn:
        cur = conn.execute(
            "UPDATE video_tasks SET graph_x = ?, graph_y = ?, updated_at = ? WHERE task_id = ?",
            (round(float(x), 1), round(float(y), 1), _now_iso(), task_id),
        )
        return cur.rowcount > 0


def get_graph_data() -> dict[str, Any]:
    with get_conn() as conn:
        task_rows = conn.execute(
            """
            SELECT task_id, title, video_url, platform, style, model_name,
                   graph_x, graph_y, created_at
            FROM video_tasks
            WHERE status = 'SUCCESS'
            ORDER BY created_at ASC
            """
        ).fetchall()

        ann_rows = conn.execute(
            """
            SELECT id, task_id, anchor_text, note_text, color, created_at
            FROM note_annotations
            ORDER BY id ASC
            """
        ).fetchall()

        link_rows = conn.execute(
            """
            SELECT l.id, l.source_task_id, l.target_task_id, l.relation_label, l.created_at
            FROM note_links l
            JOIN video_tasks s ON s.task_id = l.source_task_id AND s.status = 'SUCCESS'
            JOIN video_tasks t ON t.task_id = l.target_task_id AND t.status = 'SUCCESS'
            ORDER BY l.id ASC
            """
        ).fetchall()

    anns_by_task: dict[str, list[dict[str, Any]]] = {}
    for a in ann_rows:
        ad = dict(a)
        anns_by_task.setdefault(ad["task_id"], []).append(ad)

    nodes = []
    for r in task_rows:
        d = dict(r)
        d["annotations"] = anns_by_task.get(d["task_id"], [])
        nodes.append(d)

    edges = [dict(l) for l in link_rows]
    return {"nodes": nodes, "edges": edges}


def list_annotations(task_id: str) -> list[dict[str, Any]]:
    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT id, task_id, anchor_text, note_text, color, created_at
            FROM note_annotations
            WHERE task_id = ?
            ORDER BY id ASC
            """,
            (task_id,),
        ).fetchall()
    return [dict(r) for r in rows]


def create_annotation(
    task_id: str,
    anchor_text: str,
    note_text: str = "",
    color: str = "amber",
) -> dict[str, Any]:
    anchor = anchor_text.strip()[:200]
    if not anchor:
        raise ValueError("标注锚点文本不能为空")
    safe_color = color if color in _ALLOWED_COLORS else "amber"

    with get_conn() as conn:
        exists = conn.execute("SELECT task_id FROM video_tasks WHERE task_id = ?", (task_id,)).fetchone()
        if not exists:
            raise LookupError("任务不存在")

        now = _now_iso()
        cur = conn.execute(
            """
            INSERT INTO note_annotations (task_id, anchor_text, note_text, color, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (task_id, anchor, note_text.strip()[:500], safe_color, now),
        )
        row = conn.execute(
            "SELECT id, task_id, anchor_text, note_text, color, created_at FROM note_annotations WHERE id = ?",
            (cur.lastrowid,),
        ).fetchone()
    return dict(row)


def delete_annotation(annotation_id: int) -> bool:
    with get_conn() as conn:
        cur = conn.execute("DELETE FROM note_annotations WHERE id = ?", (annotation_id,))
        return cur.rowcount > 0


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
        if deleted:
            has_default = conn.execute("SELECT 1 FROM models WHERE is_default = 1 LIMIT 1").fetchone()
            if not has_default:
                first = conn.execute("SELECT id FROM models ORDER BY id ASC LIMIT 1").fetchone()
                if first:
                    conn.execute("UPDATE models SET is_default = 1 WHERE id = ?", (first["id"],))
        return deleted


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
    
    

 