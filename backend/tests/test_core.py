"""核心逻辑测试：脱敏、解析、检索、降级、数据库与权限过滤。"""
import json
import sys
import tempfile
import unittest
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND_DIR))

from fastapi import HTTPException  # noqa: E402

import database as db  # noqa: E402
import llm_service  # noqa: E402
import main  # noqa: E402
from main import minute_has_owner  # noqa: E402
from models import (  # noqa: E402
    LoginPayload, MeetingCreate, ReviewPayload, TodoStatusPayload, UserCreatePayload,
)


class LLMServiceTests(unittest.TestCase):
    def test_mask_text(self):
        text = "手机13812345678 邮箱zhang.san@example.com 证件110101199001011234"
        masked = llm_service.mask_text(text)
        self.assertIn("138****5678", masked)
        self.assertIn("zh***@example.com", masked)
        self.assertIn("110101********1234", masked)
        self.assertNotIn("13812345678", masked)

    def test_parse_model_json_repair(self):
        raw = '```json\n{"summary":"测试摘要", "topics":["议题一"]\n```'
        parsed = llm_service.parse_model_json(raw)
        self.assertEqual(parsed["summary"], "测试摘要")
        self.assertEqual(parsed["topics"], ["议题一"])

    def test_search_knowledge_forced_general(self):
        hits = llm_service.search_knowledge("讨论OKR和灰度发布，SLA指标待确认", "评审会")
        forced = [hit for hit in hits if hit["forced"]]
        self.assertEqual(len(forced), 3)
        self.assertTrue(all(hit["category"] == "通用判定口径" for hit in forced))
        self.assertLessEqual(len(hits), 6)

    def test_test_mode_extract_owner_and_deadline(self):
        meeting = {
            "title": "测试会议",
            "meeting_type": "项目例会",
            "raw_note": "待办：张三负责在12月5日前提交验证报告。",
        }
        data = llm_service.test_mode_result(meeting, [])
        action = data["actionItems"][0]
        self.assertEqual(action["owner"], "张三")
        self.assertEqual(action["deadline"], "12月5日")

    def test_normalize_forces_human_review(self):
        data = llm_service.normalize_result(
            {"summary": "摘要"}, [], {"title": "测试会议"}
        )
        self.assertIs(data["needHumanReview"], True)
        self.assertTrue(data["topics"])
        self.assertTrue(data["decisions"])
        self.assertTrue(data["actionItems"])

    def test_degraded_when_invalid_json(self):
        old_key = llm_service._read_api_key
        old_call = llm_service._call_glm
        llm_service._read_api_key = lambda: "sk-test"
        llm_service._call_glm = lambda messages: "不是JSON"
        try:
            result = llm_service.generate_minutes({
                "title": "测试会议",
                "meeting_type": "评审会",
                "raw_note": "讨论内容。",
            })
        finally:
            llm_service._read_api_key = old_key
            llm_service._call_glm = old_call
        self.assertTrue(result["degraded"])
        self.assertEqual(result["output_result"]["placeholder"], "分析失败，待人工处理")
        self.assertIn("reason", result["output_result"])

    def test_knowledge_crud_and_forced_protection(self):
        tmp = tempfile.TemporaryDirectory()
        old_path = llm_service.KNOWLEDGE_PATH
        llm_service.KNOWLEDGE_PATH = Path(tmp.name) / "kb.json"
        seed = {
            "name": "测试知识库",
            "version": "1.0.0",
            "items": [{
                "id": "KB-GEN-001", "category": "通用判定口径",
                "title": "通用判定口径-人工复核", "keywords": ["复核"], "content": "结论需人工复核",
            }],
        }
        llm_service.KNOWLEDGE_PATH.write_text(json.dumps(seed, ensure_ascii=False), encoding="utf-8")
        try:
            _, created = llm_service.add_knowledge_item({
                "category": "公司术语表", "title": "术语-测试",
                "keywords": ["测试"], "content": "用于验证的条目",
            })
            self.assertEqual(created["id"], "KB-US-001")

            updated = llm_service.update_knowledge_item("KB-US-001", {
                "category": "公司术语表", "title": "术语-已更新",
                "keywords": ["验证"], "content": "更新后的条目",
            })
            self.assertEqual(updated["title"], "术语-已更新")

            ok, reason = llm_service.delete_knowledge_item("KB-GEN-001")
            self.assertFalse(ok)
            self.assertIn("不可删除", reason)

            ok, _ = llm_service.delete_knowledge_item("KB-US-001")
            self.assertTrue(ok)
            self.assertEqual(len(llm_service.load_knowledge()), 1)
        finally:
            llm_service.KNOWLEDGE_PATH = old_path
            tmp.cleanup()

    def test_kb_report_covers_all_items(self):
        items = llm_service.load_knowledge()
        meeting = {"title": "测试会议", "meeting_type": "评审会", "raw_note": "同意上线。张三负责提交报告。"}
        minute = {
            "id": 1,
            "summary": "同意上线，张三提交报告",
            "decisions": [{"content": "同意上线", "evidence": "同意上线"}],
            "action_items": [{"task": "提交报告", "owner": "张三", "deadline": "12月5日", "evidence": "张三负责提交报告"}],
            "risks": [],
            "need_human_review": True,
        }
        raw = llm_service.test_mode_kb_report(meeting, minute, items)
        report = llm_service.normalize_kb_report(raw, items)
        self.assertEqual(len(report["items"]), len(items))
        self.assertIs(report["needHumanReview"], True)
        self.assertTrue(all(row["status"] in ("符合", "需人工复核", "不符合") for row in report["items"]))

    def test_kb_report_degraded_when_invalid_json(self):
        old_key = llm_service._read_api_key
        old_call = llm_service._call_glm
        llm_service._read_api_key = lambda: "sk-test"
        llm_service._call_glm = lambda messages: "不是JSON"
        try:
            result = llm_service.generate_kb_report(
                {"title": "测试会议", "meeting_type": "评审会", "raw_note": "讨论内容。"},
                {"id": 1, "summary": "摘要", "decisions": [], "action_items": [], "risks": []},
            )
        finally:
            llm_service._read_api_key = old_key
            llm_service._call_glm = old_call
        self.assertTrue(result["degraded"])
        self.assertEqual(result["output_result"]["placeholder"], "分析失败，待人工处理")


class DatabaseTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old_db = db.DB_PATH
        self.old_snapshot = db.SNAPSHOT_PATH
        db.DB_PATH = Path(self.tmp.name) / "test.db"
        db.SNAPSHOT_PATH = Path(self.tmp.name) / "snapshot.json"
        db.init_db()

    def tearDown(self):
        db.DB_PATH = self.old_db
        db.SNAPSHOT_PATH = self.old_snapshot
        self.tmp.cleanup()

    def test_crud_and_snapshot(self):
        meeting_id = db.insert_meeting({
            "title": "测试会议",
            "meeting_type": "评审会",
            "raw_note": "原始记录",
            "recorder": "李组织",
        })
        self.assertEqual(db.get_meeting(meeting_id)["title"], "测试会议")

        db.update_meeting(meeting_id, {
            "title": "测试会议（改）",
            "meeting_type": "复盘会",
            "raw_note": "修改后的记录",
            "recorder": "李组织",
        })
        self.assertEqual(db.get_meeting(meeting_id)["title"], "测试会议（改）")

        minute_id = db.insert_minute({
            "meeting_id": meeting_id,
            "title": "测试会议（改）",
            "summary": "摘要",
            "topics": ["议题"],
            "decisions": [{"content": "决议", "evidence": "原文"}],
            "action_items": [{"task": "待办", "owner": "张三", "deadline": "12月5日", "evidence": "原文"}],
            "risks": [],
            "per_item_results": [{"item": "原文", "result": "已整理"}],
            "knowledge_base_hits": [],
        })
        self.assertIs(db.get_minute(minute_id)["need_human_review"], True)

        db.update_minute_review(minute_id, "adopted", "确认", db.now())
        self.assertEqual(db.get_minute(minute_id)["review_action"], "adopted")

        db.insert_ai_run({
            "run_id": "run-test-001",
            "target_id": meeting_id,
            "task_name": "会议纪要生成",
            "input_summary": "脱敏摘要",
            "output_result": {"summary": "摘要"},
            "run_status": "success",
        })
        self.assertEqual(db.get_latest_run(meeting_id)["run_status"], "success")

        db.update_latest_ai_run_human(meeting_id, "adopted", "确认")
        self.assertEqual(db.get_latest_run(meeting_id)["human_decision"], "adopted")

        report_id = db.insert_kb_report({
            "meeting_id": meeting_id,
            "minute_id": minute_id,
            "summary": "对照完成",
            "items": [{"id": "KB-GEN-001", "status": "符合"}],
        })
        report = db.get_latest_kb_report(minute_id)
        self.assertEqual(report["id"], report_id)
        self.assertIs(report["need_human_review"], True)

        snapshot = json.loads(db.SNAPSHOT_PATH.read_text(encoding="utf-8"))
        self.assertTrue(any(row["id"] == meeting_id for row in snapshot["tables"]["meetings"]))
        self.assertTrue(any(row["id"] == minute_id for row in snapshot["tables"]["minutes"]))
        self.assertTrue(any(row["id"] == report_id for row in snapshot["tables"]["kb_reports"]))


