"""会议纪要智能生成与待办提取系统：RESTful 接口入口。"""
from pathlib import Path
from typing import Any, Dict, List, Optional
from collections import Counter
import csv
import io
import json
import uuid

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response
from fastapi.staticfiles import StaticFiles

try:
    from . import database as db
    from . import export_service
    from . import llm_service
    from .models import (
        KnowledgeItemPayload, LoginPayload, MeetingCreate,
        PasswordResetPayload, ReviewPayload, TodoStatusPayload, UserCreatePayload,
    )
except ImportError:
    import database as db
    import export_service
    import llm_service
    from models import (
        KnowledgeItemPayload, LoginPayload, MeetingCreate,
        PasswordResetPayload, ReviewPayload, TodoStatusPayload, UserCreatePayload,
    )

BASE_DIR = Path(__file__).resolve().parent
FRONTEND_DIR = BASE_DIR.parent / "frontend"

app = FastAPI(title="会议纪要智能生成与待办提取系统", version="1.0.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


def _clean(value: Any, default: str = "") -> str:
    """把任意值转成文本。"""
    if value is None:
        return default
    if isinstance(value, str):
        return value.strip() or default
    return str(value)


def bearer_token(request: Request) -> str:
    """从 Authorization 头提取 Bearer Token。"""
    header = _clean(request.headers.get("Authorization"))
    return header[7:].strip() if header.lower().startswith("bearer ") else ""


def get_actor(request: Request) -> Dict[str, str]:
    """读取服务端注入的登录身份；不再信任任何客户端身份请求头。"""
    state = getattr(request, "state", None)
    actor = getattr(state, "actor", None) if state is not None else None
    if isinstance(actor, dict) and actor.get("id"):
        return dict(actor)
    user = db.get_session_user(bearer_token(request))
    if user:
        return {"id": user["id"], "name": user.get("name", ""), "role": user.get("role", "attendee")}
    raise HTTPException(status_code=401, detail="登录已失效，请重新登录")


@app.middleware("http")
async def auth_middleware(request: Request, call_next):
    """统一登录校验：除登录与健康检查外，所有 API 必须携带有效 Token。"""
    path = request.url.path
    if path.startswith("/api/") and path not in ("/api/auth/login", "/api/health"):
        user = db.get_session_user(bearer_token(request))
        if not user:
            _record_login_risk("未授权访问", request, "", path)
            return JSONResponse(status_code=401, content={"detail": "请先登录后再操作"})
        request.state.actor = {
            "id": user["id"], "name": user.get("name", ""), "role": user.get("role", "attendee"),
        }
    return await call_next(request)


def _record_login_risk(action: str, request: Request, username: str, detail: str = "") -> int:
    """记录登录类风险告警，避免把风险日志伪装成正常操作。"""
    ip = ""
    client = getattr(request, "client", None)
    if client is not None:
        ip = _clean(getattr(client, "host", ""))
    return db.insert_risk_alert({
        "username": username,
        "action": action,
        "target_type": "auth",
        "target_id": _clean(request.url.path),
        "reason": "检测到未授权访问或登录失败",
        "level": "high",
        "ip": ip,
        "detail": detail,
    })


def _safe(value: Any) -> str:
    """日志写入前统一脱敏并转成文本。"""
    if isinstance(value, (dict, list)):
        value = json.dumps(value, ensure_ascii=False)
    return llm_service.mask_text(_clean(value))


def log_op(
    request: Request,
    actor: Dict[str, str],
    action: str,
    target_type: str,
    target_id: Any,
    before: Any,
    after: Any,
    result: str,
) -> None:
    """写入操作日志，所有字段发送前先脱敏。"""
    db.insert_op_log({
        "operator_id": actor["id"],
        "operator_role": actor["role"],
        "target_type": target_type,
        "target_id": _clean(target_id),
        "action": action,
        "before_value": _safe(before),
        "after_value": _safe({"detail": after, "path": request.url.path}),
        "result": result,
    })


def log_denied(
    request: Request,
    actor: Dict[str, str],
    action: str,
    target_type: str,
    target_id: Any,
    reason: str,
) -> None:
    """记录越权尝试，同时生成风险告警供风险页展示。"""
    log_op(request, actor, action, target_type, target_id, {}, {"reason": reason}, "DENIED")
    ip = ""
    client = getattr(request, "client", None)
    if client is not None:
        ip = _clean(getattr(client, "host", ""))
    db.insert_risk_alert({
        "actor_id": actor.get("id", ""),
        "actor_name": actor.get("name", ""),
        "action": action,
        "target_type": target_type,
        "target_id": _clean(target_id),
        "reason": reason,
        "level": "high",
        "ip": ip,
        "detail": "接口：" + _clean(request.url.path),
    })


def require_organizer(
    request: Request,
    action: str,
    target_type: str,
    target_id: Any = "",
) -> Dict[str, str]:
    """组织者权限校验；失败写 DENIED 日志并返回 403。"""
    actor = get_actor(request)
    if actor["role"] != "organizer":
        reason = "仅组织者可执行该操作"
        log_denied(request, actor, action, target_type, target_id, reason)
        raise HTTPException(status_code=403, detail=reason)
    return actor


def require_meeting_owner(
    request: Request, meeting_id: int, action: str
) -> tuple[Dict[str, str], Dict[str, Any]]:
    """严格校验：会议记录的修改、删除与生成只能由记录人本人执行。"""
    actor = get_actor(request)
    meeting = db.get_meeting(meeting_id)
    if not meeting:
        raise HTTPException(status_code=404, detail="会议记录不存在")
    if not is_recorder(actor, meeting):
        reason = "仅记录人本人可修改、删除或重新生成该会议记录"
        log_denied(request, actor, action, "meeting", meeting_id, reason)
        raise HTTPException(status_code=403, detail=reason)
    return actor, meeting


def minute_has_owner(minute: Optional[Dict[str, Any]], actor: Dict[str, str]) -> bool:
    """判断纪要是否含有当前账号的待办；仅作数据展示，不作为查看权限依据。"""
    if not minute:
        return False
    items = minute.get("action_items")
    if not isinstance(items, list):
        try:
            items = json.loads(_clean(items, "[]"))
        except json.JSONDecodeError:
            return False
    keys = {actor["id"], actor["name"]}
    for item in items if isinstance(items, list) else []:
        if isinstance(item, dict):
            owner = _clean(item.get("owner"))
            if owner and any(key and key in owner for key in keys):
                return True
    return False


def visible_meeting(request: Request, meeting_id: int) -> Dict[str, Any]:
    """读取会议；参会人只能查看本人录入的会议，组织者可查看全部。"""
    meeting = db.get_meeting(meeting_id)
    if not meeting:
        raise HTTPException(status_code=404, detail="会议记录不存在")
    actor = get_actor(request)
    if actor["role"] == "attendee" and not is_recorder(actor, meeting):
        log_denied(request, actor, "MEETING_VIEW", "meeting", meeting_id, "非本人记录，仅记录人本人可查看")
        raise HTTPException(status_code=403, detail="无权查看该会议纪要")
    return meeting


def decorate_minute(minute: Dict[str, Any]) -> Dict[str, Any]:
    """补充会议标题、记录人ID与复核身份，便于页面展示。"""
    meeting = db.get_meeting(minute.get("meeting_id", 0))
    result = dict(minute)
    result["meeting_title"] = meeting["title"] if meeting else "已删除会议"
    result["recorder_id"] = meeting.get("recorder_id", "") if meeting else ""
    result["recorder"] = meeting.get("recorder", "") if meeting else ""
    result["workflow_status"] = _clean(result.get("workflow_status"), "draft")
    result["workflow_label"] = workflow_label(result["workflow_status"])
    role_value = _clean(result.get("reviewer_role"))
    result["reviewer_label"] = "记录人本人" if role_value == "recorder" else (
        "组织者代复核" if role_value == "organizer_proxy" else ""
    )
    return result


def reviewer_identity(actor: Dict[str, str], meeting: Dict[str, Any]) -> Dict[str, str]:
    """判定复核人身份：记录人本人优先，其余组织者按代复核处理。"""
    recorder_id = _clean(meeting.get("recorder_id"))
    if recorder_id and recorder_id == actor["id"]:
        return {"role": "recorder", "label": "记录人本人"}
    if not recorder_id and _clean(meeting.get("recorder")) == actor["name"]:
        return {"role": "recorder", "label": "记录人本人"}
    return {"role": "organizer_proxy", "label": "组织者代复核"}


# 复核相关字段：只有记录人本人或组织者可以查看
REVIEW_FIELDS = (
    "review_action", "human_note", "reviewed_at",
    "reviewer_id", "reviewer_role", "reviewer_label",
)


def is_recorder(actor: Dict[str, str], meeting_or_minute: Dict[str, Any]) -> bool:
    """判断当前账号是否为该会议的记录人本人。"""
    recorder_id = _clean(meeting_or_minute.get("recorder_id"))
    if recorder_id and recorder_id == actor["id"]:
        return True
    recorder_name = _clean(meeting_or_minute.get("recorder"))
    return bool(recorder_name and recorder_name == actor["name"])


def can_review(actor: Dict[str, str], meeting_or_minute: Dict[str, Any]) -> bool:
    """复核的查看与修改权限：记录人本人或组织者，其他人一律拒绝。"""
    return actor["role"] == "organizer" or is_recorder(actor, meeting_or_minute)


WORKFLOW_LABELS = {
    "draft": "草稿",
    "submitted": "待复核",
    "feedback": "已反馈待修改",
    "revising": "修订中",
    "archived": "已归档",
}


def workflow_label(status: str) -> str:
    """把工作流状态转成页面可读文案。"""
    return WORKFLOW_LABELS.get(_clean(status), "草稿")


def restrict_review_view(data: Dict[str, Any], actor: Dict[str, str]) -> Dict[str, Any]:
    """按权限移除复核字段，避免其他人从接口读到复核状态与意见。"""
    result = dict(data)
    allowed = can_review(actor, result)
    result["can_review"] = allowed
    if not allowed:
        for field in REVIEW_FIELDS:
            result.pop(field, None)
    return result


def decorate_meeting(meeting: Dict[str, Any]) -> Dict[str, Any]:
    """补充纪要状态与人工复核状态。"""
    latest_minute = db.get_latest_minute(meeting["id"])
    latest_run = db.get_latest_run(meeting["id"])
    result = dict(meeting)
    result["minute_status"] = "未生成"
    result["latest_minute_id"] = latest_minute["id"] if latest_minute else None
    result["review_action"] = latest_minute.get("review_action", "") if latest_minute else ""
    result["workflow_status"] = latest_minute.get("workflow_status", "draft") if latest_minute else ""
    result["need_human_review"] = bool(latest_minute.get("need_human_review")) if latest_minute else False
    result["reviewer_role"] = latest_minute.get("reviewer_role", "") if latest_minute else ""
    result["reviewer_label"] = (
        "记录人本人" if result["reviewer_role"] == "recorder" else (
            "组织者代复核" if result["reviewer_role"] == "organizer_proxy" else ""
        )
    )
    result["degraded_reason"] = ""

    if latest_run and latest_run.get("run_status") == "degraded":
        result["minute_status"] = "分析失败待人工处理"
        output = latest_run.get("output_result")
        if isinstance(output, str):
            try:
                output = json.loads(output)
            except json.JSONDecodeError:
                output = {}
        if isinstance(output, dict):
            result["degraded_reason"] = _clean(output.get("reason"))
    elif latest_minute:
        result["minute_status"] = "已生成"
    return result


# ------------------------- 导出、对比与权限辅助 -------------------------

def require_minute_access(request: Request, minute_id: int) -> Dict[str, Any]:
    """读取纪要并校验可见性，供导出与对比接口共用。"""
    minute = db.get_minute(minute_id)
    if not minute:
        raise HTTPException(status_code=404, detail="纪要不存在")
    actor = get_actor(request)
    meeting = db.get_meeting(int(minute.get("meeting_id") or 0)) or {}
    if actor["role"] == "attendee" and not is_recorder(actor, meeting):
        log_denied(request, actor, "MINUTE_VIEW", "minute", minute_id, "非本人记录，仅记录人本人可查看")
        raise HTTPException(status_code=403, detail="无权查看该会议纪要")
    return restrict_review_view(decorate_minute(minute), actor)


def require_report_access(request: Request, report_id: int) -> Dict[str, Any]:
    """读取对照报告并校验对应纪要的可见性。"""
    report = db.get_kb_report(report_id)
    if not report:
        raise HTTPException(status_code=404, detail="对照报告不存在")
    require_minute_access(request, int(report.get("minute_id") or 0))
    return report


def _as_list(value: Any) -> List[Any]:
    """把字段统一转成列表。"""
    if isinstance(value, list):
        return value
    if value in (None, ""):
        return []
    return [value]


def _item_text(value: Any) -> str:
    """把字符串或字典条目转成可对比的文本。"""
    if isinstance(value, dict):
        parts = [
            value.get(key) for key in
            ("content", "task", "item", "result", "title", "status", "evidence", "suggestion")
            if value.get(key)
        ]
        return "｜".join(_clean(part) for part in parts) or json.dumps(value, ensure_ascii=False)
    return _clean(value)


def _diff_list(left: Any, right: Any) -> Dict[str, List[str]]:
    """对比字符串列表。"""
    left_values = [_item_text(item) for item in _as_list(left)]
    right_values = [_item_text(item) for item in _as_list(right)]
    return {
        "added": [item for item in right_values if item not in left_values],
        "removed": [item for item in left_values if item not in right_values],
        "unchanged": [item for item in right_values if item in left_values],
    }


def _diff_items(left: Any, right: Any, key_fields: tuple) -> Dict[str, List[Any]]:
    """按关键字段对比字典列表，识别新增、删除与修改。"""
    def to_map(value: Any) -> Dict[tuple, str]:
        result: Dict[tuple, str] = {}
        for row in _as_list(value):
            if isinstance(row, dict):
                key = tuple(_clean(row.get(field)) for field in key_fields)
                result[key] = _item_text(row)
        return result

    left_map = to_map(left)
    right_map = to_map(right)
    return {
        "added": [right_map[key] for key in right_map if key not in left_map],
        "removed": [left_map[key] for key in left_map if key not in right_map],
        "changed": [
            {"before": left_map[key], "after": right_map[key]}
            for key in right_map if key in left_map and left_map[key] != right_map[key]
        ],
    }


def _minute_markdown(minute: Dict[str, Any]) -> str:
    """生成纪要 Markdown 文本。"""
    lines = [f"# {minute.get('title', '会议纪要')}", "", f"> 生成时间：{minute.get('created_at', '')}", "",
             "## 摘要", _clean(minute.get("summary")), "", "## 议题"]
    lines += [f"- {_item_text(item)}" for item in _as_list(minute.get("topics"))] or ["- 无"]
    lines += ["", "## 决议", "| 决议内容 | 原文依据 |", "| --- | --- |"]
    lines += [f"| {_clean(item.get('content'))} | {_clean(item.get('evidence'))} |"
              for item in _as_list(minute.get("decisions")) if isinstance(item, dict)]
    lines += ["", "## 待办", "| 任务 | 负责人 | 截止时间 | 原文依据 |", "| --- | --- | --- | --- |"]
    lines += [f"| {_clean(item.get('task'))} | {_clean(item.get('owner'))} | {_clean(item.get('deadline'))} | {_clean(item.get('evidence'))} |"
              for item in _as_list(minute.get("action_items")) if isinstance(item, dict)]
    lines += ["", "## 风险与待确认事项"]
    lines += [f"- {_item_text(item)}" for item in _as_list(minute.get("risks"))] or ["- 无"]
    lines += ["", "## 逐项结论"]
    lines += [f"- {_item_text(item)}" for item in _as_list(minute.get("per_item_results"))] or ["- 无"]
    lines += ["", f"人工复核：{_clean(minute.get('review_action'), '未复核')}",
              f"复核意见：{_clean(minute.get('human_note'), '无')}", ""]
    return "\n".join(lines)


def _report_markdown(report: Dict[str, Any]) -> str:
    """生成对照报告 Markdown 文本。"""
    lines = [f"# 知识库对照报告 #{report.get('id', '')}", "",
             f"> 生成时间：{report.get('created_at', '')}", "", _clean(report.get("summary")), "",
             "| 知识库条目 | 状态 | 依据片段 | 复核建议 |", "| --- | --- | --- | --- |"]
    for item in _as_list(report.get("items")):
        if isinstance(item, dict):
            lines.append(
                f"| {_clean(item.get('title'))} | {_clean(item.get('status'))} | "
                f"{_clean(item.get('evidence'))} | {_clean(item.get('suggestion'))} |"
            )
    lines.append("")
    return "\n".join(lines)


def _csv_from_rows(rows: List[List[Any]]) -> str:
    """生成带 UTF-8 BOM 的 CSV，便于 Excel 直接打开中文。"""
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer)
    writer.writerows(rows)
    return "\ufeff" + buffer.getvalue()


