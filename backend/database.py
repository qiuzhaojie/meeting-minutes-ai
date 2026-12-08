"""SQLite 数据访问层：建表、兼容升级、CRUD 与 JSON 快照同步。"""
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Tuple
import hashlib
import json
import re
import secrets
import sqlite3

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
DB_PATH = DATA_DIR / "meeting_minutes.db"
SNAPSHOT_PATH = DATA_DIR / "snapshot.json"

SCHEMA: Dict[str, str] = {
    "meetings": """
        CREATE TABLE IF NOT EXISTS meetings (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NOT NULL DEFAULT '',
            meeting_type TEXT DEFAULT '',
            raw_note TEXT DEFAULT '',
            meeting_date TEXT DEFAULT '',
            location TEXT DEFAULT '',
            attendees TEXT DEFAULT '',
            created_at TEXT DEFAULT '',
            recorder TEXT DEFAULT '',
            recorder_id TEXT DEFAULT ''
        )
    """,
    "minutes": """
        CREATE TABLE IF NOT EXISTS minutes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            meeting_id INTEGER NOT NULL DEFAULT 0,
            title TEXT DEFAULT '',
            summary TEXT DEFAULT '',
            topics TEXT DEFAULT '[]',
            decisions TEXT DEFAULT '[]',
            action_items TEXT DEFAULT '[]',
            risks TEXT DEFAULT '[]',
            per_item_results TEXT DEFAULT '[]',
            need_human_review INTEGER DEFAULT 1,
            knowledge_base_hits TEXT DEFAULT '[]',
            workflow_status TEXT DEFAULT 'draft',
            review_action TEXT DEFAULT '',
            human_note TEXT DEFAULT '',
            reviewer_id TEXT DEFAULT '',
            reviewer_role TEXT DEFAULT '',
            reviewed_at TEXT DEFAULT '',
            created_at TEXT DEFAULT ''
        )
    """,
    "op_logs": """
        CREATE TABLE IF NOT EXISTS op_logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            operator_id TEXT DEFAULT '',
            operator_role TEXT DEFAULT '',
            target_type TEXT DEFAULT '',
            target_id TEXT DEFAULT '',
            action TEXT DEFAULT '',
            before_value TEXT DEFAULT '',
            after_value TEXT DEFAULT '',
            result TEXT DEFAULT '',
            created_at TEXT DEFAULT ''
        )
    """,
    "kb_reports": """
        CREATE TABLE IF NOT EXISTS kb_reports (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            meeting_id INTEGER NOT NULL DEFAULT 0,
            minute_id INTEGER NOT NULL DEFAULT 0,
            summary TEXT DEFAULT '',
            items TEXT DEFAULT '[]',
            need_human_review INTEGER DEFAULT 1,
            created_at TEXT DEFAULT ''
        )
    """,
    "ai_runs": """
        CREATE TABLE IF NOT EXISTS ai_runs (
            run_id TEXT PRIMARY KEY,
            target_id INTEGER DEFAULT 0,
            minute_id INTEGER DEFAULT 0,
            task_name TEXT DEFAULT '',
            input_summary TEXT DEFAULT '',
            output_result TEXT DEFAULT '',
            run_status TEXT DEFAULT '',
            need_human_review INTEGER DEFAULT 1,
            human_decision TEXT DEFAULT '',
            human_comment TEXT DEFAULT '',
            created_at TEXT DEFAULT ''
        )
    """,
    "users": """
        CREATE TABLE IF NOT EXISTS users (
            id TEXT PRIMARY KEY,
            username TEXT NOT NULL UNIQUE,
            password_salt TEXT DEFAULT '',
            password_hash TEXT DEFAULT '',
            name TEXT DEFAULT '',
            role TEXT DEFAULT 'attendee',
            is_active INTEGER DEFAULT 1,
            is_demo INTEGER DEFAULT 0,
            created_at TEXT DEFAULT ''
        )
    """,
    "sessions": """
        CREATE TABLE IF NOT EXISTS sessions (
            token TEXT PRIMARY KEY,
            user_id TEXT DEFAULT '',
            expires_at TEXT DEFAULT '',
            created_at TEXT DEFAULT ''
        )
    """,
    "risk_alerts": """
        CREATE TABLE IF NOT EXISTS risk_alerts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            actor_id TEXT DEFAULT '',
            actor_name TEXT DEFAULT '',
            username TEXT DEFAULT '',
            action TEXT DEFAULT '',
            target_type TEXT DEFAULT '',
            target_id TEXT DEFAULT '',
            reason TEXT DEFAULT '',
            level TEXT DEFAULT 'warning',
            status TEXT DEFAULT 'open',
            ip TEXT DEFAULT '',
            detail TEXT DEFAULT '',
            created_at TEXT DEFAULT ''
        )
    """,
}