class DummyRequest:
    """接口函数测试用的最小请求对象，身份由服务端 state 注入，不信任请求头。"""
    def __init__(self, actor=None):
        default = {"id": "u_organizer", "name": "李组织", "role": "organizer"}
        self.state = type("State", (), {"actor": actor or default})()
        self.headers = {"X-User-Id": "fake_admin", "X-User-Role": "organizer"}
        self.url = type("Url", (), {"path": "/api/test"})()
        self.client = None


class ExtendedFeatureTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old_db = db.DB_PATH
        self.old_snapshot = db.SNAPSHOT_PATH
        db.DB_PATH = Path(self.tmp.name) / "test.db"
        db.SNAPSHOT_PATH = Path(self.tmp.name) / "snapshot.json"
        db.init_db()

    def tearDown(self):
        db.DB_PATH = self.old_db
        db.SNAPSHOT_PATH = self.old_snapshot
        self.tmp.cleanup()

    def test_diff_helpers(self):
        self.assertEqual(main._diff_list(["议题一"], ["议题一", "议题二"])["added"], ["议题二"])
        changed = main._diff_items(
            [{"content": "决议一", "evidence": "原文一"}],
            [{"content": "决议一", "evidence": "原文二"}],
            ("content",),
        )
        self.assertEqual(len(changed["changed"]), 1)
        self.assertEqual(len(main._diff_items([], [{"id": "KB-1", "status": "符合"}], ("id",))["added"]), 1)

    def test_export_contents(self):
        minute = {
            "title": "测试会议",
            "summary": "摘要内容",
            "topics": ["议题一"],
            "decisions": [{"content": "决议一", "evidence": "原文一"}],
            "action_items": [{"task": "任务一", "owner": "张三", "deadline": "12月5日", "evidence": "原文二"}],
            "risks": ["风险一"],
            "per_item_results": [{"item": "原文", "result": "已整理"}],
            "review_action": "adopted",
            "human_note": "确认",
        }
        self.assertIn("摘要内容", main._minute_markdown(minute))
        self.assertIn("张三", main._minute_csv(minute))
        report = {"summary": "对照完成", "items": [{"id": "KB-1", "title": "条目", "status": "符合", "evidence": "原文", "suggestion": "核对"}]}
        self.assertIn("对照完成", main._report_markdown(report))
        self.assertIn("KB-1", main._report_csv(report))

    def test_filter_export_and_stats(self):
        first = db.insert_meeting({"title": "项目双周例会", "meeting_type": "项目例会", "raw_note": "原始记录"})
        second = db.insert_meeting({"title": "线上问题复盘", "meeting_type": "复盘会", "raw_note": "讨论"})
        minute_id = db.insert_minute({
            "meeting_id": first, "title": "项目双周例会", "summary": "摘要", "topics": [],
            "decisions": [], "action_items": [], "risks": [], "per_item_results": [],
            "knowledge_base_hits": [],
        })
        db.insert_ai_run({
            "run_id": "run-filter-1", "target_id": first, "task_name": "会议纪要生成",
            "input_summary": "摘要", "output_result": {}, "run_status": "success",
        })
        db.insert_kb_report({
            "meeting_id": first, "minute_id": minute_id, "summary": "对照完成",
            "items": [{"id": "KB-GEN-001", "status": "符合", "title": "条目", "evidence": "原文", "suggestion": "核对"}],
        })
        request = DummyRequest()

        filtered = main.list_meetings(request, keyword="双周", meeting_type="项目例会")
        self.assertEqual([row["id"] for row in filtered], [first])
        self.assertEqual(main.list_meetings(request, keyword="不存在"), [])

        exported = main.export_minute(minute_id, request, "csv")
        self.assertIn("摘要".encode("utf-8"), exported.body)
        self.assertIn("csv", exported.media_type)

        stats = main.get_stats(request)
        self.assertEqual(stats["totals"]["meetings"], 2)
        self.assertEqual(stats["rates"]["generation_success"], 100)
        self.assertEqual(stats["rates"]["kb_compliance"], 100)


