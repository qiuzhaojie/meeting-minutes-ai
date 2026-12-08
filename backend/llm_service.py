"""AI工作流：脱敏、知识检索、Prompt组装、模型调用、结构化解析与降级。"""
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
import json
import os
import re

from dotenv import load_dotenv
from json_repair import loads as repair_json_loads

try:
    from .models import AIResult, KBReport
except ImportError:
    from models import AIResult, KBReport

BASE_DIR = Path(__file__).resolve().parent
KNOWLEDGE_PATH = BASE_DIR / "data" / "meeting_standards.json"
BASE_URL = "https://open.bigmodel.cn/api/paas/v4"

load_dotenv(BASE_DIR / ".env")

SYSTEM_PROMPT = """你是会议纪要整理助手。你的任务是把非结构化会议原始记录整理为结构化建议，所有结论仅供人工复核，不得替代人工确认。
判定规则：
1. 不得编造原文没有的人名、日期、数字、承诺或决定。
2. 决议来自“同意、通过、确定、决定”等表述；待办来自“需要某人完成某事、跟进、提交、截止”等表述；一句话同时包含两者时分别提取。
3. 每条决议和待办必须填写 evidence，内容只能是原始记录中的片段；原文未明确时写“原文未明确，需人工复核”。
4. 责任人未明确写“待人工确认”；截止时间保留原文表达，模糊时间不得改写为具体日期。
5. 风险项记录待确认、阻塞、口径不一致或证据不足的事项。
6. needHumanReview 必须为 true。knowledgeBaseHits 由系统注入，输出时保留空数组即可。
输出要求：只输出一个合法 JSON 对象，不要输出解释文字、Markdown 标记或代码块。
JSON 字段（camelCase）：
{
  "summary": "会议摘要",
  "topics": ["议题数组"],
  "decisions": [{"content": "决议内容", "evidence": "原文依据"}],
  "actionItems": [{"task": "待办任务", "owner": "负责人", "deadline": "截止时间", "evidence": "原文依据"}],
  "risks": ["待确认事项"],
  "perItemResults": [{"item": "逐项结论对应的原文条目", "result": "提取结论"}],
  "needHumanReview": true,
  "knowledgeBaseHits": []
}"""

REPORT_SYSTEM_PROMPT = """你是会议纪要合规检查助手。任务是把一份会议纪要与知识库条目逐条对照，给出人工复核建议，不得替代人工确认。
判定规则：
1. 只依据提供的纪要与原文摘录判断；证据不足时状态写“需人工复核”，不得推断不存在的事实。
2. 状态只能取“符合”“需人工复核”“不符合”三者之一；“不符合”仅用于纪要内容与知识库要求明显冲突的情况。
3. 每条结论的 evidence 必须是纪要字段或原文摘录中的片段；无法定位时写“原文未提供明确依据”。
4. suggestion 要具体可执行，例如“补齐待办负责人”“保留原文中的模糊时间表述”。
5. needHumanReview 必须为 true。id、title、category 必须原样保留知识库条目中的值，不得遗漏条目。
输出要求：只输出一个合法 JSON 对象，不要输出解释文字、Markdown 标记或代码块。
JSON 结构：
{
  "summary": "总体对照结论",
  "items": [
    {"id": "KB-XXX-001", "title": "条目名称", "category": "条目分类", "status": "符合|需人工复核|不符合", "evidence": "依据片段", "suggestion": "复核建议"}
  ],
  "needHumanReview": true
}"""

PHONE_RE = re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")
EMAIL_RE = re.compile(r"([A-Za-z0-9._%+-]+)@([A-Za-z0-9.-]+\.[A-Za-z]{2,})")
ID_RE = re.compile(r"(?<!\d)(\d{17}[\dXx]|\d{15})(?!\d)")

RECORD_WORDS = [
    "会议", "记录", "议题", "讨论", "决议", "决定", "待办", "负责人",
    "责任人", "截止", "风险", "确认", "跟进", "原文", "完成",
]


def _clean_text(value: Any, default: str = "") -> str:
    """把任意值转成去空白的文本。"""
    if value is None:
        return default
    if isinstance(value, str):
        return value.strip() or default
    return str(value)


def _read_api_key() -> str:
    """读取密钥；占位值视为未配置。"""
    key = _clean_text(os.getenv("OPENAI_API_KEY"))
    placeholders = ("your", "replace", "sk-xxx", "请填写", "填这里")
    if not key or key.lower().startswith(placeholders):
        return ""
    return key