# 旧库升级用：只声明列名与类型，避免 ALTER TABLE 携带 NOT NULL 约束失败
COLUMN_TYPES: Dict[str, Dict[str, str]] = {
    "meetings": {
        "title": "TEXT", "meeting_type": "TEXT", "raw_note": "TEXT",
        "meeting_date": "TEXT", "location": "TEXT", "attendees": "TEXT",
        "created_at": "TEXT", "recorder": "TEXT", "recorder_id": "TEXT",
    },
    "minutes": {
        "meeting_id": "INTEGER", "title": "TEXT", "summary": "TEXT",
        "topics": "TEXT", "decisions": "TEXT", "action_items": "TEXT",
        "risks": "TEXT", "per_item_results": "TEXT", "need_human_review": "INTEGER",
        "knowledge_base_hits": "TEXT", "workflow_status": "TEXT",
        "review_action": "TEXT", "human_note": "TEXT",
        "reviewer_id": "TEXT", "reviewer_role": "TEXT",
        "reviewed_at": "TEXT", "created_at": "TEXT",
    },
    "op_logs": {
        "operator_id": "TEXT", "operator_role": "TEXT", "target_type": "TEXT",
        "target_id": "TEXT", "action": "TEXT", "before_value": "TEXT",
        "after_value": "TEXT", "result": "TEXT", "created_at": "TEXT",
    },
    "kb_reports": {
        "meeting_id": "INTEGER", "minute_id": "INTEGER", "summary": "TEXT",
        "items": "TEXT", "need_human_review": "INTEGER", "created_at": "TEXT",
    },
    "ai_runs": {
        "target_id": "INTEGER", "minute_id": "INTEGER", "task_name": "TEXT", "input_summary": "TEXT",
        "output_result": "TEXT", "run_status": "TEXT", "need_human_review": "INTEGER",
        "human_decision": "TEXT", "human_comment": "TEXT", "created_at": "TEXT",
    },
    "users": {
        "username": "TEXT", "password_salt": "TEXT", "password_hash": "TEXT",
        "name": "TEXT", "role": "TEXT", "is_active": "INTEGER",
        "is_demo": "INTEGER", "created_at": "TEXT",
    },
    "sessions": {
        "user_id": "TEXT", "expires_at": "TEXT", "created_at": "TEXT",
    },
    "risk_alerts": {
        "actor_id": "TEXT", "actor_name": "TEXT", "username": "TEXT",
        "action": "TEXT", "target_type": "TEXT", "target_id": "TEXT",
        "reason": "TEXT", "level": "TEXT", "status": "TEXT",
        "ip": "TEXT", "detail": "TEXT", "created_at": "TEXT",
    },
}

JSON_FIELDS: Dict[str, set] = {
    "minutes": {"topics", "decisions", "action_items", "risks", "per_item_results", "knowledge_base_hits"},
    "kb_reports": {"items"},
    "op_logs": {"before_value", "after_value"},
    "ai_runs": {"output_result"},
}

BOOL_FIELDS: Dict[str, set] = {
    "minutes": {"need_human_review"},
    "kb_reports": {"need_human_review"},
    "ai_runs": {"need_human_review"},
    "users": {"is_active", "is_demo"},
}


def now() -> str:
    """返回当前本地时间文本。"""
    return datetime.now().isoformat(timespec="seconds")


# 演示账号：用户名 / 初始密码写在登录页角落，仅用于本地演示，可随时在页面中删除
DEMO_USERS = [
    {"id": "u_organizer", "username": "organizer", "password": "Org@123456",
     "name": "李组织", "role": "organizer"},
    {"id": "u_attendee", "username": "zhangsan", "password": "Zhang@123456",
     "name": "张三", "role": "attendee"},
    {"id": "u_attendee2", "username": "lisi", "password": "Li@123456",
     "name": "李四", "role": "attendee"},
]


def hash_password(password: str) -> Tuple[str, str]:
    """生成盐值与 PBKDF2 密码摘要，避免明文存储。"""
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), bytes.fromhex(salt), 120_000
    ).hex()
    return salt, digest


def verify_password(password: str, salt: str, expected: str) -> bool:
    """校验登录密码。"""
    try:
        digest = hashlib.pbkdf2_hmac(
            "sha256", password.encode("utf-8"), bytes.fromhex(salt or ""), 120_000
        ).hex()
    except (ValueError, TypeError):
        return False
    return secrets.compare_digest(digest, expected or "")


def get_conn() -> sqlite3.Connection:
    """创建数据库连接。"""
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def _to_db_text(value: Any) -> str:
    """把写入 TEXT 列的值统一转成字符串。"""
    if value is None:
        return ""
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, bool):
        return "1" if value else "0"
    return str(value)