def _minute_csv(minute: Dict[str, Any]) -> str:
    """生成纪要 CSV。"""
    rows: List[List[Any]] = [["类型", "内容", "负责人", "截止时间", "原文依据"]]
    rows.append(["摘要", _clean(minute.get("summary")), "", "", ""])
    for topic in _as_list(minute.get("topics")):
        rows.append(["议题", _item_text(topic), "", "", ""])
    for item in _as_list(minute.get("decisions")):
        if isinstance(item, dict):
            rows.append(["决议", _clean(item.get("content")), "", "", _clean(item.get("evidence"))])
    for item in _as_list(minute.get("action_items")):
        if isinstance(item, dict):
            rows.append(["待办", _clean(item.get("task")), _clean(item.get("owner")),
                         _clean(item.get("deadline")), _clean(item.get("evidence"))])
    for risk in _as_list(minute.get("risks")):
        rows.append(["风险", _item_text(risk), "", "", ""])
    return _csv_from_rows(rows)


def _report_csv(report: Dict[str, Any]) -> str:
    """生成对照报告 CSV。"""
    rows: List[List[Any]] = [["条目编号", "分类", "名称", "对照状态", "依据片段", "复核建议"]]
    for item in _as_list(report.get("items")):
        if isinstance(item, dict):
            rows.append([
                _clean(item.get("id")), _clean(item.get("category")), _clean(item.get("title")),
                _clean(item.get("status")), _clean(item.get("evidence")), _clean(item.get("suggestion")),
            ])
    return _csv_from_rows(rows)