def llm_mode() -> str:
    """返回当前运行模式。"""
    return "api" if _read_api_key() else "test"


def mask_text(text: Any) -> str:
    """对手机号、邮箱、证件号打码，用于发模型和写日志。"""
    value = _clean_text(text)
    value = EMAIL_RE.sub(
        lambda m: (m.group(1)[:2] if len(m.group(1)) > 2 else m.group(1)[0]) + "***@" + m.group(2),
        value,
    )
    value = PHONE_RE.sub(lambda m: m.group(0)[:3] + "****" + m.group(0)[-4:], value)
    value = ID_RE.sub(lambda m: m.group(0)[:6] + "********" + m.group(0)[-4:], value)
    return value


def _load_knowledge_document() -> Dict[str, Any]:
    """读取完整知识库文档。"""
    with KNOWLEDGE_PATH.open("r", encoding="utf-8") as file:
        data = json.load(file)
    if not isinstance(data, dict):
        data = {}
    data.setdefault("name", "会议纪要判定知识库")
    data.setdefault("version", "1.0.0")
    if not isinstance(data.get("items"), list):
        data["items"] = []
    return data


def load_knowledge() -> List[Dict[str, Any]]:
    """读取知识库条目。"""
    return [item for item in _load_knowledge_document()["items"] if isinstance(item, dict)]


def _write_knowledge_document(data: Dict[str, Any]) -> None:
    """原子写入知识库文件，避免中途失败损坏文档。"""
    KNOWLEDGE_PATH.parent.mkdir(parents=True, exist_ok=True)
    temp_path = KNOWLEDGE_PATH.with_name(KNOWLEDGE_PATH.name + ".tmp")
    temp_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    temp_path.replace(KNOWLEDGE_PATH)


def is_general_item(item: Dict[str, Any]) -> bool:
    """判断是否为每次必须强制引用的通用判定口径条目。"""
    return (
        _clean_text(item.get("category")) == "通用判定口径"
        or _clean_text(item.get("title")).startswith("通用")
    )


def add_knowledge_item(payload: Dict[str, Any]) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """新增知识库条目，自动生成 KB-US-xxx 编号。"""
    data = _load_knowledge_document()
    items = data["items"]
    numbers = []
    for item in items:
        match = re.search(r"KB-US-(\d+)", _clean_text(item.get("id") if isinstance(item, dict) else ""))
        if match:
            numbers.append(int(match.group(1)))
    new_id = f"KB-US-{max(numbers) + 1 if numbers else 1:03d}"
    item = {
        "id": new_id,
        "category": _clean_text(payload.get("category")),
        "title": _clean_text(payload.get("title")),
        "keywords": [str(key) for key in _as_list(payload.get("keywords"))],
        "content": _clean_text(payload.get("content")),
    }
    items.append(item)
    _write_knowledge_document(data)
    return data, item