def _decode_value(table: str, key: str, value: Any) -> Any:
    """读取时把 JSON 文本与布尔标记还原。"""
    if key in BOOL_FIELDS.get(table, set()):
        return bool(value)
    if key in JSON_FIELDS.get(table, set()) and isinstance(value, str) and value:
        try:
            return json.loads(value)
        except json.JSONDecodeError:
            return value
    return value


def _row_to_dict(row: sqlite3.Row, table: str) -> Dict[str, Any]:
    """把数据库行转成接口可用的字典。"""
    return {key: _decode_value(table, key, row[key]) for key in row.keys()}


def sync_snapshot(conn: sqlite3.Connection) -> None:
    """每次写入后把全量数据同步为 data/snapshot.json。"""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    try:
        database_label = str(DB_PATH.relative_to(BASE_DIR)).replace("\\", "/")
    except ValueError:
        database_label = str(DB_PATH).replace("\\", "/")
    snapshot: Dict[str, Any] = {
        "generated_at": now(),
        "database": database_label,
        "tables": {},
    }
    for table in SCHEMA:
        rows = conn.execute(f"SELECT * FROM {table} ORDER BY rowid DESC").fetchall()
        snapshot["tables"][table] = [_row_to_dict(row, table) for row in rows]
    temp_path = SNAPSHOT_PATH.with_name("snapshot.json.tmp")
    temp_path.write_text(json.dumps(snapshot, ensure_ascii=False, indent=2), encoding="utf-8")
    temp_path.replace(SNAPSHOT_PATH)


@contextmanager
def transaction() -> Iterator[sqlite3.Connection]:
    """写事务封装：提交后立即同步 JSON 快照。"""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    conn = get_conn()
    try:
        yield conn
        conn.commit()
        sync_snapshot(conn)
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _ensure_columns(conn: sqlite3.Connection) -> None:
    """旧库兼容：缺列时逐列 ALTER TABLE 补齐。"""
    for table, columns in COLUMN_TYPES.items():
        existing = {row[1] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
        for name, column_type in columns.items():
            if name not in existing:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {column_type}")


def init_db() -> None:
    """初始化数据库结构、演示账号并生成首份快照。"""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    with transaction() as conn:
        for table, ddl in SCHEMA.items():
            conn.execute(ddl)
        _ensure_columns(conn)
    ensure_seed_users()


# ------------------------- 用户、会话与风险告警 -------------------------

def ensure_seed_users() -> None:
    """仅首次初始化写入演示账号；用户删除后不会被自动恢复。"""
    with transaction() as conn:
        if conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]:
            return
        for item in DEMO_USERS:
            salt, digest = hash_password(item["password"])
            conn.execute(
                """INSERT OR IGNORE INTO users
                   (id, username, password_salt, password_hash, name, role, is_active, is_demo, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, 1, 1, ?)""",
                (item["id"], item["username"], salt, digest, item["name"], item["role"], now()),
            )


def list_users() -> List[Dict[str, Any]]:
    """查询全部账号（不含密码摘要）。"""
    conn = get_conn()
    try:
        rows = conn.execute("SELECT * FROM users ORDER BY created_at DESC, username").fetchall()
        return [_row_to_dict(row, "users") for row in rows]
    finally:
        conn.close()


def get_user(user_id: str) -> Optional[Dict[str, Any]]:
    """按 ID 查询账号。"""
    conn = get_conn()
    try:
        row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        return _row_to_dict(row, "users") if row else None
    finally:
        conn.close()


def get_user_by_username(username: str) -> Optional[Dict[str, Any]]:
    """按用户名查询账号，用于登录。"""
    conn = get_conn()
    try:
        row = conn.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()
        return _row_to_dict(row, "users") if row else None
    finally:
        conn.close()


def insert_user(data: Dict[str, Any]) -> str:
    """新增账号，返回用户 ID。"""
    user_id = _clean_text(data.get("id")) or "u_" + secrets.token_hex(6)
    salt, digest = hash_password(_clean_text(data.get("password"), "Demo@123456"))
    with transaction() as conn:
        conn.execute(
            """INSERT INTO users
               (id, username, password_salt, password_hash, name, role, is_active, is_demo, created_at)
               VALUES (?, ?, ?, ?, ?, ?, 1, 0, ?)""",
            (
                user_id, _clean_text(data.get("username")), salt, digest,
                _clean_text(data.get("name"), _clean_text(data.get("username"))),
                "organizer" if data.get("role") == "organizer" else "attendee",
                now(),
            ),
        )
    return user_id


def _clean_text(value: Any, default: str = "") -> str:
    """文本字段统一清洗。"""
    if value is None:
        return default
    return str(value).strip() or default


def set_user_active(user_id: str, active: bool) -> bool:
    """启用或停用账号；停用时同步注销其会话。"""
    with transaction() as conn:
        cursor = conn.execute(
            "UPDATE users SET is_active = ? WHERE id = ?", (1 if active else 0, user_id)
        )
        if not active:
            conn.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))
        return cursor.rowcount > 0