def _export_response(content: str, export_format: str, filename: str) -> Response:
    """按格式返回 Markdown / CSV 可下载文件。"""
    is_csv = export_format.lower() == "csv"
    media_type = "text/csv; charset=utf-8" if is_csv else "text/markdown; charset=utf-8"
    extension = "csv" if is_csv else "md"
    return Response(
        content=content,
        media_type=media_type,
        headers={"Content-Disposition": f'attachment; filename="{filename}.{extension}"'},
    )


def _export_document(content: bytes, export_format: str, filename: str) -> Response:
    """返回 Word / PDF 二进制文件。"""
    is_docx = export_format.lower() == "docx"
    media_type = (
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        if is_docx else "application/pdf"
    )
    extension = "docx" if is_docx else "pdf"
    return Response(
        content=content,
        media_type=media_type,
        headers={"Content-Disposition": f'attachment; filename="{filename}.{extension}"'},
    )


@app.on_event("startup")
def startup() -> None:
    """服务启动时初始化数据库与快照。"""
    db.init_db()


@app.get("/api/health")
def health() -> Dict[str, Any]:
    """健康检查：服务与数据库状态。"""
    result = db.health_status()
    result["service"] = "ok" if result.get("status") == "ok" else "error"
    result["llm_mode"] = llm_service.llm_mode()
    return result