def update_knowledge_item(item_id: str, payload: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """修改知识库条目；编号保持不变。"""
    data = _load_knowledge_document()
    for index, item in enumerate(data["items"]):
        if isinstance(item, dict) and _clean_text(item.get("id")) == item_id:
            updated = dict(item)
            updated.update({
                "category": _clean_text(payload.get("category")),
                "title": _clean_text(payload.get("title")),
                "keywords": [str(key) for key in _as_list(payload.get("keywords"))],
                "content": _clean_text(payload.get("content")),
            })
            data["items"][index] = updated
            _write_knowledge_document(data)
            return updated
    return None


def delete_knowledge_item(item_id: str) -> Tuple[bool, str]:
    """删除知识库条目；通用判定口径条目不允许删除。"""
    data = _load_knowledge_document()
    target = None
    for item in data["items"]:
        if isinstance(item, dict) and _clean_text(item.get("id")) == item_id:
            target = item
            break
    if target is None:
        return False, "知识库条目不存在"
    if is_general_item(target):
        return False, "通用判定口径条目为强制引用项，不可删除"
    data["items"] = [
        item for item in data["items"]
        if not (isinstance(item, dict) and _clean_text(item.get("id")) == item_id)
    ]
    _write_knowledge_document(data)
    return True, ""


def _hit(item: Dict[str, Any], score: int, forced: bool, matched: List[str]) -> Dict[str, Any]:
    """组装知识库命中结果。"""
    return {
        "id": item.get("id", ""),
        "category": item.get("category", ""),
        "title": item.get("title", ""),
        "content": item.get("content", ""),
        "score": score,
        "forced": forced,
        "matched": matched,
    }


def search_knowledge(masked_note: str, meeting_type: str) -> List[Dict[str, Any]]:
    """关键词加权检索：会议类型3、术语2、记录词1；top3 + 强制通用口径。"""
    items = load_knowledge()
    text = masked_note.lower()

    type_tokens = [
        token.lower() for token in re.split(r"[\s/、,，（）()]+", _clean_text(meeting_type))
        if len(token.strip()) >= 2
    ]
    if _clean_text(meeting_type):
        type_tokens.append(_clean_text(meeting_type).lower())

    glossary_keywords = {
        keyword.lower()
        for item in items if item.get("category") == "公司术语表"
        for keyword in item.get("keywords", [])
    }

    def score_item(item: Dict[str, Any]) -> Tuple[int, List[str]]:
        score = 0
        matched: List[str] = []
        for keyword in item.get("keywords", []):
            key = str(keyword).lower()
            if not key:
                continue
            if key in type_tokens or any(token in key for token in type_tokens):
                weight = 3
            elif key in glossary_keywords:
                weight = 2
            else:
                weight = 1
            if key in text:
                score += weight
                matched.append(str(keyword))
        return score, matched

    general_items = [
        item for item in items
        if str(item.get("title", "")).startswith("通用")
        or item.get("category") == "通用判定口径"
    ]
    normal_items = [item for item in items if item not in general_items]

    ranked = []
    for item in normal_items:
        score, matched = score_item(item)
        ranked.append((score, str(item.get("id", "")), item, matched))
    ranked.sort(key=lambda row: (-row[0], row[1]))

    hits: List[Dict[str, Any]] = []
    for score, _, item, matched in ranked[:3]:
        hits.append(_hit(item, score, False, matched))

    for item in general_items:
        score, matched = score_item(item)
        hits.append(_hit(item, score, True, matched))
    return hits


def build_input_summary(meeting: Dict[str, Any]) -> str:
    """生成脱敏后的运行摘要。"""
    title = _clean_text(meeting.get("title"), "未命名会议")
    meeting_type = _clean_text(meeting.get("meeting_type"), "未分类")
    excerpt = mask_text(meeting.get("raw_note"))[:180]
    return f"主题：{title}；会议类型：{meeting_type}；原文摘录：{excerpt}"


def parse_model_json(content: str) -> Dict[str, Any]:
    """解析模型返回：先标准JSON，失败后用 json-repair 修复。"""
    text = _clean_text(content)
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    try:
        parsed = json.loads(text)
    except Exception:
        try:
            parsed = repair_json_loads(text)
            if isinstance(parsed, str):
                parsed = json.loads(parsed)
        except Exception as exc:
            raise ValueError(f"模型返回内容无法解析为JSON：{str(exc)[:160]}") from exc
    if not isinstance(parsed, dict):
        raise ValueError("模型返回内容不是JSON对象")
    return parsed


def _as_list(value: Any) -> List[Any]:
    """统一转成列表。"""
    if isinstance(value, list):
        return value
    if isinstance(value, tuple):
        return list(value)
    if value in (None, ""):
        return []
    return [value]


def _as_string_list(value: Any) -> List[str]:
    """统一转成字符串数组。"""
    result: List[str] = []
    for item in _as_list(value):
        if isinstance(item, str) and item.strip():
            result.append(item.strip())
        elif isinstance(item, dict):
            text = (
                item.get("content") or item.get("task") or item.get("item")
                or item.get("result") or item.get("risk")
            )
            if text:
                result.append(_clean_text(text))
        elif item is not None:
            result.append(_clean_text(item))
    return result


def normalize_result(
    raw: Dict[str, Any],
    hits: List[Dict[str, Any]],
    meeting: Dict[str, Any],
) -> Dict[str, Any]:
    """校验字段、补齐缺失值，并强制人工复核标记。"""
    unknown = "原文未明确，需人工复核"

    decisions: List[Dict[str, str]] = []
    for item in _as_list(raw.get("decisions")):
        if isinstance(item, dict):
            content = _clean_text(item.get("content") or item.get("decision"), unknown)
            evidence = _clean_text(item.get("evidence") or item.get("原文依据"), unknown)
        else:
            content = _clean_text(item, unknown)
            evidence = unknown
        decisions.append({"content": content, "evidence": evidence})

    actions: List[Dict[str, str]] = []
    for item in _as_list(raw.get("actionItems", raw.get("action_items"))):
        if isinstance(item, dict):
            actions.append({
                "task": _clean_text(item.get("task") or item.get("action"), unknown),
                "owner": _clean_text(item.get("owner") or item.get("负责人"), "待人工确认"),
                "deadline": _clean_text(item.get("deadline") or item.get("截止时间"), unknown),
                "evidence": _clean_text(item.get("evidence") or item.get("原文依据"), unknown),
            })
        else:
            actions.append({
                "task": _clean_text(item, unknown),
                "owner": "待人工确认",
                "deadline": unknown,
                "evidence": unknown,
            })

    per_items: List[Dict[str, str]] = []
    for item in _as_list(raw.get("perItemResults", raw.get("per_item_results"))):
        if isinstance(item, dict):
            per_items.append({
                "item": _clean_text(item.get("item") or item.get("原文条目"), unknown),
                "result": _clean_text(item.get("result") or item.get("结论"), "需人工复核"),
            })
        else:
            per_items.append({"item": _clean_text(item, unknown), "result": "需人工复核"})

    normalized: Dict[str, Any] = {
        "summary": _clean_text(raw.get("summary"), unknown),
        "topics": _as_string_list(raw.get("topics")),
        "decisions": decisions,
        "actionItems": actions,
        "risks": _as_string_list(raw.get("risks")),
        "perItemResults": per_items,
        "needHumanReview": True,
        "knowledgeBaseHits": hits,
    }

    if not normalized["topics"]:
        normalized["topics"] = ["原文未明确具体议题，需人工复核"]
    if not normalized["decisions"]:
        normalized["decisions"] = [{"content": unknown, "evidence": unknown}]
    if not normalized["actionItems"]:
        normalized["actionItems"] = [{
            "task": unknown, "owner": "待人工确认",
            "deadline": unknown, "evidence": unknown,
        }]
    if not normalized["perItemResults"]:
        normalized["perItemResults"] = [{
            "item": _clean_text(meeting.get("title"), "会议记录"),
            "result": "已生成结构化建议，需人工复核",
        }]

    validated = AIResult.model_validate(normalized).model_dump(by_alias=True)
    validated["needHumanReview"] = True
    validated["knowledgeBaseHits"] = hits
    return validated


def _call_glm(messages: List[Dict[str, str]]) -> str:
    """调用智谱 GLM 的 OpenAI 兼容接口。"""
    from openai import OpenAI

    client = OpenAI(api_key=_read_api_key(), base_url=BASE_URL, timeout=60.0)
    model = _clean_text(os.getenv("GLM_MODEL"), "glm-4-flash") or "glm-4-flash"
    response = client.chat.completions.create(
        model=model,
        messages=messages,
        temperature=0.1,
    )
    content = response.choices[0].message.content
    return _clean_text(content)


def _split_lines(text: str) -> List[str]:
    """把原始记录拆成可逐项处理的短句。"""
    parts = re.split(r"[\r\n]+|(?<=[。！？；])", text)
    return [part.strip(" -•\t") for part in parts if part.strip(" -•\t")]


def test_mode_result(meeting: Dict[str, Any], hits: List[Dict[str, Any]]) -> Dict[str, Any]:
    """未配置密钥时的确定性测试结果，仍走完整数据结构。"""
    title = _clean_text(meeting.get("title"), "未命名会议")
    raw = mask_text(meeting.get("raw_note"))
    lines = _split_lines(raw)[:40]

    decisions: List[Dict[str, str]] = []
    actions: List[Dict[str, str]] = []
    risks: List[str] = []
    topics: List[str] = []
    per_items: List[Dict[str, str]] = []

    decision_marks = ("决议", "决定", "通过", "同意", "确定", "结论")
    action_marks = ("待办", "跟进", "负责", "截止", "需要", "完成", "提交", "输出")
    risk_marks = ("风险", "待确认", "不确定", "阻塞", "歧义")

    owner_pattern = re.compile(
        r"(?:负责人|责任人)[:：\s]*([\u4e00-\u9fa5A-Za-z0-9_]{1,20})"
        r"|由([\u4e00-\u9fa5A-Za-z0-9_]{1,20})(?:负责|跟进|完成|提交)"
        r"|([\u4e00-\u9fa5A-Za-z0-9_]{1,8}?)(?=负责|跟进|完成|提交)"
    )
    deadline_pattern = re.compile(
        r"(?:(?:截止|截至|完成时间|交付时间|deadline)[:：\s]*)?"
        r"(\d{1,4}[-/.年]\d{1,2}(?:[-/.月]\d{1,2}日?)?|\d{1,2}月\d{1,2}日|下周[一二三四五六日]?|本周[一二三四五六日]?|尽快)",
        re.IGNORECASE,
    )

    for line in lines:
        short = line[:160]
        tags: List[str] = []
        is_decision = any(mark in line for mark in decision_marks)
        is_action = any(mark in line for mark in action_marks)
        is_risk = any(mark in line for mark in risk_marks)

        if is_decision:
            decisions.append({"content": short, "evidence": short})
            tags.append("决议")
        if is_action:
            owner_match = owner_pattern.search(line)
            owner = "待人工确认"
            if owner_match:
                owner = _clean_text(
                    owner_match.group(1) or owner_match.group(2) or owner_match.group(3),
                    owner,
                )
            deadline_match = deadline_pattern.search(line)
            deadline = _clean_text(
                deadline_match.group(1) if deadline_match else None,
                "原文未明确，需人工复核",
            )
            actions.append({
                "task": short,
                "owner": owner,
                "deadline": deadline,
                "evidence": short,
            })
            tags.append("待办")
        if is_risk:
            risks.append(short)
            tags.append("风险")

        topics.append(short)
        per_items.append({
            "item": short,
            "result": "、".join(tags) if tags else "已作为议题整理，需人工复核",
        })

    summary = (
        f"本次会议围绕“{title}”展开，从原始记录中整理出{len(topics)}条要点、"
        f"{len(decisions)}条决议、{len(actions)}条待办；以上均为系统建议，需人工复核。"
    )
    raw_result = {
        "summary": summary,
        "topics": topics,
        "decisions": decisions,
        "actionItems": actions,
        "risks": risks,
        "perItemResults": per_items,
        "needHumanReview": True,
        "knowledgeBaseHits": hits,
    }
    return normalize_result(raw_result, hits, meeting)


def generate_minutes(meeting: Dict[str, Any]) -> Dict[str, Any]:
    """执行固定工作流并返回成功结果或降级占位结果。"""
    meeting_dict = dict(meeting)
    masked = mask_text(meeting_dict.get("raw_note"))
    meeting_type = _clean_text(meeting_dict.get("meeting_type"))
    input_summary = build_input_summary(meeting_dict)
    hits = search_knowledge(masked, meeting_type)

    if llm_mode() == "test":
        data = test_mode_result(meeting_dict, hits)
        return {
            "degraded": False,
            "mode": "test",
            "input_summary": input_summary,
            "knowledge_base_hits": hits,
            "data": data,
        }

    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": (
            f"会议主题：{_clean_text(meeting_dict.get('title'), '未命名会议')}\n"
            f"会议类型：{meeting_type or '未分类'}\n"
            f"脱敏后的记录原文：\n{masked}\n\n"
            f"知识库参考（供判定，不要输出）：\n{json.dumps(hits, ensure_ascii=False)}"
        )},
    ]

    try:
        content = _call_glm(messages)
        parsed = parse_model_json(content)
        data = normalize_result(parsed, hits, meeting_dict)
        return {
            "degraded": False,
            "mode": "api",
            "input_summary": input_summary,
            "knowledge_base_hits": hits,
            "data": data,
        }
    except Exception as exc:
        reason = f"模型调用或解析失败：{mask_text(str(exc)[:300]) or '未知原因'}"
        return {
            "degraded": True,
            "mode": "api",
            "input_summary": input_summary,
            "knowledge_base_hits": hits,
            "reason": reason,
            "output_result": {
                "placeholder": "分析失败，待人工处理",
                "reason": reason,
                "knowledgeBaseHits": hits,
            },
        }