def reset_user_password(user_id: str, password: str) -> bool:
    """重置账号密码并注销旧会话。"""
    salt, digest = hash_password(password)
    with transaction() as conn:
        cursor = conn.execute(
            "UPDATE users SET password_salt = ?, password_hash = ? WHERE id = ?",
            (salt, digest, user_id),
        )
        conn.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))
        return cursor.rowcount > 0


def delete_user(user_id: str) -> bool:
    """删除账号及其会话；历史业务数据保留。"""
    with transaction() as conn:
        conn.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))
        cursor = conn.execute("DELETE FROM users WHERE id = ?", (user_id,))
        return cursor.rowcount > 0


def count_active_organizers() -> int:
    """统计启用中的组织者数量，避免删除最后一个管理员。"""
    conn = get_conn()
    try:
        return conn.execute(
            "SELECT COUNT(*) FROM users WHERE role = 'organizer' AND is_active = 1"
        ).fetchone()[0]
    finally:
        conn.close()


def create_session(user_id: str, hours: int = 12) -> str:
    """创建登录会话，默认 12 小时有效。"""
    token = secrets.token_urlsafe(32)
    expires_at = (datetime.now() + timedelta(hours=hours)).isoformat(timespec="seconds")
    with transaction() as conn:
        conn.execute("DELETE FROM sessions WHERE expires_at < ?", (now(),))
        conn.execute(
            "INSERT INTO sessions (token, user_id, expires_at, created_at) VALUES (?, ?, ?, ?)",
            (token, user_id, expires_at, now()),
        )
    return token


def get_session_user(token: str) -> Optional[Dict[str, Any]]:
    """按 Token 查询有效登录用户。"""
    if not token:
        return None
    conn = get_conn()
    try:
        row = conn.execute(
            """SELECT u.* FROM sessions s JOIN users u ON u.id = s.user_id
               WHERE s.token = ? AND s.expires_at > ? AND u.is_active = 1""",
            (token, now()),
        ).fetchone()
        return _row_to_dict(row, "users") if row else None
    finally:
        conn.close()


def delete_session(token: str) -> bool:
    """注销会话。"""
    with transaction() as conn:
        cursor = conn.execute("DELETE FROM sessions WHERE token = ?", (token,))
        return cursor.rowcount > 0


def insert_risk_alert(data: Dict[str, Any]) -> int:
    """写入风险告警，用于风险警报页面。"""
    with transaction() as conn:
        cursor = conn.execute(
            """INSERT INTO risk_alerts
               (actor_id, actor_name, username, action, target_type, target_id,
                reason, level, status, ip, detail, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'open', ?, ?, ?)""",
            (
                _clean_text(data.get("actor_id")),
                _clean_text(data.get("actor_name")),
                _clean_text(data.get("username")),
                _clean_text(data.get("action")),
                _clean_text(data.get("target_type")),
                _clean_text(data.get("target_id")),
                _clean_text(data.get("reason")),
                _clean_text(data.get("level"), "warning"),
                _clean_text(data.get("ip")),
                _clean_text(data.get("detail")),
                _clean_text(data.get("created_at"), now()),
            ),
        )
        return int(cursor.lastrowid)


def list_risk_alerts(limit: int = 200) -> List[Dict[str, Any]]:
    """查询风险告警，最新在前。"""
    conn = get_conn()
    try:
        rows = conn.execute(
            "SELECT * FROM risk_alerts ORDER BY id DESC LIMIT ?", (max(1, min(int(limit), 1000)),)
        ).fetchall()
        return [_row_to_dict(row, "risk_alerts") for row in rows]
    finally:
        conn.close()


def count_open_risk_alerts() -> int:
    """统计未处理风险数量。"""
    conn = get_conn()
    try:
        return conn.execute(
            "SELECT COUNT(*) FROM risk_alerts WHERE status = 'open'"
        ).fetchone()[0]
    finally:
        conn.close()


def set_risk_status(alert_id: int, status: str) -> bool:
    """标记风险为已处理或重新打开。"""
    with transaction() as conn:
        cursor = conn.execute(
            "UPDATE risk_alerts SET status = ? WHERE id = ?",
            ("resolved" if status == "resolved" else "open", alert_id),
        )
        return cursor.rowcount > 0


def delete_risk_alert(alert_id: int) -> bool:
    """删除单条风险告警。"""
    with transaction() as conn:
        cursor = conn.execute("DELETE FROM risk_alerts WHERE id = ?", (alert_id,))
        return cursor.rowcount > 0


def clear_risk_alerts(status: str = "") -> int:
    """清空风险告警；传入 resolved 时仅清理已处理记录。"""
    with transaction() as conn:
        if status == "resolved":
            cursor = conn.execute("DELETE FROM risk_alerts WHERE status = 'resolved'")
        else:
            cursor = conn.execute("DELETE FROM risk_alerts")
        return cursor.rowcount


