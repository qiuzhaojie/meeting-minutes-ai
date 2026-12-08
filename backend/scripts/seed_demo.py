"""写入演示数据：会议记录、AI纪要、知识库对照报告、运行记录与人工复核记录。"""
import argparse
import os
import sys
import uuid
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND_DIR))

import database as db  # noqa: E402
import llm_service  # noqa: E402

# 覆盖正常、边界、敏感信息与权限可见性等场景
DEMO_MEETINGS = [
    {
        "title": "项目双周例会",
        "meeting_type": "项目例会",
        "recorder": "李组织",
        "raw_note": (
            "讨论灰度发布范围与SLA。决议：同意本周启动灰度发布，先覆盖10%流量。"
            "待办：张三负责在12月5日前提交验证报告，李四负责跟进监控面板。"
            "风险：SLA指标待确认。联系人13812345678，邮箱zhang.san@example.com。"
        ),
    },
    {
        "title": "Q4目标评审会",
        "meeting_type": "评审会",
        "recorder": "李组织",
        "raw_note": (
            "评审Q4 OKR完成情况。决议：确认SLA可用性目标为99.9%。"
            "待办：王五负责在下周三前补充压测数据。"
            "风险：压测环境与生产配置不一致，需人工复核。"
        ),
    },
    {
        "title": "线上问题复盘会",
        "meeting_type": "复盘会",
        "recorder": "李组织",
        "raw_note": (
            "复盘上周线上问题。讨论：告警延迟导致响应变慢。"
            "决议：后续增加告警分级。待办：尽快补充值班手册。风险：责任人未明确。"
        ),
    },
    {
        "title": "研发晨会",
        "meeting_type": "晨会",
        "recorder": "李组织",
        "raw_note": (
            "晨会同步各小组进度。讨论：前端联调依赖接口文档，后端反馈字段口径已更新。"
            "暂无明确决议与待办。"
        ),
    },
    {
        "title": "搜索改版需求讨论",
        "meeting_type": "需求讨论会",
        "recorder": "李组织",
        "raw_note": (
            "需求讨论会确认搜索改版。决议与待办：同意新版交互方案，"
            "张三负责在12月10日前输出交互稿。风险：埋点方案待确认。"
        ),
    },
    {
        "title": "权限模型安全评审",
        "meeting_type": "评审会",
        "recorder": "李组织",
        "raw_note": (
            "安全评审讨论权限模型。决议：通过最小权限原则。"
            "待办：李四负责在12月8日前完成账号梳理。"
            "测试用证件号110101199001011234，仅用于验证脱敏。"
        ),
    },
    {
        "title": "运营活动周会",
        "meeting_type": "项目例会",
        "recorder": "李组织",
        "raw_note": (
            "运营周会讨论活动排期。决议：活动于12月中旬启动。"
            "待办：赵六负责尽快提交预算表。风险：预算口径待确认。"
        ),
    },
    {
        "title": "缓存方案技术分享",
        "meeting_type": "复盘会",
        "recorder": "李组织",
        "raw_note": "技术分享会介绍缓存方案。讨论：本地缓存与分布式缓存的适用边界。",
    },
    # 以下四场由参会人本人录入，组织者只做复核兜底，不代改内容
    {
        "title": "客户端崩溃问题复盘",
        "meeting_type": "复盘会",
        "recorder": "张三",
        "recorder_id": "u_attendee",
        "raw_note": (
            "复盘客户端启动崩溃。决议：先回退1.2.0热修复包。"
            "待办：张三负责在12月6日前整理崩溃日志并同步结论，李四负责验证回退版本。"
            "风险：日志采集不全，需人工复核。"
        ),
    },
    {
        "title": "前端组件规范讨论",
        "meeting_type": "需求讨论会",
        "recorder": "张三",
        "recorder_id": "u_attendee",
        "raw_note": (
            "讨论表单组件规范。决议：统一必填项标识。"
            "待办：张三负责在12月9日前输出组件清单。"
            "风险：移动端样式待确认。"
        ),
    },
    {
        "title": "账号权限梳理会",
        "meeting_type": "评审会",
        "recorder": "李四",
        "recorder_id": "u_attendee2",
        "raw_note": (
            "梳理项目账号权限。决议：按最小权限原则回收临时管理员。"
            "待办：李四负责在12月7日前提交账号清单，张三负责确认角色映射。"
            "风险：部分外包账号归属不清，需人工复核。"
        ),
    },
    {
        "title": "监控告警优化会",
        "meeting_type": "项目例会",
        "recorder": "李四",
        "recorder_id": "u_attendee2",
        "raw_note": (
            "讨论告警噪音问题。决议：增加告警分级规则。"
            "待办：李四负责在12月11日前完成告警分级草稿。"
            "风险：告警阈值待确认。"
        ),
    },
]