# ------------------------- 知识库对照报告 -------------------------

def _clip(value: Any, limit: int = 600) -> str:
    """截断长文本，控制提示词体积。"""
    text = _clean_text(value)
    return text if len(text) <= limit else text[:limit] + "…"


def build_report_snapshot(meeting: Dict[str, Any], minute: Dict[str, Any]) -> str:
    """生成脱敏后的纪要与原文摘录，作为对照报告输入。"""
    minute_view = {
        "id": minute.get("id", ""),
        "summary": _clip(mask_text(minute.get("summary"))),
        "topics": [_clip(mask_text(item), 200) for item in _as_list(minute.get("topics"))],
        "decisions": [
            {
                "content": _clip(mask_text(item.get("content")), 200),
                "evidence": _clip(mask_text(item.get("evidence")), 200),
            }
            for item in _as_list(minute.get("decisions")) if isinstance(item, dict)
        ],
        "action_items": [
            {
                "task": _clip(mask_text(item.get("task")), 200),
                "owner": _clip(mask_text(item.get("owner")), 100),
                "deadline": _clip(mask_text(item.get("deadline")), 100),
                "evidence": _clip(mask_text(item.get("evidence")), 200),
            }
            for item in _as_list(minute.get("action_items")) if isinstance(item, dict)
        ],
        "risks": [_clip(mask_text(item), 200) for item in _as_list(minute.get("risks"))],
        "need_human_review": bool(minute.get("need_human_review")),
    }
    snapshot = {
        "会议主题": _clip(mask_text(meeting.get("title")), 100),
        "会议类型": _clip(mask_text(meeting.get("meeting_type")), 50),
        "原文摘录": _clip(mask_text(meeting.get("raw_note")), 1200),
        "纪要": minute_view,
    }
    return json.dumps(snapshot, ensure_ascii=False)