def health_status() -> Dict[str, Any]:
    """健康检查：返回服务与数据库状态。"""
    try:
        conn = get_conn()
        try:
            names = {row[0] for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()}
            missing = [name for name in SCHEMA if name not in names]
            counts = {
                name: conn.execute(f"SELECT COUNT(*) FROM {name}").fetchone()[0]
                for name in SCHEMA if name in names
            }
        finally:
            conn.close()
        if missing:
            return {
                "status": "error",
                "database": {"status": "error", "missing_tables": missing, "path": str(DB_PATH)},
            }
        return {
            "status": "ok",
            "database": {
                "status": "ok",
                "path": str(DB_PATH.relative_to(BASE_DIR)).replace("\\", "/"),
                "tables": counts,
            },
        }
    except Exception as exc:
        return {"status": "error", "database": {"status": "error", "message": str(exc)}}


# ------------------------- 会议记录 -------------------------

def insert_meeting(data: Dict[str, Any]) -> int:
    """新增会议记录；记录人ID由调用方从身份信息写入。"""
    with transaction() as conn:
        cursor = conn.execute(
            """INSERT INTO meetings (
                   title, meeting_type, raw_note, meeting_date, location, attendees,
                   created_at, recorder, recorder_id
               ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                _to_db_text(data.get("title")),
                _to_db_text(data.get("meeting_type")),
                _to_db_text(data.get("raw_note")),
                _to_db_text(data.get("meeting_date")),
                _to_db_text(data.get("location")),
                _to_db_text(data.get("attendees")),
                _to_db_text(data.get("created_at") or now()),
                _to_db_text(data.get("recorder")),
                _to_db_text(data.get("recorder_id")),
            ),
        )
        return int(cursor.lastrowid)


def update_meeting(meeting_id: int, data: Dict[str, Any]) -> bool:
    """更新会议记录；记录人ID不允许被请求体覆盖。"""
    with transaction() as conn:
        cursor = conn.execute(
            """UPDATE meetings SET title = ?, meeting_type = ?, raw_note = ?,
               meeting_date = ?, location = ?, attendees = ?, recorder = ?
               WHERE id = ?""",
            (
                _to_db_text(data.get("title")),
                _to_db_text(data.get("meeting_type")),
                _to_db_text(data.get("raw_note")),
                _to_db_text(data.get("meeting_date")),
                _to_db_text(data.get("location")),
                _to_db_text(data.get("attendees")),
                _to_db_text(data.get("recorder")),
                meeting_id,
            ),
        )
        return cursor.rowcount > 0


def delete_meeting(meeting_id: int) -> bool:
    """删除会议记录及其纪要，审计日志与运行记录保留。"""
    with transaction() as conn:
        conn.execute("DELETE FROM minutes WHERE meeting_id = ?", (meeting_id,))
        cursor = conn.execute("DELETE FROM meetings WHERE id = ?", (meeting_id,))
        return cursor.rowcount > 0


def get_meeting(meeting_id: int) -> Optional[Dict[str, Any]]:
    """按 ID 查询会议记录。"""
    conn = get_conn()
    try:
        row = conn.execute("SELECT * FROM meetings WHERE id = ?", (meeting_id,)).fetchone()
        return _row_to_dict(row, "meetings") if row else None
    finally:
        conn.close()


def list_meetings() -> List[Dict[str, Any]]:
    """查询全部会议记录。"""
    conn = get_conn()
    try:
        rows = conn.execute("SELECT * FROM meetings ORDER BY id DESC").fetchall()
        return [_row_to_dict(row, "meetings") for row in rows]
    finally:
        conn.close()


# ------------------------- 纪要结果 -------------------------

def insert_minute(data: Dict[str, Any]) -> int:
    """新增一条纪要结果，重新生成时保留历史版本并继承已有待办进度。"""
    meeting_id = int(data.get("meeting_id") or 0)
    items = normalize_action_items(data.get("action_items"), meeting_id)
    previous = get_latest_minute(meeting_id) if meeting_id else None
    if previous:
        inherit_action_item_progress(items, previous.get("action_items"))
    with transaction() as conn:
        cursor = conn.execute(
            """INSERT INTO minutes (
                   meeting_id, title, summary, topics, decisions, action_items, risks,
                   per_item_results, need_human_review, knowledge_base_hits, workflow_status,
                   review_action, human_note, reviewed_at, created_at
               ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                meeting_id,
                _to_db_text(data.get("title")),
                _to_db_text(data.get("summary")),
                _to_db_text(data.get("topics")),
                _to_db_text(data.get("decisions")),
                _to_db_text(items),
                _to_db_text(data.get("risks")),
                _to_db_text(data.get("per_item_results")),
                1,
                _to_db_text(data.get("knowledge_base_hits")),
                _to_db_text(data.get("workflow_status") or "draft"),
                "",
                "",
                "",
                _to_db_text(data.get("created_at") or now()),
            ),
        )
        return int(cursor.lastrowid)