# ------------------------- 登录、账号与风险告警 -------------------------

def _public_user(row: Dict[str, Any]) -> Dict[str, Any]:
    """账号信息对外输出时移除密码摘要与盐值。"""
    return {key: value for key, value in row.items() if key not in ("password_hash", "password_salt")}


@app.post("/api/auth/login")
def login(payload: LoginPayload, request: Request) -> Dict[str, Any]:
    """账号密码登录；失败写入高风险告警。"""
    username = _clean(payload.username)
    user = db.get_user_by_username(username)
    valid = bool(
        user and user.get("is_active")
        and db.verify_password(payload.password, user.get("password_salt", ""), user.get("password_hash", ""))
    )
    if not valid:
        _record_login_risk("LOGIN_FAILED", request, username, "用户名或密码错误")
        raise HTTPException(status_code=401, detail="用户名或密码错误")
    token = db.create_session(user["id"])
    actor = {"id": user["id"], "name": user.get("name", ""), "role": user.get("role", "attendee")}
    log_op(request, actor, "LOGIN_SUCCESS", "auth", user["id"], {}, {"username": username}, "SUCCESS")
    return {"token": token, "user": _public_user(user)}


@app.post("/api/auth/logout")
def logout(request: Request) -> Dict[str, Any]:
    """注销当前会话。"""
    db.delete_session(bearer_token(request))
    return {"ok": True}


@app.get("/api/auth/me")
def auth_me(request: Request) -> Dict[str, Any]:
    """返回当前登录身份。"""
    return get_actor(request)


@app.get("/api/users")
def get_users(request: Request) -> List[Dict[str, Any]]:
    """查询账号列表，仅组织者可见。"""
    require_organizer(request, "USER_LIST", "user")
    return [_public_user(row) for row in db.list_users()]


@app.post("/api/users", status_code=201)
def create_user(payload: UserCreatePayload, request: Request) -> Dict[str, Any]:
    """新增账号，仅组织者可操作。"""
    actor = require_organizer(request, "USER_CREATE", "user")
    username = _clean(payload.username)
    if db.get_user_by_username(username):
        raise HTTPException(status_code=400, detail="用户名已存在")
    user_id = db.insert_user(payload.model_dump())
    log_op(request, actor, "USER_CREATE", "user", user_id, {}, {"username": username}, "SUCCESS")
    return _public_user(db.get_user(user_id))


@app.put("/api/users/{user_id}/active")
def update_user_active(user_id: str, active: bool, request: Request) -> Dict[str, Any]:
    """启用或停用账号；停用时立即注销其会话。"""
    actor = require_organizer(request, "USER_STATUS", "user", user_id)
    user = db.get_user(user_id)
    if not user:
        raise HTTPException(status_code=404, detail="账号不存在")
    if not active and user.get("role") == "organizer" and db.count_active_organizers() <= 1:
        raise HTTPException(status_code=400, detail="不能停用最后一个组织者账号")
    db.set_user_active(user_id, active)
    log_op(request, actor, "USER_STATUS", "user", user_id,
           {"is_active": user.get("is_active")}, {"is_active": active}, "SUCCESS")
    return _public_user(db.get_user(user_id))


@app.post("/api/users/{user_id}/reset-password")
def reset_user_password(user_id: str, payload: PasswordResetPayload, request: Request) -> Dict[str, Any]:
    """重置账号密码，并注销该账号已有会话。"""
    actor = require_organizer(request, "USER_PASSWORD_RESET", "user", user_id)
    if not db.get_user(user_id):
        raise HTTPException(status_code=404, detail="账号不存在")
    db.reset_user_password(user_id, payload.password)
    log_op(request, actor, "USER_PASSWORD_RESET", "user", user_id, {}, {"reset": True}, "SUCCESS")
    return {"ok": True, "id": user_id}


@app.delete("/api/users/{user_id}")
def remove_user(user_id: str, request: Request) -> Dict[str, Any]:
    """删除账号；禁止删除当前账号与最后一个组织者。"""
    actor = require_organizer(request, "USER_DELETE", "user", user_id)
    user = db.get_user(user_id)
    if not user:
        raise HTTPException(status_code=404, detail="账号不存在")
    if user_id == actor["id"]:
        raise HTTPException(status_code=400, detail="不能删除当前登录账号")
    if user.get("role") == "organizer" and db.count_active_organizers() <= 1:
        raise HTTPException(status_code=400, detail="不能删除最后一个组织者账号")
    db.delete_user(user_id)
    log_op(request, actor, "USER_DELETE", "user", user_id,
           {"username": user.get("username")}, {"deleted": True}, "SUCCESS")
    return {"deleted": True, "id": user_id}


@app.get("/api/risks")
def get_risks(request: Request, limit: int = 200) -> Dict[str, Any]:
    """查询风险告警，仅组织者可见。"""
    require_organizer(request, "RISK_VIEW", "risk")
    return {"items": db.list_risk_alerts(limit), "open_count": db.count_open_risk_alerts()}


@app.post("/api/risks/{alert_id}/resolve")
def resolve_risk(alert_id: int, request: Request) -> Dict[str, Any]:
    """标记风险告警为已处理。"""
    actor = require_organizer(request, "RISK_RESOLVE", "risk", alert_id)
    if not db.set_risk_status(alert_id, "resolved"):
        raise HTTPException(status_code=404, detail="风险记录不存在")
    log_op(request, actor, "RISK_RESOLVE", "risk", alert_id, {}, {"status": "resolved"}, "SUCCESS")
    return {"ok": True, "id": alert_id}


@app.delete("/api/risks/{alert_id}")
def remove_risk(alert_id: int, request: Request) -> Dict[str, Any]:
    """删除单条风险告警。"""
    actor = require_organizer(request, "RISK_DELETE", "risk", alert_id)
    if not db.delete_risk_alert(alert_id):
        raise HTTPException(status_code=404, detail="风险记录不存在")
    log_op(request, actor, "RISK_DELETE", "risk", alert_id, {}, {"deleted": True}, "SUCCESS")
    return {"deleted": True, "id": alert_id}


@app.delete("/api/risks")
def clear_risks(request: Request, resolved_only: bool = True) -> Dict[str, Any]:
    """批量清理风险告警，默认只清理已处理记录。"""
    actor = require_organizer(request, "RISK_CLEAR", "risk")
    count = db.clear_risk_alerts("resolved" if resolved_only else "")
    log_op(request, actor, "RISK_CLEAR", "risk", "all", {}, {"count": count}, "SUCCESS")
    return {"deleted": count}


# ------------------------- 会议记录管理 -------------------------