def _report_evidence(minute: Dict[str, Any], meeting: Dict[str, Any]) -> str:
    """从纪要中取一段可读的依据文本。"""
    parts: List[str] = []
    for item in _as_list(minute.get("decisions"))[:2]:
        if isinstance(item, dict):
            parts.append(_clip(item.get("content"), 120))
    for item in _as_list(minute.get("action_items"))[:2]:
        if isinstance(item, dict):
            parts.append(_clip(item.get("task"), 120))
    if parts:
        return "；".join(parts)
    return _clip(minute.get("summary") or meeting.get("raw_note"), 180)


def test_mode_kb_report(
    meeting: Dict[str, Any],
    minute: Dict[str, Any],
    items: List[Dict[str, Any]],
) -> Dict[str, Any]:
    """未配置密钥时的确定性对照结论。"""
    unknown = "原文未明确，需人工复核"
    decisions = [item for item in _as_list(minute.get("decisions")) if isinstance(item, dict)]
    actions = [item for item in _as_list(minute.get("action_items")) if isinstance(item, dict)]
    evidence = mask_text(_report_evidence(minute, meeting)) or "原文未提供明确依据"

    def status_for(item: Dict[str, Any]) -> Dict[str, str]:
        text = f"{item.get('title', '')} {item.get('content', '')}"
        suggestion = "请人工核对该条目与纪要内容是否一致。"
        status = "需人工复核"

        if "原文依据" in text or "回溯" in text:
            missing = [row for row in decisions + actions if not row.get("evidence") or row.get("evidence") == unknown]
            status = "需人工复核" if missing else "符合"
            suggestion = "补齐每条决议与待办的原文依据片段。" if missing else "依据片段已填写，建议人工核对是否来自原文。"
        elif "责任人" in text or ("待办" in text and "任务" in text):
            missing = [row for row in actions if row.get("owner") in ("", "待人工确认", unknown)]
            status = "需人工复核" if missing else "符合"
            suggestion = "为未明确责任人的待办补充负责人或标记待人工确认。" if missing else "待办已包含责任人，建议人工确认姓名。"
        elif "截止" in text:
            missing = [row for row in actions if not row.get("deadline") or row.get("deadline") == unknown]
            status = "需人工复核" if missing else "符合"
            suggestion = "补充截止时间；原文只有模糊表述时保留原词。" if missing else "截止时间已提取，建议核对是否与原文字面一致。"
        elif "决议与待办" in text or "不得混淆" in text:
            status = "符合" if decisions and actions else "需人工复核"
            suggestion = "核对决议与待办是否按语义分别提取。" if status == "符合" else "纪要缺少决议或待办项，请人工判断是否原文确实未提及。"
        elif "人工复核" in text:
            status = "符合" if minute.get("need_human_review") else "需人工复核"
            suggestion = "保持所有AI结论标记为需人工复核。"
        elif "不编造" in text:
            suggestion = "逐项核对纪要中的人名、日期和数值是否能在原文中找到。"
        elif "证据优先" in text or "歧义" in text:
            suggestion = "存在摘要与原文不一致时以原文为准，并将歧义项加入风险事项。"

        return {"status": status, "evidence": evidence, "suggestion": suggestion}

    results = []
    for item in items:
        outcome = status_for(item)
        results.append({
            "id": _clean_text(item.get("id")),
            "title": _clean_text(item.get("title")),
            "category": _clean_text(item.get("category")),
            "status": outcome["status"],
            "evidence": outcome["evidence"],
            "suggestion": outcome["suggestion"],
        })
    passed = sum(1 for row in results if row["status"] == "符合")
    failed = sum(1 for row in results if row["status"] == "不符合")
    other = len(results) - passed - failed
    summary = (
        f"已对照知识库 {len(results)} 条规范：符合 {passed} 条、需人工复核 {other} 条、"
        f"不符合 {failed} 条。报告仅为建议，最终结论需人工确认。"
    )
    return {"summary": summary, "items": results, "needHumanReview": True}