def get_minute(minute_id: int) -> Optional[Dict[str, Any]]:
    """按 ID 查询纪要。"""
    conn = get_conn()
    try:
        row = conn.execute("SELECT * FROM minutes WHERE id = ?", (minute_id,)).fetchone()
        return _row_to_dict(row, "minutes") if row else None
    finally:
        conn.close()


def get_latest_minute(meeting_id: int) -> Optional[Dict[str, Any]]:
    """查询会议的最新纪要用 meet_id 定位。"""
    conn = get_conn()
    try:
        row = conn.execute(
            "SELECT * FROM minutes WHERE meeting_id = ? ORDER BY id DESC LIMIT 1",
            (meeting_id,),
        ).fetchone()
        return _row_to_dict(row, "minutes") if row else None
    finally:
        conn.close()


def list_minutes() -> List[Dict[str, Any]]:
    """查询全部纪要。"""
    conn = get_conn()
    try:
        rows = conn.execute("SELECT * FROM minutes ORDER BY id DESC").fetchall()
        return [_row_to_dict(row, "minutes") for row in rows]
    finally:
        conn.close()


def list_minutes_by_meeting(meeting_id: int) -> List[Dict[str, Any]]:
    """查询某次会议的全部纪要版本，最新在前。"""
    conn = get_conn()
    try:
        rows = conn.execute(
            "SELECT * FROM minutes WHERE meeting_id = ? ORDER BY id DESC",
            (meeting_id,),
        ).fetchall()
        return [_row_to_dict(row, "minutes") for row in rows]
    finally:
        conn.close()


def update_minute_review(
    minute_id: int,
    action: str,
    note: str,
    reviewed_at: str,
    reviewer_id: str = "",
    reviewer_role: str = "",
) -> bool:
    """仅更新人工复核字段，不触碰AI结论与原文；同时记录复核人身份。"""
    with transaction() as conn:
        workflow_status = "archived" if action == "adopted" else "feedback"
        cursor = conn.execute(
            """UPDATE minutes SET review_action = ?, human_note = ?, reviewed_at = ?,
               reviewer_id = ?, reviewer_role = ?, workflow_status = ? WHERE id = ?""",
            (
                action, note, reviewed_at, _to_db_text(reviewer_id),
                _to_db_text(reviewer_role), workflow_status, minute_id,
            ),
        )
        return cursor.rowcount > 0


TODO_STATUSES = ("pending", "in_progress", "done", "overdue")
WORKFLOW_STATUSES = ("draft", "submitted", "feedback", "revising", "archived")


def update_minute_workflow(minute_id: int, status: str) -> bool:
    """更新纪要的工作流状态。"""
    if status not in WORKFLOW_STATUSES:
        return False
    with transaction() as conn:
        cursor = conn.execute(
            "UPDATE minutes SET workflow_status = ? WHERE id = ?", (status, minute_id)
        )
        return cursor.rowcount > 0


def normalize_task_key(task: Any) -> str:
    """规范化任务文本：去空白、统一大小写与标点，用于跨版本识别同一项待办。"""
    text = _to_db_text(task).strip().lower()
    return re.sub(r"[\s\W_]+", "", text)


def stable_todo_id(meeting_id: int, task: Any) -> str:
    """按会议 ID 与规范化任务文本生成确定性待办编号（同一任务跨版本不变）。"""
    digest = hashlib.sha1(
        f"{int(meeting_id or 0)}|{normalize_task_key(task)}".encode("utf-8")
    ).hexdigest()[:10]
    return f"todo_{int(meeting_id or 0)}_{digest}"


def normalize_action_items(items: Any, meeting_id: int = 0) -> List[Dict[str, Any]]:
    """给每条待办补稳定 ID 与初始状态，便于跨版本跟踪闭环。

    meeting_id 传入时，新生成的待办使用确定性编号；已有 ID 的旧数据保留原编号，
    保证历史库平滑升级。
    """
    result: List[Dict[str, Any]] = []
    source = items if isinstance(items, list) else []
    for item in source:
        row = dict(item) if isinstance(item, dict) else {"task": _to_db_text(item)}
        todo_id = _to_db_text(row.get("id")).strip()
        if not todo_id:
            todo_id = stable_todo_id(meeting_id, row.get("task", ""))
        row["id"] = todo_id
        status = _to_db_text(row.get("status")).strip()
        row["status"] = status if status in TODO_STATUSES else "pending"
        result.append(row)
    return result