@app.get("/api/meetings")
def list_meetings(
    request: Request,
    keyword: str = "",
    meeting_type: str = "",
    meeting_date: str = "",
    minute_status: str = "",
    review_action: str = "",
) -> List[Dict[str, Any]]:
    """会议记录列表；支持关键词、类型、纪要状态与复核状态筛选。"""
    actor = get_actor(request)
    rows = [decorate_meeting(row) for row in db.list_meetings()]
    if actor["role"] == "attendee":
        rows = [row for row in rows if is_recorder(actor, row)]

    keyword_value = _clean(keyword).lower()
    type_value = _clean(meeting_type)
    date_value = _clean(meeting_date)
    status_value = _clean(minute_status)
    review_value = _clean(review_action)

    if keyword_value:
        rows = [
            row for row in rows
            if keyword_value in _clean(row.get("title")).lower()
            or keyword_value in _clean(row.get("raw_note")).lower()
            or keyword_value in _clean(row.get("recorder")).lower()
        ]
    if type_value:
        rows = [row for row in rows if _clean(row.get("meeting_type")) == type_value]
    if date_value:
        rows = [row for row in rows if _clean(row.get("meeting_date")).startswith(date_value)]
    if status_value:
        rows = [row for row in rows if _clean(row.get("minute_status")) == status_value]
    if review_value == "unreviewed":
        rows = [row for row in rows if not _clean(row.get("review_action"))]
    elif review_value:
        rows = [row for row in rows if _clean(row.get("review_action")) == review_value]
    return [restrict_review_view(row, actor) for row in rows]


@app.post("/api/meetings", status_code=201)
def create_meeting(payload: MeetingCreate, request: Request) -> Dict[str, Any]:
    """新建会议记录。"""
    actor = get_actor(request)
    data = payload.model_dump()
    # 记录人身份以登录账号为准；任何请求体都无法伪造他人记录
    data.pop("recorder_id", None)
    data["recorder_id"] = actor["id"]
    data["recorder"] = actor["name"]
    meeting_id = db.insert_meeting(data)
    meeting = db.get_meeting(meeting_id)
    log_op(
        request, actor, "MEETING_CREATE", "meeting", meeting_id,
        {}, {"title": meeting["title"], "raw_note": meeting["raw_note"]}, "SUCCESS",
    )
    return meeting


@app.get("/api/meetings/{meeting_id}")
def get_meeting(meeting_id: int, request: Request) -> Dict[str, Any]:
    """查询单条会议记录。"""
    return visible_meeting(request, meeting_id)


@app.put("/api/meetings/{meeting_id}")
def update_meeting(meeting_id: int, payload: MeetingCreate, request: Request) -> Dict[str, Any]:
    """更新会议记录。"""
    actor, before = require_meeting_owner(request, meeting_id, "MEETING_UPDATE")
    data = payload.model_dump()
    # 记录人身份不可通过修改接口转移
    data["recorder"] = actor["name"]
    db.update_meeting(meeting_id, data)
    after = db.get_meeting(meeting_id)
    log_op(
        request, actor, "MEETING_UPDATE", "meeting", meeting_id,
        {"title": before["title"], "raw_note": before["raw_note"]},
        {"title": after["title"], "raw_note": after["raw_note"]}, "SUCCESS",
    )
    return after


@app.delete("/api/meetings/{meeting_id}")
def delete_meeting(meeting_id: int, request: Request) -> Dict[str, Any]:
    """删除会议记录及其纪要。"""
    actor, before = require_meeting_owner(request, meeting_id, "MEETING_DELETE")
    db.delete_meeting(meeting_id)
    log_op(
        request, actor, "MEETING_DELETE", "meeting", meeting_id,
        {"title": before["title"]}, {"deleted": True}, "SUCCESS",
    )
    return {"deleted": True, "id": meeting_id}


# ------------------------- AI生成工作流 -------------------------

@app.post("/api/meetings/{meeting_id}/generate")
def generate_minutes(meeting_id: int, request: Request) -> Dict[str, Any]:
    """执行固定工作流并落库；失败时只写降级运行记录。"""
    actor, meeting = require_meeting_owner(request, meeting_id, "AI_GENERATE")

    log_op(
        request, actor, "AI_GENERATE_START", "meeting", meeting_id,
        {"title": meeting["title"]}, {"mode": llm_service.llm_mode()}, "SUCCESS",
    )
    run_id = str(uuid.uuid4())
    result = llm_service.generate_minutes(meeting)

    if result["degraded"]:
        db.insert_ai_run({
            "run_id": run_id,
            "target_id": meeting_id,
            "task_name": "会议纪要生成",
            "input_summary": result["input_summary"],
            "output_result": result["output_result"],
            "run_status": "degraded",
        })
        log_op(
            request, actor, "AI_GENERATE_DEGRADED", "meeting", meeting_id,
            {}, {"run_id": run_id, "reason": result["reason"]}, "FAILED",
        )
        return {
            "degraded": True,
            "run_id": run_id,
            "mode": result["mode"],
            "placeholder": "分析失败，待人工处理",
            "reason": result["reason"],
            "input_summary": result["input_summary"],
        }

    data = result["data"]
    minute_id = db.insert_minute({
        "meeting_id": meeting_id,
        "title": meeting["title"],
        "summary": data["summary"],
        "topics": data["topics"],
        "decisions": data["decisions"],
        "action_items": db.normalize_action_items(data["actionItems"], meeting_id),
        "risks": data["risks"],
        "per_item_results": data["perItemResults"],
        "knowledge_base_hits": data["knowledgeBaseHits"],
    })
    db.insert_ai_run({
        "run_id": run_id,
        "target_id": meeting_id,
        "minute_id": minute_id,
        "task_name": "会议纪要生成",
        "input_summary": result["input_summary"],
        "output_result": data,
        "run_status": "success",
    })
    log_op(
        request, actor, "AI_GENERATE_SUCCESS", "minute", minute_id,
        {}, {"run_id": run_id, "summary": data["summary"][:120]}, "SUCCESS",
    )
    return {
        "degraded": False,
        "run_id": run_id,
        "minute_id": minute_id,
        "mode": result["mode"],
        "minute": decorate_minute(db.get_minute(minute_id)),
        "knowledge_base_hits": result["knowledge_base_hits"],
    }


# ------------------------- 纪要报告与人工复核 -------------------------

@app.get("/api/meetings/{meeting_id}/minutes")
def get_latest_minute(meeting_id: int, request: Request) -> Optional[Dict[str, Any]]:
    """查询会议的最新纪要。"""
    visible_meeting(request, meeting_id)
    minute = db.get_latest_minute(meeting_id)
    return restrict_review_view(decorate_minute(minute), get_actor(request)) if minute else None


