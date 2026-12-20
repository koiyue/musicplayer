# -*- coding: utf-8 -*-
"""搜索记录: SQLite 持久化(含旧 JSON 迁移)."""
import json
import os
import sqlite3
import threading
import time

from sources.routes._core import S
from sources.validation.validators import _sanitize_search_history

_search_hist_lock = threading.Lock()
_search_hist_db_ready = False
_MAX_SEARCH_HISTORY = 50

def _open_search_history_db():
    """打开/初始化搜索记录 SQLite 数据库(需在 _search_hist_lock 内调用)."""
    global _search_hist_db_ready
    os.makedirs(S.DATA_DIR, exist_ok=True)
    conn = sqlite3.connect(S.SEARCH_HISTORY_DB, timeout=5.0)
    try:
        if not _search_hist_db_ready:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.execute(
                "CREATE TABLE IF NOT EXISTS search_history ("
                "  kw TEXT NOT NULL,"
                "  source TEXT NOT NULL DEFAULT '',"
                "  ts INTEGER NOT NULL,"
                "  PRIMARY KEY (kw, source)"
                ")"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_search_history_ts "
                "ON search_history (ts DESC)"
            )
            # 兼容迁移旧版 JSON 搜索记录到 SQLite
            if os.path.exists(S.SEARCH_HISTORY_LEGACY_JSON):
                cur = conn.execute("SELECT COUNT(1) FROM search_history")
                if (cur.fetchone() or (0,))[0] == 0:
                    try:
                        with open(S.SEARCH_HISTORY_LEGACY_JSON, "r", encoding="utf-8") as f:
                            raw = json.load(f)
                        legacy = raw.get("items") if isinstance(raw, dict) else raw
                        clean = _sanitize_search_history(legacy)
                        if clean:
                            conn.executemany(
                                "INSERT OR REPLACE INTO search_history (kw, source, ts) VALUES (?, ?, ?)",
                                [(x["kw"], x["source"], x["ts"]) for x in clean],
                            )
                    except Exception:
                        pass
                try:
                    os.remove(S.SEARCH_HISTORY_LEGACY_JSON)
                except OSError:
                    pass
            conn.commit()
            _search_hist_db_ready = True
        return conn
    except Exception:
        conn.close()
        raise


def _load_search_history(limit=_MAX_SEARCH_HISTORY):
    limit = max(1, min(int(limit or _MAX_SEARCH_HISTORY), _MAX_SEARCH_HISTORY))
    with _search_hist_lock:
        conn = None
        try:
            conn = _open_search_history_db()
            rows = conn.execute(
                "SELECT kw, source, ts FROM search_history ORDER BY ts DESC LIMIT ?",
                (limit,),
            ).fetchall()
            return [{"kw": r[0], "source": r[1], "ts": r[2]} for r in rows]
        except Exception:
            return []
        finally:
            if conn is not None:
                conn.close()


def _save_search_history(items):
    clean = _sanitize_search_history(items)
    with _search_hist_lock:
        conn = None
        try:
            conn = _open_search_history_db()
            with conn:
                conn.execute("DELETE FROM search_history")
                if clean:
                    conn.executemany(
                        "INSERT OR REPLACE INTO search_history (kw, source, ts) VALUES (?, ?, ?)",
                        [(x["kw"], x["source"], x["ts"]) for x in clean],
                    )
        finally:
            if conn is not None:
                conn.close()
    return clean