def inherit_action_item_progress(
    new_items: List[Dict[str, Any]], old_items: Any
) -> List[Dict[str, Any]]:
    """重新生成时，把上一版待办的进度对齐到新版同一任务上。

    优先按稳定编号匹配，编号不同（旧数据）时回退到规范化任务文本匹配。
    """
    source = old_items if isinstance(old_items, list) else []
    by_id: Dict[str, Dict[str, Any]] = {}
    by_task: Dict[str, Dict[str, Any]] = {}
    for old in source:
        if not isinstance(old, dict):
            continue
        old_id = _to_db_text(old.get("id")).strip()
        if old_id:
            by_id.setdefault(old_id, old)
        by_task.setdefault(normalize_task_key(old.get("task", "")), old)
    for item in new_items:
        if not isinstance(item, dict):
            continue
        matched = by_id.get(_to_db_text(item.get("id")).strip()) or by_task.get(
            normalize_task_key(item.get("task", ""))
        )
        if matched is None:
            continue
        # 对齐编号，让同一任务跨版本使用同一 ID，后续状态更新可同步
        matched_id = _to_db_text(matched.get("id")).strip()
        if matched_id:
            item["id"] = matched_id
        old_status = _to_db_text(matched.get("status")).strip()
        if old_status in TODO_STATUSES:
            item["status"] = old_status
    return new_items


def update_action_item_status(minute_id: int, todo_id: str, status: str) -> bool:
    """更新待办状态，并同步到同会议所有版本的同一任务；不动 AI 结论与原文。"""
    if status not in TODO_STATUSES:
        return False
    minute = get_minute(minute_id)
    if not minute:
        return False
    meeting_id = int(minute.get("meeting_id") or 0)
    targets = list_minutes_by_meeting(meeting_id) if meeting_id else [minute]
    changed = False
    with transaction() as conn:
        for target in targets:
            items = target.get("action_items")
            if not isinstance(items, list):
                continue
            row_changed = False
            for item in items:
                if isinstance(item, dict) and _to_db_text(item.get("id")) == _to_db_text(todo_id):
                    item["status"] = status
                    row_changed = True
            if row_changed:
                conn.execute(
                    "UPDATE minutes SET action_items = ? WHERE id = ?",
                    (json.dumps(items, ensure_ascii=False), target["id"]),
                )
                changed = True
    return changed


# ------------------------- 知识库对照报告 -------------------------

def insert_kb_report(data: Dict[str, Any]) -> int:
    """新增一份知识库对照报告。"""
    with transaction() as conn:
        cursor = conn.execute(
            """INSERT INTO kb_reports (
                   meeting_id, minute_id, summary, items, need_human_review, created_at
               ) VALUES (?, ?, ?, ?, ?, ?)""",
            (
                int(data.get("meeting_id") or 0),
                int(data.get("minute_id") or 0),
                _to_db_text(data.get("summary")),
                _to_db_text(data.get("items")),
                1,
                _to_db_text(data.get("created_at") or now()),
            ),
        )
        return int(cursor.lastrowid)


def get_latest_kb_report(minute_id: int) -> Optional[Dict[str, Any]]:
    """查询某份纪要最近一次知识库对照报告。"""
    conn = get_conn()
    try:
        row = conn.execute(
            "SELECT * FROM kb_reports WHERE minute_id = ? ORDER BY id DESC LIMIT 1",
            (minute_id,),
        ).fetchone()
        return _row_to_dict(row, "kb_reports") if row else None
    finally:
        conn.close()


def list_kb_reports(minute_id: int) -> List[Dict[str, Any]]:
    """查询某份纪要的全部对照报告版本，最新在前。"""
    conn = get_conn()
    try:
        rows = conn.execute(
            "SELECT * FROM kb_reports WHERE minute_id = ? ORDER BY id DESC",
            (minute_id,),
        ).fetchall()
        return [_row_to_dict(row, "kb_reports") for row in rows]
    finally:
        conn.close()


def list_all_kb_reports() -> List[Dict[str, Any]]:
    """查询全部对照报告，用于统计规范符合率。"""
    conn = get_conn()
    try:
        rows = conn.execute("SELECT * FROM kb_reports ORDER BY id DESC").fetchall()
        return [_row_to_dict(row, "kb_reports") for row in rows]
    finally:
        conn.close()


def get_kb_report(report_id: int) -> Optional[Dict[str, Any]]:
    """按 ID 查询一份对照报告。"""
    conn = get_conn()
    try:
        row = conn.execute("SELECT * FROM kb_reports WHERE id = ?", (report_id,)).fetchone()
        return _row_to_dict(row, "kb_reports") if row else None
    finally:
        conn.close()


# ------------------------- 操作日志 -------------------------