class PermissionTests(unittest.TestCase):
    def test_minute_owner_filter(self):
        minute = {"action_items": [{"task": "提交报告", "owner": "张三"}]}
        zhangsan = {"id": "u_attendee", "name": "张三", "role": "attendee"}
        lisi = {"id": "u_attendee2", "name": "李四", "role": "attendee"}
        self.assertTrue(minute_has_owner(minute, zhangsan))
        self.assertFalse(minute_has_owner(minute, lisi))

    def test_reviewer_identity_recorder_first(self):
        actor = {"id": "u_organizer", "name": "李组织", "role": "organizer"}
        proxy = {"id": "u_organizer2", "name": "王组织", "role": "organizer"}
        self.assertEqual(
            main.reviewer_identity(actor, {"recorder_id": "u_organizer"})["role"], "recorder"
        )
        self.assertEqual(
            main.reviewer_identity(proxy, {"recorder_id": "u_organizer"})["role"],
            "organizer_proxy",
        )
        self.assertEqual(
            main.reviewer_identity(actor, {"recorder": "李组织"})["role"], "recorder"
        )

    def test_review_permission_only_recorder_or_organizer(self):
        meeting = {"recorder_id": "u_organizer", "recorder": "李组织"}
        recorder = {"id": "u_organizer", "name": "李组织", "role": "organizer"}
        proxy = {"id": "u_organizer2", "name": "王组织", "role": "organizer"}
        other = {"id": "u_attendee2", "name": "李四", "role": "attendee"}
        self.assertTrue(main.can_review(recorder, meeting))
        self.assertTrue(main.can_review(proxy, meeting))
        self.assertFalse(main.can_review(other, meeting))
        self.assertTrue(main.can_review(
            {"id": "u_organizer", "name": "李组织", "role": "attendee"}, meeting
        ))

    def test_review_fields_hidden_from_others(self):
        row = {
            "review_action": "adopted",
            "human_note": "确认负责人",
            "reviewed_at": "2026-12-02 10:00:00",
            "reviewer_role": "recorder",
            "reviewer_label": "记录人本人",
            "recorder_id": "u_organizer",
            "recorder": "李组织",
        }
        organizer = {"id": "u_organizer", "name": "李组织", "role": "organizer"}
        other = {"id": "u_attendee2", "name": "李四", "role": "attendee"}
        shown = main.restrict_review_view(row, organizer)
        self.assertTrue(shown["can_review"])
        self.assertEqual(shown["review_action"], "adopted")
        hidden = main.restrict_review_view(row, other)
        self.assertFalse(hidden["can_review"])
        for field in main.REVIEW_FIELDS:
            self.assertNotIn(field, hidden)


class ExportTests(unittest.TestCase):
    def test_minute_docx_and_pdf(self):
        import export_service
        blocks = export_service.minute_blocks({
            "title": "导出验证会",
            "created_at": "2026-12-03 10:00:00",
            "summary": "验证 Word 与 PDF 导出。",
            "topics": ["导出格式"],
            "decisions": [{"content": "支持四种格式", "evidence": "原文"}],
            "action_items": [{"task": "验证下载", "owner": "张三", "deadline": "12月5日", "evidence": "原文"}],
            "risks": ["无"],
            "per_item_results": ["已提取"],
        })
        docx_bytes = export_service.render_docx(blocks)
        pdf_bytes = export_service.render_pdf(blocks)
        self.assertTrue(docx_bytes.startswith(b"PK"))
        self.assertTrue(pdf_bytes.startswith(b"%PDF"))
        self.assertGreater(len(docx_bytes), 1000)
        self.assertGreater(len(pdf_bytes), 1000)

    def test_review_section_only_when_allowed(self):
        import export_service
        minute = {"title": "复核可见性", "summary": "测试"}
        blocks = export_service.minute_blocks(minute)
        self.assertFalse(any(block.get("text", "").startswith("七、人工复核") for block in blocks))
        minute["review_action"] = "adopted"
        minute["human_note"] = "确认"
        blocks = export_service.minute_blocks(minute)
        self.assertTrue(any(block.get("text", "").startswith("七、人工复核") for block in blocks))