# 会议基础字段：日期、地点、参会人，便于列表按时间筛选与展示
MEETING_META = {
    "项目双周例会": ("2026-12-01", "3楼会议室A", "李组织、张三、李四"),
    "Q4目标评审会": ("2026-12-02", "评审室", "李组织、王五"),
    "线上问题复盘会": ("2026-12-03", "线上会议", "李组织、张三"),
    "研发晨会": ("2026-12-04", "研发区站会区", "李组织、张三、李四"),
    "搜索改版需求讨论": ("2026-12-05", "2楼讨论室", "李组织、张三"),
    "权限模型安全评审": ("2026-12-06", "安全评审室", "李组织、李四"),
    "运营活动周会": ("2026-12-07", "运营会议室", "李组织、赵六"),
    "缓存方案技术分享": ("2026-12-08", "培训室", "李组织、李四"),
    "客户端崩溃问题复盘": ("2026-12-06", "线上会议", "张三、李四"),
    "前端组件规范讨论": ("2026-12-09", "前端工位区", "张三、李四"),
    "账号权限梳理会": ("2026-12-07", "小会议室B", "李四、张三、李组织"),
    "监控告警优化会": ("2026-12-11", "运维会议室", "李四、李组织"),
}

# 按会议标题设置人工复核结果：组织者复核兜底，记录人本人收到反馈
REVIEW_PLAN = [
    ("项目双周例会", "adopted", "已确认负责人与截止时间，采纳AI建议。", "u_organizer", "recorder"),
    ("Q4目标评审会", "rejected", "SLA数值需重新核对，暂不采纳。", "u_organizer", "recorder"),
    ("线上问题复盘会", "pending", "等待责任人确认后再复核。", "u_organizer", "recorder"),
    ("客户端崩溃问题复盘", "rejected", "回退方案可行，但崩溃日志需张三补充完整后再复核。", "u_organizer", "organizer_proxy"),
    ("前端组件规范讨论", "pending", "移动端样式口径待确认，暂不处理。", "u_organizer", "organizer_proxy"),
    ("账号权限梳理会", "adopted", "账号清单符合最小权限原则，复核通过。", "u_organizer", "organizer_proxy"),
]


def reset_demo_data() -> None:
    """清空演示数据表，仅在显式传入 --reset 时执行。"""
    with db.transaction() as conn:
        for table in ("minutes", "meetings", "kb_reports", "op_logs", "ai_runs"):
            conn.execute(f"DELETE FROM {table}")


def insert_meetings() -> dict:
    """写入会议记录并返回标题到ID的映射。"""
    result = {}
    for item in DEMO_MEETINGS:
        data = dict(item)
        data["recorder_id"] = data.get("recorder_id", "u_organizer")
        meeting_date, location, attendees = MEETING_META.get(item["title"], ("", "", ""))
        data["meeting_date"] = meeting_date
        data["location"] = location
        data["attendees"] = attendees
        meeting_id = db.insert_meeting(data)
        result[item["title"]] = meeting_id
    return result