def insert_op_log(data: Dict[str, Any]) -> int:
    """写入操作日志。"""
    with transaction() as conn:
        cursor = conn.execute(
            """INSERT INTO op_logs (
                   operator_id, operator_role, target_type, target_id, action,
                   before_value, after_value, result, created_at
               ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                _to_db_text(data.get("operator_id")),
                _to_db_text(data.get("operator_role")),
                _to_db_text(data.get("target_type")),
                _to_db_text(data.get("target_id")),
                _to_db_text(data.get("action")),
                _to_db_text(data.get("before_value")),
                _to_db_text(data.get("after_value")),
                _to_db_text(data.get("result")),
                _to_db_text(data.get("created_at") or now()),
            ),
        )
        return int(cursor.lastrowid)


def list_op_logs() -> List[Dict[str, Any]]:
    """查询全部操作日志，用于统计与审计查看。"""
    conn = get_conn()
    try:
        rows = conn.execute("SELECT * FROM op_logs ORDER BY id DESC").fetchall()
        return [_row_to_dict(row, "op_logs") for row in rows]
    finally:
        conn.close()


# ------------------------- AI运行记录 -------------------------

def insert_ai_run(data: Dict[str, Any]) -> str:
    """写入一次AI运行记录。"""
    run_id = str(data.get("run_id"))
    with transaction() as conn:
        conn.execute(
            """INSERT INTO ai_runs (
                   run_id, target_id, minute_id, task_name, input_summary, output_result,
                   run_status, need_human_review, human_decision, human_comment, created_at
               ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                run_id,
                int(data.get("target_id") or 0),
                int(data.get("minute_id") or 0),
                _to_db_text(data.get("task_name")),
                _to_db_text(data.get("input_summary")),
                _to_db_text(data.get("output_result")),
                _to_db_text(data.get("run_status")),
                1,
                "",
                "",
                _to_db_text(data.get("created_at") or now()),
            ),
        )
    return run_id


def list_ai_runs() -> List[Dict[str, Any]]:
    """查询全部AI运行记录，用于统计成功率。"""
    conn = get_conn()
    try:
        rows = conn.execute("SELECT * FROM ai_runs ORDER BY rowid DESC").fetchall()
        return [_row_to_dict(row, "ai_runs") for row in rows]
    finally:
        conn.close()


def get_latest_run(meeting_id: int) -> Optional[Dict[str, Any]]:
    """查询某次会议最近一次AI运行记录。"""
    conn = get_conn()
    try:
        row = conn.execute(
            """SELECT * FROM ai_runs WHERE target_id = ?
               ORDER BY rowid DESC LIMIT 1""",
            (meeting_id,),
        ).fetchone()
        return _row_to_dict(row, "ai_runs") if row else None
    finally:
        conn.close()


def update_ai_run_human_by_minute(
    minute_id: int, decision: str, comment: str, meeting_id: int = 0
) -> Tuple[bool, str]:
    """按所复核纪要版本回写人工复核结果到对应 AI 运行记录。

    优先按 ai_runs.minute_id 精确匹配（新数据）；旧数据没有该关联时，
    按创建时间最接近该纪要的一条生成记录兜底。返回 (是否成功, 匹配方式)。
    """
    minute = get_minute(minute_id)
    target = int(meeting_id or (minute.get("meeting_id") if minute else 0) or 0)
    with transaction() as conn:
        row = conn.execute(
            """SELECT run_id FROM ai_runs WHERE minute_id = ? AND task_name = '会议纪要生成'
               ORDER BY rowid DESC LIMIT 1""",
            (minute_id,),
        ).fetchone()
        match = "minute_id"
        if not row and target:
            # 兜底：旧库 minute_id 为 0，按会议 + 创建时间最接近纪要的一条匹配
            minute_time = (minute or {}).get("created_at", "")
            row = conn.execute(
                """SELECT run_id, created_at FROM ai_runs
                   WHERE target_id = ? AND task_name = '会议纪要生成'
                   ORDER BY rowid DESC""",
                (target,),
            ).fetchall()
            # 优先取与纪要同一时刻创建的记录，否则取最新一条
            row = next((r for r in row if r[1] == minute_time), row[0] if row else None)
            match = "time_fallback"
        if not row:
            return False, "none"
        cursor = conn.execute(
            "UPDATE ai_runs SET human_decision = ?, human_comment = ? WHERE run_id = ?",
            (decision, comment, row[0]),
        )
        return cursor.rowcount > 0, match


def update_latest_ai_run_human(meeting_id: int, decision: str, comment: str) -> bool:
    """兼容旧调用：回写到会议最近一次 AI 运行记录。新代码请用按版本回写。"""
    with transaction() as conn:
        row = conn.execute(
            """SELECT run_id FROM ai_runs WHERE target_id = ?
               ORDER BY rowid DESC LIMIT 1""",
            (meeting_id,),
        ).fetchone()
        if not row:
            return False
        cursor = conn.execute(
            "UPDATE ai_runs SET human_decision = ?, human_comment = ? WHERE run_id = ?",
            (decision, comment, row[0]),
        )
        return cursor.rowcount > 0