class AuthSecurityTests(unittest.TestCase):
    """登录、会话、严格越权控制与风险告警测试。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old_db = db.DB_PATH
        self.old_snapshot = db.SNAPSHOT_PATH
        db.DB_PATH = Path(self.tmp.name) / "test.db"
        db.SNAPSHOT_PATH = Path(self.tmp.name) / "snapshot.json"
        db.init_db()

    def tearDown(self):
        db.DB_PATH = self.old_db
        db.SNAPSHOT_PATH = self.old_snapshot
        self.tmp.cleanup()

    def test_password_hash_and_session(self):
        salt, digest = db.hash_password("Test@123456")
        self.assertTrue(db.verify_password("Test@123456", salt, digest))
        self.assertFalse(db.verify_password("Wrong@123456", salt, digest))
        self.assertNotIn("Test@123456", digest)

        user_id = db.insert_user({
            "username": "wangwu", "password": "Test@123456", "name": "王五", "role": "attendee",
        })
        token = db.create_session(user_id)
        self.assertEqual(db.get_session_user(token)["username"], "wangwu")
        self.assertTrue(db.delete_session(token))
        self.assertIsNone(db.get_session_user(token))

    def test_login_success_and_failure_alert(self):
        request = DummyRequest()
        result = main.login(LoginPayload(username="organizer", password="Org@123456"), request)
        self.assertTrue(result["token"])
        self.assertEqual(result["user"]["role"], "organizer")
        self.assertNotIn("password_hash", result["user"])

        before = db.count_open_risk_alerts()
        with self.assertRaises(HTTPException) as ctx:
            main.login(LoginPayload(username="organizer", password="wrong"), request)
        self.assertEqual(ctx.exception.status_code, 401)
        self.assertGreater(db.count_open_risk_alerts(), before)

    def test_header_cannot_forge_identity(self):
        request = type("RawRequest", (), {
            "headers": {"X-User-Id": "u_organizer", "X-User-Role": "organizer"},
            "url": type("Url", (), {"path": "/api/meetings"})(),
            "client": None,
            "state": type("State", (), {})(),
        })()
        with self.assertRaises(HTTPException) as ctx:
            main.get_actor(request)
        self.assertEqual(ctx.exception.status_code, 401)

    def test_non_recorder_cannot_update_delete_or_generate(self):
        meeting_id = db.insert_meeting({
            "title": "本人记录", "raw_note": "原始记录",
            "recorder": "李组织", "recorder_id": "u_organizer",
        })
        other = {"id": "u_attendee", "name": "张三", "role": "attendee"}
        proxy = {"id": "u_organizer2", "name": "王组织", "role": "organizer"}
        payload = MeetingCreate(title="篡改标题", raw_note="篡改内容", recorder="张三")
        before = db.count_open_risk_alerts()

        for actor in (other, proxy):
            with self.assertRaises(HTTPException) as ctx:
                main.update_meeting(meeting_id, payload, DummyRequest(actor))
            self.assertEqual(ctx.exception.status_code, 403)
            with self.assertRaises(HTTPException):
                main.delete_meeting(meeting_id, DummyRequest(actor))
            with self.assertRaises(HTTPException):
                main.generate_minutes(meeting_id, DummyRequest(actor))

        self.assertEqual(db.get_meeting(meeting_id)["title"], "本人记录")
        self.assertGreater(db.count_open_risk_alerts(), before)

    def test_recorder_can_update_own_meeting(self):
        meeting_id = db.insert_meeting({
            "title": "本人记录", "raw_note": "原始记录",
            "recorder": "张三", "recorder_id": "u_attendee",
        })
        actor = {"id": "u_attendee", "name": "张三", "role": "attendee"}
        main.update_meeting(
            meeting_id,
            MeetingCreate(title="本人已修改", raw_note="更新内容", recorder="李组织"),
            DummyRequest(actor),
        )
        updated = db.get_meeting(meeting_id)
        self.assertEqual(updated["title"], "本人已修改")
        self.assertEqual(updated["recorder"], "张三")

    def test_attendee_can_only_view_own_recorded_meeting(self):
        own_id = db.insert_meeting({
            "title": "张三本人记录", "raw_note": "本人录入的原始记录",
            "recorder": "张三", "recorder_id": "u_attendee",
        })
        other_id = db.insert_meeting({
            "title": "他人记录", "raw_note": "待办：张三负责在12月5日前提交报告。",
            "recorder": "李四", "recorder_id": "u_attendee2",
        })
        zhangsan = {"id": "u_attendee", "name": "张三", "role": "attendee"}
        organizer = {"id": "u_organizer", "name": "李组织", "role": "organizer"}

        self.assertEqual(main.visible_meeting(DummyRequest(zhangsan), own_id)["id"], own_id)
        self.assertEqual([row["id"] for row in main.list_meetings(DummyRequest(zhangsan))], [own_id])
        with self.assertRaises(HTTPException) as ctx:
            main.visible_meeting(DummyRequest(zhangsan), other_id)
        self.assertEqual(ctx.exception.status_code, 403)

        # 组织者兜底可查看全部，但仍不能修改他人记录
        self.assertEqual(main.visible_meeting(DummyRequest(organizer), other_id)["id"], other_id)
        with self.assertRaises(HTTPException):
            main.update_meeting(
                other_id, MeetingCreate(title="代改", raw_note="代改", recorder="李组织"),
                DummyRequest(organizer),
            )

    def test_workflow_submit_review_and_feedback(self):
        meeting_id = db.insert_meeting({
            "title": "流程会议", "raw_note": "原始记录",
            "recorder": "张三", "recorder_id": "u_attendee",
        })
        minute_id = db.insert_minute({
            "meeting_id": meeting_id, "title": "流程会议", "created_at": db.now(),
        })
        organizer = {"id": "u_organizer", "name": "李组织", "role": "organizer"}
        recorder = {"id": "u_attendee", "name": "张三", "role": "attendee"}

        self.assertEqual(db.get_minute(minute_id)["workflow_status"], "draft")
        with self.assertRaises(HTTPException) as ctx:
            main.review_minute(minute_id, ReviewPayload(action="adopted"), DummyRequest(organizer))
        self.assertEqual(ctx.exception.status_code, 400)
        with self.assertRaises(HTTPException) as ctx:
            main.submit_minute(minute_id, DummyRequest(organizer))
        self.assertEqual(ctx.exception.status_code, 403)

        submitted = main.submit_minute(minute_id, DummyRequest(recorder))
        self.assertEqual(submitted["workflow_status"], "submitted")
        reviewed = main.review_minute(
            minute_id, ReviewPayload(action="rejected", comment="请修改"), DummyRequest(organizer)
        )
        self.assertEqual(reviewed["workflow_status"], "feedback")
        self.assertEqual(reviewed["reviewer_role"], "organizer_proxy")
        resubmitted = main.submit_minute(minute_id, DummyRequest(recorder))
        self.assertEqual(resubmitted["workflow_status"], "submitted")
        adopted = main.review_minute(
            minute_id, ReviewPayload(action="adopted", comment="通过"), DummyRequest(organizer)
        )
        self.assertEqual(adopted["workflow_status"], "archived")

    def test_todo_status_closed_loop(self):
        meeting_id = db.insert_meeting({
            "title": "待办会议", "raw_note": "原始记录",
            "recorder": "张三", "recorder_id": "u_attendee",
        })
        minute_id = db.insert_minute({
            "meeting_id": meeting_id, "title": "待办会议", "created_at": db.now(),
            "action_items": db.normalize_action_items([
                {"task": "提交报告"}, {"task": "验证回退"},
            ]),
        })
        organizer = {"id": "u_organizer", "name": "李组织", "role": "organizer"}
        recorder = {"id": "u_attendee", "name": "张三", "role": "attendee"}
        item = db.get_minute(minute_id)["action_items"][0]
        self.assertTrue(item["id"])
        self.assertEqual(item["status"], "pending")

        with self.assertRaises(HTTPException) as ctx:
            main.update_todo_status(
                minute_id, item["id"], TodoStatusPayload(status="done"), DummyRequest(organizer)
            )
        self.assertEqual(ctx.exception.status_code, 403)
        updated = main.update_todo_status(
            minute_id, item["id"], TodoStatusPayload(status="done"), DummyRequest(recorder)
        )
        self.assertEqual(updated["action_items"][0]["status"], "done")
        stats = main.get_stats(DummyRequest(organizer))
        self.assertIn("todo_completion", stats["rates"])
        self.assertGreater(stats["rates"]["todo_completion"], 0)

    def test_meeting_fields_and_audit_log_visibility(self):
        recorder = {"id": "u_attendee", "name": "张三", "role": "attendee"}
        organizer = {"id": "u_organizer", "name": "李组织", "role": "organizer"}
        created = main.create_meeting(
            MeetingCreate(
                title="字段会议", raw_note="内容", recorder="张三",
                meeting_date="2026-12-04", location="3楼会议室A", attendees="张三、李四",
            ),
            DummyRequest(recorder),
        )
        self.assertEqual(created["meeting_date"], "2026-12-04")
        self.assertEqual(created["location"], "3楼会议室A")
        rows = main.list_meetings(DummyRequest(recorder), meeting_date="2026-12-04")
        self.assertEqual([row["id"] for row in rows], [created["id"]])

        logs = main.list_op_logs(DummyRequest(organizer))
        self.assertTrue(any(row["action"] == "MEETING_CREATE" for row in logs))
        with self.assertRaises(HTTPException) as ctx:
            main.list_op_logs(DummyRequest(recorder))
        self.assertEqual(ctx.exception.status_code, 403)

    def test_user_delete_and_last_organizer_guard(self):
        user_id = db.insert_user({
            "username": "temp", "password": "Test@123456", "name": "临时", "role": "organizer",
        })
        self.assertTrue(main.remove_user(user_id, DummyRequest())["deleted"])
        self.assertIsNone(db.get_user(user_id))
        self.assertEqual(db.count_active_organizers(), 1)
        with self.assertRaises(HTTPException) as ctx:
            main.remove_user("u_organizer", DummyRequest())
        self.assertEqual(ctx.exception.status_code, 400)

    def test_create_user_payload_validation(self):
        payload = UserCreatePayload(
            username="newuser", password="Test@123456", name="新用户", role="attendee"
        )
        user_id = main.create_user(payload, DummyRequest())["id"]
        self.assertEqual(db.get_user(user_id)["username"], "newuser")

    def test_stable_todo_id_is_deterministic(self):
        """同一会议同一任务编号跨版本一致，任务文本格式差异不影响。"""
        first = db.normalize_action_items([{"task": "提交 报告 v2"}], meeting_id=7)
        second = db.normalize_action_items([{"task": "提交报告v2"}], meeting_id=7)
        other_meeting = db.normalize_action_items([{"task": "提交报告v2"}], meeting_id=8)
        self.assertEqual(first[0]["id"], second[0]["id"])
        self.assertNotEqual(first[0]["id"], other_meeting[0]["id"])
        self.assertTrue(first[0]["id"].startswith("todo_7_"))

    def test_todo_progress_inherited_across_versions(self):
        """重新生成时同一任务继承已确认状态，编号保持一致。"""
        meeting_id = db.insert_meeting({
            "title": "继承会议", "raw_note": "记录",
            "recorder": "张三", "recorder_id": "u_attendee",
        })
        first_id = db.insert_minute({
            "meeting_id": meeting_id, "title": "继承会议",
            "action_items": db.normalize_action_items([{"task": "提交报告"}], meeting_id),
        })
        first_item = db.get_minute(first_id)["action_items"][0]
        db.update_action_item_status(first_id, first_item["id"], "done")

        second_id = db.insert_minute({
            "meeting_id": meeting_id, "title": "继承会议",
            "action_items": db.normalize_action_items([{"task": "提交报告"}], meeting_id),
        })
        second_item = db.get_minute(second_id)["action_items"][0]
        self.assertEqual(second_item["id"], first_item["id"])
        self.assertEqual(second_item["status"], "done")

    def test_todo_status_syncs_across_versions(self):
        """在任一版本更新状态，同会议所有版本的同一任务同步。"""
        meeting_id = db.insert_meeting({
            "title": "同步会议", "raw_note": "记录",
            "recorder": "张三", "recorder_id": "u_attendee",
        })
        ids = []
        for _ in range(2):
            ids.append(db.insert_minute({
                "meeting_id": meeting_id, "title": "同步会议",
                "action_items": db.normalize_action_items([{"task": "验证回退"}], meeting_id),
            }))
        todo_id = db.get_minute(ids[0])["action_items"][0]["id"]
        self.assertTrue(db.update_action_item_status(ids[1], todo_id, "in_progress"))
        for minute_id in ids:
            self.assertEqual(
                db.get_minute(minute_id)["action_items"][0]["status"], "in_progress"
            )

    def test_stats_dedup_todo_across_versions(self):
        """看板按会议只统计最新一版，同一任务不重复计数。"""
        organizer = {"id": "u_organizer", "name": "李组织", "role": "organizer"}
        meeting_id = db.insert_meeting({
            "title": "去重会议", "raw_note": "记录",
            "recorder": "李组织", "recorder_id": "u_organizer",
        })
        for _ in range(3):
            db.insert_minute({
                "meeting_id": meeting_id, "title": "去重会议",
                "action_items": db.normalize_action_items(
                    [{"task": "同一任务"}, {"task": "另一任务"}], meeting_id
                ),
            })
        stats = main.get_stats(DummyRequest(organizer))
        total = sum(stats["counts"]["todo_status"].values())
        self.assertEqual(total, 2)

    def test_review_writes_back_to_specific_version(self):
        """复核旧版纪要时意见只回写该版 AI 记录，不串到最新版。"""
        organizer = {"id": "u_organizer", "name": "李组织", "role": "organizer"}
        meeting_id = db.insert_meeting({
            "title": "版本复核会议", "raw_note": "记录",
            "recorder": "李组织", "recorder_id": "u_organizer",
        })
        old_id = db.insert_minute({
            "meeting_id": meeting_id, "title": "版本复核会议",
            "action_items": [], "workflow_status": "submitted",
        })
        old_run = db.insert_ai_run({
            "run_id": "run-old", "target_id": meeting_id, "minute_id": old_id,
            "task_name": "会议纪要生成", "run_status": "success",
        })
        new_id = db.insert_minute({
            "meeting_id": meeting_id, "title": "版本复核会议",
            "action_items": [], "workflow_status": "submitted",
        })
        new_run = db.insert_ai_run({
            "run_id": "run-new", "target_id": meeting_id, "minute_id": new_id,
            "task_name": "会议纪要生成", "run_status": "success",
        })
        main.review_minute(
            old_id, ReviewPayload(action="rejected", comment="旧版需修改"),
            DummyRequest(organizer),
        )
        runs = {r["run_id"]: r for r in db.list_ai_runs()}
        self.assertEqual(runs[old_run]["human_decision"], "rejected")
        self.assertEqual(runs[old_run]["human_comment"], "旧版需修改")
        self.assertEqual(runs[new_run]["human_decision"], "")

    def test_review_fallback_for_legacy_run(self):
        """旧数据无 minute_id 关联时，按创建时间兜底回写仍生效。"""
        meeting_id = db.insert_meeting({
            "title": "旧版复核会议", "raw_note": "记录",
            "recorder": "李组织", "recorder_id": "u_organizer",
        })
        stamp = db.now()
        minute_id = db.insert_minute({
            "meeting_id": meeting_id, "title": "旧版复核会议",
            "action_items": [], "created_at": stamp,
        })
        run_id = db.insert_ai_run({
            "run_id": "run-legacy", "target_id": meeting_id,
            "task_name": "会议纪要生成", "run_status": "success", "created_at": stamp,
        })
        ok, match = db.update_ai_run_human_by_minute(
            minute_id, "adopted", "兜底确认", meeting_id
        )
        self.assertTrue(ok)
        self.assertEqual(match, "time_fallback")
        run = next(r for r in db.list_ai_runs() if r["run_id"] == run_id)
        self.assertEqual(run["human_decision"], "adopted")


if __name__ == "__main__":
    unittest.main(verbosity=2)