def generate_minutes_for_all(title_to_id: dict, use_real_model: bool) -> None:
    """为所有演示会议生成纪要；默认使用测试模式避免消耗真实额度。"""
    if not use_real_model:
        os.environ["OPENAI_API_KEY"] = ""

    for title, meeting_id in title_to_id.items():
        meeting = db.get_meeting(meeting_id)
        result = llm_service.generate_minutes(meeting)
        run_id = str(uuid.uuid4())
        if result["degraded"]:
            db.insert_ai_run({
                "run_id": run_id,
                "target_id": meeting_id,
                "task_name": "会议纪要生成",
                "input_summary": result["input_summary"],
                "output_result": result["output_result"],
                "run_status": "degraded",
            })
            print(f"降级：{title}")
            continue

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
        recorder_id = meeting.get("recorder_id", "u_organizer")
        recorder_role = "organizer" if recorder_id == "u_organizer" else "attendee"
        db.insert_op_log({
            "operator_id": recorder_id,
            "operator_role": recorder_role,
            "target_type": "minute",
            "target_id": minute_id,
            "action": "AI_GENERATE_SUCCESS",
            "before_value": {},
            "after_value": {"run_id": run_id, "title": title},
            "result": "SUCCESS",
        })
        print(f"已生成：{title} -> 纪要#{minute_id}，模式={result['mode']}")


def generate_kb_reports_for_all(title_to_id: dict) -> None:
    """为每份演示纪要生成对照报告；始终使用测试模式，不消耗模型额度。"""
    old_key = os.environ.get("OPENAI_API_KEY", "")
    os.environ["OPENAI_API_KEY"] = ""
    try:
        for title, meeting_id in title_to_id.items():
            meeting = db.get_meeting(meeting_id)
            minute = db.get_latest_minute(meeting_id)
            if not meeting or not minute:
                continue
            result = llm_service.generate_kb_report(meeting, minute)
            if result["degraded"]:
                print(f"对照报告降级：{title}")
                continue
            data = result["data"]
            db.insert_kb_report({
                "meeting_id": meeting_id,
                "minute_id": minute["id"],
                "summary": data["summary"],
                "items": data["items"],
            })
            db.insert_ai_run({
                "run_id": str(uuid.uuid4()),
                "target_id": meeting_id,
                "task_name": "知识库对照报告",
                "input_summary": result["input_summary"],
                "output_result": data,
                "run_status": "success",
            })
            print(f"已对照：{title} -> {len(data['items'])} 条规范")
    finally:
        os.environ["OPENAI_API_KEY"] = old_key


def add_demo_second_versions(title_to_id: dict) -> None:
    """为两场会议补充第二版纪要与对照报告，便于演示历史版本对比。"""
    for title in ("缓存方案技术分享", "账号权限梳理会"):
        meeting_id = title_to_id.get(title)
        meeting = db.get_meeting(meeting_id) if meeting_id else None
        latest = db.get_latest_minute(meeting_id) if meeting_id else None
        if not meeting or not latest:
            continue

        second = dict(latest)
        second.pop("id", None)
        second["title"] = meeting["title"]
        second["summary"] = str(latest.get("summary", "")) + " 复核补充：建议明确后续执行口径。"
        second["topics"] = list(latest.get("topics") or []) + ["补充讨论：执行口径"]
        second["decisions"] = list(latest.get("decisions") or []) + [{
            "content": "确定补充执行口径", "evidence": "建议明确后续执行口径",
        }]
        second["action_items"] = db.normalize_action_items(
            list(latest.get("action_items") or []) + [{
                "task": "补充执行口径文档", "owner": meeting.get("recorder", "李四"),
                "deadline": "下周三", "evidence": "建议明确后续执行口径",
            }], meeting_id,
        )
        second["per_item_results"] = list(latest.get("per_item_results") or []) + [{
            "item": "复核补充：执行口径", "result": "已补充为待办，需人工确认",
        }]
        second["created_at"] = db.now()
        minute_id = db.insert_minute(second)
        db.insert_ai_run({
            "run_id": str(uuid.uuid4()),
            "target_id": meeting_id,
            "minute_id": minute_id,
            "task_name": "会议纪要生成",
            "input_summary": "演示第二版纪要（测试模式）",
            "output_result": {"summary": second["summary"]},
            "run_status": "success",
        })

        old_key = os.environ.get("OPENAI_API_KEY", "")
        os.environ["OPENAI_API_KEY"] = ""
        try:
            result = llm_service.generate_kb_report(meeting, db.get_minute(minute_id))
        finally:
            os.environ["OPENAI_API_KEY"] = old_key
        if not result["degraded"]:
            db.insert_kb_report({
                "meeting_id": meeting_id,
                "minute_id": minute_id,
                "summary": result["data"]["summary"],
                "items": result["data"]["items"],
            })
            db.insert_ai_run({
                "run_id": str(uuid.uuid4()),
                "target_id": meeting_id,
                "task_name": "知识库对照报告",
                "input_summary": result["input_summary"],
                "output_result": result["data"],
                "run_status": "success",
            })
        print(f"已补充历史版本：{title} -> 纪要#{minute_id}")