def normalize_kb_report(raw: Dict[str, Any], items: List[Dict[str, Any]]) -> Dict[str, Any]:
    """校验并补齐对照报告：保证知识库每条都有结论。"""
    raw_items = {}
    for row in _as_list(raw.get("items")):
        if isinstance(row, dict):
            key = _clean_text(row.get("id")) or _clean_text(row.get("title"))
            if key:
                raw_items[key] = row

    normalized = []
    for item in items:
        key = _clean_text(item.get("id")) or _clean_text(item.get("title"))
        matched = raw_items.get(key, {})
        status = _clean_text(matched.get("status"), "需人工复核")
        if status not in ("符合", "需人工复核", "不符合"):
            status = "需人工复核"
        normalized.append({
            "id": key,
            "title": _clean_text(item.get("title")),
            "category": _clean_text(item.get("category")),
            "status": status,
            "evidence": mask_text(_clean_text(matched.get("evidence"), "原文未提供明确依据")),
            "suggestion": mask_text(_clean_text(matched.get("suggestion"), "请人工核对该条目与纪要内容是否一致。")),
        })

    validated = KBReport.model_validate({
        "summary": _clean_text(raw.get("summary"), "已完成知识库对照，结论需人工复核"),
        "items": normalized,
        "needHumanReview": True,
    }).model_dump(by_alias=True)
    validated["needHumanReview"] = True
    return validated