@app.get("/api/meetings/{meeting_id}/minute-versions")
def list_minute_versions(meeting_id: int, request: Request) -> List[Dict[str, Any]]:
    """查询某次会议的全部纪要版本，用于历史查看与对比。"""
    visible_meeting(request, meeting_id)
    actor = get_actor(request)
    return [restrict_review_view(decorate_minute(row), actor) for row in db.list_minutes_by_meeting(meeting_id)]


@app.get("/api/minutes/{minute_id}/export")
def export_minute(minute_id: int, request: Request, format: str = "md") -> Response:
    """导出纪要为 Markdown、CSV、Word 或 PDF。"""
    minute = require_minute_access(request, minute_id)
    export_format = _clean(format).lower()
    if export_format in ("docx", "pdf"):
        blocks = export_service.minute_blocks(minute)
        content = (
            export_service.render_docx(blocks) if export_format == "docx"
            else export_service.render_pdf(blocks)
        )
        return _export_document(content, export_format, f"minute_{minute_id}")
    content = _minute_csv(minute) if export_format == "csv" else _minute_markdown(minute)
    return _export_response(content, export_format, f"minute_{minute_id}")


@app.get("/api/minutes/{minute_id}/compare")
def compare_minutes(minute_id: int, request: Request, with_id: int = 0) -> Dict[str, Any]:
    """对比两份纪要的结构化差异。"""
    left = require_minute_access(request, minute_id)
    right = require_minute_access(request, with_id)
    return {
        "left": {"id": left["id"], "created_at": left.get("created_at", "")},
        "right": {"id": right["id"], "created_at": right.get("created_at", "")},
        "sections": {
            "summary": {
                "before": _clean(left.get("summary")),
                "after": _clean(right.get("summary")),
                "changed": _clean(left.get("summary")) != _clean(right.get("summary")),
            },
            "topics": _diff_list(left.get("topics"), right.get("topics")),
            "decisions": _diff_items(left.get("decisions"), right.get("decisions"), ("content",)),
            "action_items": _diff_items(left.get("action_items"), right.get("action_items"), ("task",)),
            "risks": _diff_list(left.get("risks"), right.get("risks")),
            "per_item_results": _diff_items(
                left.get("per_item_results"), right.get("per_item_results"), ("item",)
            ),
        },
    }


@app.get("/api/minutes/{minute_id}/kb-report-versions")
def list_kb_report_versions(minute_id: int, request: Request) -> List[Dict[str, Any]]:
    """查询某份纪要的全部对照报告版本。"""
    require_minute_access(request, minute_id)
    return db.list_kb_reports(minute_id)


@app.get("/api/kb-reports/{report_id}")
def get_kb_report_by_id(report_id: int, request: Request) -> Dict[str, Any]:
    """查询单份对照报告。"""
    return require_report_access(request, report_id)


@app.get("/api/kb-reports/{report_id}/export")
def export_kb_report(report_id: int, request: Request, format: str = "md") -> Response:
    """导出对照报告为 Markdown、CSV、Word 或 PDF。"""
    report = require_report_access(request, report_id)
    export_format = _clean(format).lower()
    if export_format in ("docx", "pdf"):
        blocks = export_service.report_blocks(report)
        content = (
            export_service.render_docx(blocks) if export_format == "docx"
            else export_service.render_pdf(blocks)
        )
        return _export_document(content, export_format, f"kb_report_{report_id}")
    content = _report_csv(report) if export_format == "csv" else _report_markdown(report)
    return _export_response(content, export_format, f"kb_report_{report_id}")


@app.get("/api/kb-reports/{report_id}/compare")
def compare_kb_reports(report_id: int, request: Request, with_id: int = 0) -> Dict[str, Any]:
    """对比两份知识库对照报告的结构化差异。"""
    left = require_report_access(request, report_id)
    right = require_report_access(request, with_id)
    return {
        "left": {"id": left["id"], "created_at": left.get("created_at", "")},
        "right": {"id": right["id"], "created_at": right.get("created_at", "")},
        "sections": {
            "summary": {
                "before": _clean(left.get("summary")),
                "after": _clean(right.get("summary")),
                "changed": _clean(left.get("summary")) != _clean(right.get("summary")),
            },
            "items": _diff_items(left.get("items"), right.get("items"), ("id",)),
        },
    }


@app.get("/api/minutes")
def list_minutes(request: Request) -> List[Dict[str, Any]]:
    """纪要列表；参会人只看到本人录入的纪要。"""
    actor = get_actor(request)
    rows = [decorate_minute(row) for row in db.list_minutes()]
    if actor["role"] == "attendee":
        rows = [row for row in rows if is_recorder(actor, row)]
    return [restrict_review_view(row, actor) for row in rows]


@app.get("/api/minutes/{minute_id}")
def get_minute(minute_id: int, request: Request) -> Dict[str, Any]:
    """查询单份纪要报告。"""
    minute = db.get_minute(minute_id)
    if not minute:
        raise HTTPException(status_code=404, detail="纪要不存在")
    actor = get_actor(request)
    meeting = db.get_meeting(int(minute.get("meeting_id") or 0)) or {}
    if actor["role"] == "attendee" and not is_recorder(actor, meeting):
        log_denied(request, actor, "MINUTE_VIEW", "minute", minute_id, "非本人记录，仅记录人本人可查看")
        raise HTTPException(status_code=403, detail="无权查看该会议纪要")
    return restrict_review_view(decorate_minute(minute), actor)


@app.post("/api/minutes/{minute_id}/review")
def review_minute(minute_id: int, payload: ReviewPayload, request: Request) -> Dict[str, Any]:
    """人工复核，仅记录人本人或组织者可操作。"""
    minute = db.get_minute(minute_id)
    if not minute:
        raise HTTPException(status_code=404, detail="纪要不存在")
    actor = get_actor(request)
    meeting = db.get_meeting(minute["meeting_id"]) or {}
    if not can_review(actor, meeting):
        reason = "仅记录人本人或组织者可复核"
        log_denied(request, actor, "HUMAN_REVIEW", "minute", minute_id, reason)
        raise HTTPException(status_code=403, detail=reason)

    current_status = _clean(minute.get("workflow_status"), "draft")
    if current_status != "submitted":
        reason = "请先由记录人提交复核，当前状态：" + workflow_label(current_status)
        log_denied(request, actor, "HUMAN_REVIEW", "minute", minute_id, reason)
        raise HTTPException(status_code=400, detail=reason)

    identity = reviewer_identity(actor, meeting)
    before = {"review_action": minute.get("review_action", ""), "human_note": minute.get("human_note", "")}
    db.update_minute_review(
        minute_id, payload.action, payload.comment, db.now(),
        actor["id"], identity["role"],
    )
    _, run_match = db.update_ai_run_human_by_minute(
        minute_id, payload.action, payload.comment, minute["meeting_id"]
    )
    after = {
        "review_action": payload.action,
        "human_note": payload.comment,
        "reviewer_id": actor["id"],
        "reviewer_role": identity["role"],
        "ai_run_match": run_match,
    }
    log_op(
        request, actor, "HUMAN_REVIEW", "minute", minute_id,
        before, after, "SUCCESS",
    )
    return decorate_minute(db.get_minute(minute_id))