def apply_reviews(title_to_id: dict) -> None:
    """写入人工复核演示数据；参会人纪要由组织者代复核。"""
    for title, action, comment, reviewer_id, reviewer_role in REVIEW_PLAN:
        meeting_id = title_to_id.get(title)
        if not meeting_id:
            continue
        minute = db.get_latest_minute(meeting_id)
        if not minute:
            continue
        db.update_minute_workflow(minute["id"], "submitted")
        db.update_minute_review(
            minute["id"], action, comment, db.now(), reviewer_id, reviewer_role
        )
        db.update_ai_run_human_by_minute(minute["id"], action, comment, meeting_id)
        db.insert_op_log({
            "operator_id": reviewer_id,
            "operator_role": "organizer",
            "target_type": "minute",
            "target_id": minute["id"],
            "action": "HUMAN_REVIEW",
            "before_value": {"review_action": ""},
            "after_value": {"review_action": action, "reviewer_role": reviewer_role},
            "result": "SUCCESS",
        })
        print(f"已复核：{title} -> {action}（{reviewer_role}）")


def apply_workflow_demo(title_to_id: dict) -> None:
    """预置工作流状态：留一场草稿演示提交动作，其余版本进入待复核。"""
    for meeting_id in title_to_id.values():
        for minute in db.list_minutes_by_meeting(meeting_id):
            db.update_minute_workflow(minute["id"], "submitted")
    draft_meeting = title_to_id.get("研发晨会")
    draft_minute = db.get_latest_minute(draft_meeting) if draft_meeting else None
    if draft_minute:
        db.update_minute_workflow(draft_minute["id"], "draft")


def apply_todo_statuses(title_to_id: dict) -> None:
    """预置待办状态，便于统计看板展示完成率与逾期率。

    同一稳定编号的待办只设置一次（状态会自动同步到该会议所有版本），
    避免跨版本重复统计与状态互相覆盖。
    """
    statuses = ("done", "in_progress", "overdue")
    counter = 0
    seen: set = set()
    for meeting_id in title_to_id.values():
        for minute in db.list_minutes_by_meeting(meeting_id):
            for item in minute.get("action_items") or []:
                if not isinstance(item, dict) or not item.get("id"):
                    continue
                todo_id = item["id"]
                if todo_id in seen:
                    continue
                seen.add(todo_id)
                db.update_action_item_status(
                    minute["id"], todo_id, statuses[counter % 3]
                )
                counter += 1


def main() -> None:
    parser = argparse.ArgumentParser(description="写入会议纪要系统演示数据")
    parser.add_argument("--reset", action="store_true", help="先清空现有数据")
    parser.add_argument("--real", action="store_true", help="调用真实GLM生成，默认使用测试模式")
    args = parser.parse_args()

    db.init_db()
    if args.reset:
        reset_demo_data()
        print("已清空原有数据")

    if db.list_meetings() and not args.reset:
        print("数据库已有数据，跳过写入。如需重建请加 --reset")
        return

    title_to_id = insert_meetings()
    generate_minutes_for_all(title_to_id, args.real)
    generate_kb_reports_for_all(title_to_id)
    add_demo_second_versions(title_to_id)
    apply_workflow_demo(title_to_id)
    apply_reviews(title_to_id)
    apply_todo_statuses(title_to_id)

    conn_counts = {
        name: len(getattr(db, "list_" + name)()) if name in ("meetings", "minutes") else None
        for name in ("meetings", "minutes")
    }
    print("完成：", conn_counts)
    print("快照：", db.SNAPSHOT_PATH)


if __name__ == "__main__":
    main()
