"""接口与AI输出的数据模型定义。"""
from typing import Any, Dict, List, Literal
import re

from pydantic import BaseModel, ConfigDict, Field, field_validator


def _to_text(value: Any, default: str = "") -> str:
    """把任意值安全地转成文本。"""
    if value is None:
        return default
    if isinstance(value, str):
        return value.strip() or default
    return str(value)


def _to_string_list(value: Any) -> List[str]:
    """把列表字段统一转成字符串列表。"""
    if value is None:
        return []
    if isinstance(value, str):
        return [value.strip()] if value.strip() else []
    if isinstance(value, dict):
        return [str(item) for item in value.values() if item not in (None, "")]
    if isinstance(value, (list, tuple, set)):
        result: List[str] = []
        for item in value:
            if isinstance(item, str) and item.strip():
                result.append(item.strip())
            elif item is not None and not isinstance(item, (dict, list)):
                result.append(str(item))
            elif isinstance(item, dict):
                text = item.get("content") or item.get("task") or item.get("item") or item.get("result")
                if text:
                    result.append(str(text))
        return result
    return [str(value)]


class MeetingCreate(BaseModel):
    """新建或更新会议记录的请求体。"""
    title: str = Field(..., max_length=200)
    meeting_type: str = Field(default="", max_length=50)
    raw_note: str
    recorder: str = Field(default="", max_length=50)
    meeting_date: str = Field(default="", max_length=30)
    location: str = Field(default="", max_length=100)
    attendees: str = Field(default="", max_length=500)

    @field_validator(
        "title", "raw_note", "meeting_type", "recorder",
        "meeting_date", "location", "attendees", mode="before",
    )
    def normalize_text(cls, value: Any) -> str:
        return _to_text(value)

    @field_validator("title", "raw_note")
    def reject_blank(cls, value: str) -> str:
        if not value:
            raise ValueError("该字段不能为空")
        return value


class LoginPayload(BaseModel):
    """登录请求体。"""
    username: str = Field(..., max_length=80)
    password: str = Field(..., max_length=200)

    @field_validator("username", "password", mode="before")
    def normalize_credentials(cls, value: Any) -> str:
        return _to_text(value)


class UserCreatePayload(BaseModel):
    """组织者新增账号的请求体。"""
    username: str = Field(..., max_length=80)
    password: str = Field(..., min_length=6, max_length=200)
    name: str = Field(default="", max_length=50)
    role: Literal["organizer", "attendee"] = "attendee"

    @field_validator("username", "password", "name", mode="before")
    def normalize_text(cls, value: Any) -> str:
        return _to_text(value)

    @field_validator("username", "password")
    def reject_blank(cls, value: str) -> str:
        if not value:
            raise ValueError("该字段不能为空")
        return value


class PasswordResetPayload(BaseModel):
    """重置账号密码的请求体。"""
    password: str = Field(..., min_length=6, max_length=200)

    @field_validator("password", mode="before")
    def normalize_password(cls, value: Any) -> str:
        return _to_text(value)


class ReviewPayload(BaseModel):
    """人工复核请求体。"""
    action: Literal["adopted", "rejected", "pending"]
    comment: str = Field(default="", max_length=2000)

    @field_validator("comment", mode="before")
    def normalize_comment(cls, value: Any) -> str:
        return _to_text(value)


class TodoStatusPayload(BaseModel):
    """更新单条待办状态的请求体。"""
    status: Literal["pending", "in_progress", "done", "overdue"]


class DecisionItem(BaseModel):
    """决议条目及原文依据。"""
    content: str = ""
    evidence: str = "原文未明确，需人工复核"

    @field_validator("content", "evidence", mode="before")
    def normalize(cls, value: Any) -> str:
        return _to_text(value, "原文未明确，需人工复核")


class ActionItem(BaseModel):
    """待办条目及责任信息。"""
    task: str = ""
    owner: str = "待人工确认"
    deadline: str = "原文未明确，需人工复核"
    evidence: str = "原文未明确，需人工复核"

    @field_validator("task", "owner", "deadline", "evidence", mode="before")
    def normalize(cls, value: Any) -> str:
        return _to_text(value, "原文未明确，需人工复核")


class PerItemResult(BaseModel):
    """逐项提取结论。"""
    item: str = ""
    result: str = "需人工复核"

    @field_validator("item", "result", mode="before")
    def normalize(cls, value: Any) -> str:
        return _to_text(value, "需人工复核")


class KnowledgeItemPayload(BaseModel):
    """新增或修改知识库条目的请求体。"""
    category: str = Field(..., max_length=50)
    title: str = Field(..., max_length=200)
    keywords: List[str] = Field(default_factory=list)
    content: str = Field(..., max_length=2000)

    @field_validator("category", "title", "content", mode="before")
    def normalize_text(cls, value: Any) -> str:
        return _to_text(value)

    @field_validator("keywords", mode="before")
    def normalize_keywords(cls, value: Any) -> List[str]:
        if isinstance(value, str):
            parts = re.split(r"[,，、\s]+", value)
        else:
            parts = _to_string_list(value)
        result: List[str] = []
        for part in parts:
            text = _to_text(part)
            if text and text not in result:
                result.append(text)
        return result[:20]

    @field_validator("category", "title", "content")
    def reject_blank(cls, value: str) -> str:
        if not value:
            raise ValueError("该字段不能为空")
        return value


class KBReportItem(BaseModel):
    """知识库逐条对照结论。"""
    model_config = ConfigDict(populate_by_name=True)

    item_id: str = Field(default="", alias="id")
    title: str = ""
    category: str = ""
    status: Literal["符合", "需人工复核", "不符合"] = "需人工复核"
    evidence: str = ""
    suggestion: str = ""

    @field_validator("item_id", "title", "category", "evidence", "suggestion", mode="before")
    def normalize_text(cls, value: Any) -> str:
        return _to_text(value)


class KBReport(BaseModel):
    """知识库对照报告的结构化约束。"""
    model_config = ConfigDict(populate_by_name=True)

    summary: str = "已完成知识库对照，结论需人工复核"
    items: List[KBReportItem] = Field(default_factory=list)
    need_human_review: bool = Field(default=True, alias="needHumanReview")

    @field_validator("summary", mode="before")
    def normalize_summary(cls, value: Any) -> str:
        return _to_text(value, "已完成知识库对照，结论需人工复核")

    @field_validator("need_human_review", mode="before")
    def force_review(cls, value: Any) -> bool:
        return True


class AIResult(BaseModel):
    """大模型结构化输出的统一约束。"""
    model_config = ConfigDict(populate_by_name=True)

    summary: str = "原文信息不足，需人工复核"
    topics: List[str] = Field(default_factory=list)
    decisions: List[DecisionItem] = Field(default_factory=list)
    action_items: List[ActionItem] = Field(default_factory=list, alias="actionItems")
    risks: List[str] = Field(default_factory=list)
    per_item_results: List[PerItemResult] = Field(default_factory=list, alias="perItemResults")
    need_human_review: bool = Field(default=True, alias="needHumanReview")
    knowledge_base_hits: List[Dict[str, Any]] = Field(default_factory=list, alias="knowledgeBaseHits")

    @field_validator("summary", mode="before")
    def normalize_summary(cls, value: Any) -> str:
        return _to_text(value, "原文信息不足，需人工复核")

    @field_validator("topics", "risks", mode="before")
    def normalize_string_list(cls, value: Any) -> List[str]:
        return _to_string_list(value)

    @field_validator("need_human_review", mode="before")
    def force_review(cls, value: Any) -> bool:
        return True