@app.post("/api/minutes/{minute_id}/submit")
def submit_minute(minute_id: int, request: Request) -> Dict[str, Any]:
    """记录人本人把纪要提交给组织者复核。"""
    minute = db.get_minute(minute_id)
    if not minute:
        raise HTTPException(status_code=404, detail="纪要不存在")
    actor = get_actor(request)
    meeting = db.get_meeting(int(minute.get("meeting_id") or 0)) or {}
    if not is_recorder(actor, meeting):
        reason = "仅记录人本人可提交复核"
        log_denied(request, actor, "MINUTE_SUBMIT", "minute", minute_id, reason)
        raise HTTPException(status_code=403, detail=reason)
    current_status = _clean(minute.get("workflow_status"), "draft")
    if current_status not in ("draft", "revising", "feedback"):
        reason = "当前状态不可提交复核：" + workflow_label(current_status)
        log_denied(request, actor, "MINUTE_SUBMIT", "minute", minute_id, reason)
        raise HTTPException(status_code=400, detail=reason)

    db.update_minute_workflow(minute_id, "submitted")
    log_op(
        request, actor, "MINUTE_SUBMIT", "minute", minute_id,
        {"workflow_status": current_status},
        {"workflow_status": "submitted"}, "SUCCESS",
    )
    return decorate_minute(db.get_minute(minute_id))


@app.put("/api/minutes/{minute_id}/todos/{todo_id}")
def update_todo_status(
    minute_id: int, todo_id: str, payload: TodoStatusPayload, request: Request
) -> Dict[str, Any]:
    """更新单条待办状态；仅该会议记录人本人可操作。"""
    minute = db.get_minute(minute_id)
    if not minute:
        raise HTTPException(status_code=404, detail="纪要不存在")
    actor = get_actor(request)
    meeting = db.get_meeting(int(minute.get("meeting_id") or 0)) or {}
    if not is_recorder(actor, meeting):
        reason = "仅记录人本人可更新待办状态"
        log_denied(request, actor, "TODO_STATUS", "minute", minute_id, reason)
        raise HTTPException(status_code=403, detail=reason)

    items = minute.get("action_items") if isinstance(minute.get("action_items"), list) else []
    before_item = next(
        (item for item in items if isinstance(item, dict) and _clean(item.get("id")) == todo_id),
        {},
    )
    if not before_item:
        raise HTTPException(status_code=404, detail="待办不存在")
    if not db.update_action_item_status(minute_id, todo_id, payload.status):
        raise HTTPException(status_code=400, detail="待办状态更新失败")

    log_op(
        request, actor, "TODO_STATUS", "minute", minute_id,
        {"todo_id": todo_id, "status": before_item.get("status", "pending")},
        {"todo_id": todo_id, "status": payload.status}, "SUCCESS",
    )
    return decorate_minute(db.get_minute(minute_id))


# ------------------------- 操作审计日志 -------------------------

@app.get("/api/op-logs")
def list_op_logs(
    request: Request,
    actor_id: str = "",
    action: str = "",
    result: str = "",
    limit: int = 200,
) -> List[Dict[str, Any]]:
    """查询操作审计日志，仅组织者可见。"""
    require_organizer(request, "OP_LOG_VIEW", "op_log")
    rows = db.list_op_logs()
    actor_value = _clean(actor_id)
    action_value = _clean(action)
    result_value = _clean(result)
    if actor_value:
        rows = [row for row in rows if actor_value in _clean(row.get("operator_id"))]
    if action_value:
        rows = [row for row in rows if action_value in _clean(row.get("action"))]
    if result_value:
        rows = [row for row in rows if _clean(row.get("result")) == result_value]
    return rows[:max(1, min(limit, 500))]


# ------------------------- 知识库管理 -------------------------

@app.get("/api/knowledge")
def get_knowledge(request: Request) -> Dict[str, Any]:
    """查询知识库全部条目，参会人只读。"""
    get_actor(request)
    return llm_service._load_knowledge_document()


@app.post("/api/knowledge", status_code=201)
def create_knowledge(payload: KnowledgeItemPayload, request: Request) -> Dict[str, Any]:
    """新增知识库条目，仅组织者可操作。"""
    actor = require_organizer(request, "KB_CREATE", "knowledge")
    data, item = llm_service.add_knowledge_item(payload.model_dump())
    log_op(
        request, actor, "KB_CREATE", "knowledge", item["id"],
        {}, {"title": item["title"], "category": item["category"]}, "SUCCESS",
    )
    return item


@app.put("/api/knowledge/{item_id}")
def update_knowledge(item_id: str, payload: KnowledgeItemPayload, request: Request) -> Dict[str, Any]:
    """修改知识库条目，仅组织者可操作。"""
    actor = require_organizer(request, "KB_UPDATE", "knowledge", item_id)
    before = next(
        (item for item in llm_service.load_knowledge() if item.get("id") == item_id),
        None,
    )
    if not before:
        raise HTTPException(status_code=404, detail="知识库条目不存在")
    updated = llm_service.update_knowledge_item(item_id, payload.model_dump())
    log_op(
        request, actor, "KB_UPDATE", "knowledge", item_id,
        {"title": before.get("title")}, {"title": updated.get("title")}, "SUCCESS",
    )
    return updated


@app.delete("/api/knowledge/{item_id}")
def delete_knowledge(item_id: str, request: Request) -> Dict[str, Any]:
    """删除知识库条目；强制引用的通用判定口径条目不可删除。"""
    actor = require_organizer(request, "KB_DELETE", "knowledge", item_id)
    before = next(
        (item for item in llm_service.load_knowledge() if item.get("id") == item_id),
        None,
    )
    if not before:
        raise HTTPException(status_code=404, detail="知识库条目不存在")
    deleted, reason = llm_service.delete_knowledge_item(item_id)
    if not deleted:
        log_op(
            request, actor, "KB_DELETE", "knowledge", item_id,
            {"title": before.get("title")}, {"reason": reason}, "FAILED",
        )
        raise HTTPException(status_code=400, detail=reason)
    log_op(
        request, actor, "KB_DELETE", "knowledge", item_id,
        {"title": before.get("title")}, {"deleted": True}, "SUCCESS",
    )
    return {"deleted": True, "id": item_id}