def generate_kb_report(meeting: Dict[str, Any], minute: Dict[str, Any]) -> Dict[str, Any]:
    """按知识库逐条对照纪要；失败时只返回降级占位结果。"""
    items = load_knowledge()
    masked_items = [
        {
            "id": _clean_text(item.get("id")),
            "category": mask_text(item.get("category")),
            "title": mask_text(item.get("title")),
            "content": mask_text(item.get("content")),
        }
        for item in items
    ]
    input_summary = (
        f"{build_input_summary(meeting)}；纪要编号：{minute.get('id', '')}；"
        f"对照知识库条目：{len(items)}条"
    )

    if llm_mode() == "test":
        raw_report = test_mode_kb_report(meeting, minute, items)
        return {
            "degraded": False,
            "mode": "test",
            "input_summary": input_summary,
            "data": normalize_kb_report(raw_report, items),
        }

    messages = [
        {"role": "system", "content": REPORT_SYSTEM_PROMPT},
        {"role": "user", "content": (
            f"会议纪要与原文摘录（已脱敏）：\n{build_report_snapshot(meeting, minute)}\n\n"
            f"知识库条目（共{len(masked_items)}条，需全部逐一对照）：\n"
            f"{json.dumps(masked_items, ensure_ascii=False)}"
        )},
    ]
    try:
        parsed = parse_model_json(_call_glm(messages))
        return {
            "degraded": False,
            "mode": "api",
            "input_summary": input_summary,
            "data": normalize_kb_report(parsed, items),
        }
    except Exception as exc:
        reason = f"对照报告生成失败：{mask_text(str(exc)[:300]) or '未知原因'}"
        return {
            "degraded": True,
            "mode": "api",
            "input_summary": input_summary,
            "reason": reason,
            "output_result": {"placeholder": "分析失败，待人工处理", "reason": reason},
        }