# ------------------------- 知识库对照报告 -------------------------

@app.post("/api/minutes/{minute_id}/kb-report")
def generate_kb_report(minute_id: int, request: Request) -> Dict[str, Any]:
    """按知识库逐条对照纪要并落库；失败时只写 degraded 运行记录。"""
    minute = db.get_minute(minute_id)
    if not minute:
        raise HTTPException(status_code=404, detail="纪要不存在")
    actor, meeting = require_meeting_owner(request, int(minute["meeting_id"]), "KB_REPORT_GENERATE")

    log_op(
        request, actor, "KB_REPORT_START", "minute", minute_id,
        {"title": meeting["title"]}, {"mode": llm_service.llm_mode()}, "SUCCESS",
    )
    run_id = str(uuid.uuid4())
    result = llm_service.generate_kb_report(meeting, minute)

    if result["degraded"]:
        db.insert_ai_run({
            "run_id": run_id,
            "target_id": meeting["id"],
            "task_name": "知识库对照报告",
            "input_summary": result["input_summary"],
            "output_result": result["output_result"],
            "run_status": "degraded",
        })
        log_op(
            request, actor, "KB_REPORT_DEGRADED", "minute", minute_id,
            {}, {"run_id": run_id, "reason": result["reason"]}, "FAILED",
        )
        return {
            "degraded": True,
            "run_id": run_id,
            "mode": result["mode"],
            "placeholder": "分析失败，待人工处理",
            "reason": result["reason"],
        }

    data = result["data"]
    report_id = db.insert_kb_report({
        "meeting_id": meeting["id"],
        "minute_id": minute_id,
        "summary": data["summary"],
        "items": data["items"],
    })
    db.insert_ai_run({
        "run_id": run_id,
        "target_id": meeting["id"],
        "task_name": "知识库对照报告",
        "input_summary": result["input_summary"],
        "output_result": data,
        "run_status": "success",
    })
    log_op(
        request, actor, "KB_REPORT_SUCCESS", "minute", minute_id,
        {}, {"report_id": report_id, "items": len(data["items"])}, "SUCCESS",
    )
    report = db.get_latest_kb_report(minute_id)
    report["mode"] = result["mode"]
    return report


@app.get("/api/minutes/{minute_id}/kb-report")
def get_kb_report(minute_id: int, request: Request) -> Optional[Dict[str, Any]]:
    """查询纪要最近一次知识库对照报告。"""
    minute = db.get_minute(minute_id)
    if not minute:
        raise HTTPException(status_code=404, detail="纪要不存在")
    actor = get_actor(request)
    meeting = db.get_meeting(int(minute.get("meeting_id") or 0)) or {}
    if actor["role"] == "attendee" and not is_recorder(actor, meeting):
        log_denied(request, actor, "KB_REPORT_VIEW", "minute", minute_id, "非本人记录，仅记录人本人可查看")
        raise HTTPException(status_code=403, detail="无权查看该会议纪要")
    return db.get_latest_kb_report(minute_id)


# ------------------------- 统计看板 -------------------------

@app.get("/api/stats")
def get_stats(request: Request) -> Dict[str, Any]:
    """汇总会议、生成、复核与知识库对照数据，仅组织者可见。"""
    require_organizer(request, "STATS_VIEW", "stats")
    meetings = [decorate_meeting(row) for row in db.list_meetings()]
    minutes = db.list_minutes()
    reports = db.list_all_kb_reports()
    runs = [row for row in db.list_ai_runs() if _clean(row.get("task_name")) == "会议纪要生成"]

    status_counts = Counter(_clean(row.get("minute_status"), "未生成") for row in meetings)
    review_counts = Counter(_clean(row.get("review_action"), "未复核") or "未复核" for row in minutes)
    workflow_counts = Counter(
        _clean(row.get("workflow_status"), "draft") for row in minutes
    )
    # 待办按会议只统计最新一版，避免同一任务跨版本重复计数
    latest_minute_by_meeting: Dict[int, Dict[str, Any]] = {}
    for minute in minutes:  # db.list_minutes() 按 id 倒序，首次出现即最新版
        key = int(minute.get("meeting_id") or 0) or -int(minute.get("id") or 0)
        latest_minute_by_meeting.setdefault(key, minute)
    todo_counts: Counter = Counter()
    for minute in latest_minute_by_meeting.values():
        for item in _as_list(minute.get("action_items")):
            if isinstance(item, dict):
                todo_counts[_clean(item.get("status"), "pending")] += 1
    run_counts = Counter(_clean(row.get("run_status")) for row in runs)
    kb_counts: Counter = Counter()
    for report in reports:
        for item in _as_list(report.get("items")):
            if isinstance(item, dict):
                kb_counts[_clean(item.get("status"), "需人工复核")] += 1

    reviewed = sum(count for key, count in review_counts.items() if key in ("adopted", "rejected", "pending"))
    kb_total = sum(kb_counts.values())
    run_total = len(runs)
    todo_total = sum(todo_counts.values())

    return {
        "totals": {
            "meetings": len(meetings),
            "minutes": len(minutes),
            "reports": len(reports),
            "op_logs": len(db.list_op_logs()),
        },
        "rates": {
            "generation_success": round(run_counts["success"] / run_total * 100) if run_total else 0,
            "generation_degraded": round(run_counts["degraded"] / run_total * 100) if run_total else 0,
            "review_adoption": round(review_counts["adopted"] / reviewed * 100) if reviewed else 0,
            "kb_compliance": round(kb_counts["符合"] / kb_total * 100) if kb_total else 0,
            "todo_completion": round(todo_counts["done"] / todo_total * 100) if todo_total else 0,
            "todo_overdue": round(todo_counts["overdue"] / todo_total * 100) if todo_total else 0,
        },
        "counts": {
            "minute_status": dict(status_counts),
            "workflow_status": dict(workflow_counts),
            "review_action": dict(review_counts),
            "ai_run": dict(run_counts),
            "kb_status": dict(kb_counts),
            "todo_status": dict(todo_counts),
        },
        "recent_meetings": [
            {
                "id": row["id"],
                "title": row.get("title", ""),
                "minute_status": row.get("minute_status", ""),
                "review_action": row.get("review_action", ""),
            }
            for row in meetings[:5]
        ],
    }


# 静态页面放在最后注册，确保 /api 路由优先匹配
if FRONTEND_DIR.exists():
    app.mount("/", StaticFiles(directory=str(FRONTEND_DIR), html=True), name="frontend")
