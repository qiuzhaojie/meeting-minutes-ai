# 会议纪要智能生成与待办提取系统

一个单点 AI 应用：输入非结构化会议原始记录，自动生成摘要、议题、决议、待办、责任人与截止时间，并保留完整的人工复核链路。内置可维护的知识库，AI 可按知识库逐条对照纪要输出合规检查报告；支持会议筛选、纪要/报告导出、历史版本对比与统计看板。AI 只给建议，所有结论强制标记“需人工复核”。

## 项目解决什么问题
传统会议纪要依赖人工整理，耗时且容易遗漏决议、待办、责任人与截止时间；人工整理也没有统一的知识库对照标准，难以保证每条结论可追溯。本系统把非结构化原始记录自动转成结构化纪要， AI 输出全部标注“需人工复核”，并配合人工复核闭环、稳定编号的待办跟踪与知识库逐条对照，兼顾效率与责任归属。

## 主要功能
- **AI 生成纪要**：脱敏、知识库加权检索、Prompt 组装、GLM-4-Flash 调用、JSON 修复与字段补缺，输出摘要/议题/决议/待办/风险，失败自动降级测试模式。
- **严格权限与人工复核**：组织者/记录人/参会人三级隔离，越权拦截并告警；提交复核 → 组织者采纳/不采纳/暂不处理 → 反馈回写给记录人。
- **待办闭环**：每条待办带稳定编号、责任人与截止时间，状态可跨版本继承，看板按会议去重统计。
- **知识库对照**：内置 4 类 12 条可维护规范，逐条输出符合情况、原文依据与复核建议，支持历史版本对比。
- **查询与导出**：会议多条件筛选、统计看板、操作审计日志、风险告警，纪要/报告支持 Word/PDF/Markdown/CSV 四种格式导出。

## 一、目录结构

```text
meeting-minutes-ai/
├── backend/
│   ├── main.py                  # FastAPI 接口入口、权限拦截、日志与静态页面托管
│   ├── database.py              # SQLite 建表、账号/会话/风险告警、CRUD、JSON 快照同步
│   ├── models.py                # Pydantic 请求模型与 AI 输出约束
│   ├── llm_service.py           # 脱敏、知识检索、Prompt、GLM 调用、json-repair、降级
│   ├── export_service.py        # Word / PDF 导出服务
│   ├── requirements.txt         # 依赖清单
│   ├── .env.example             # 环境变量示例（提交项目时保留此文件）
│   ├── .env                     # 本地密钥配置（含真实 Key，提交/分享时请排除）
│   ├── scripts/seed_demo.py     # 演示数据种子脚本
│   ├── tests/test_core.py       # 核心逻辑测试
│   └── data/
│       ├── meeting_standards.json  # 4类12条知识库，通用口径条目强制引用
│       ├── meeting_minutes.db      # 首次启动自动生成
│       └── snapshot.json           # 每次写入后自动生成
├── frontend/
│   ├── index.html               # Vue3 CDN 单页应用
│   ├── css/style.css
│   └── js/app.js
└── samples/
    ├── sample_minute.docx       # 示例导出文件
    └── sample_minute.pdf
```

## 二、环境与依赖

- Python 3.10 及以上
- 浏览器可访问 unpkg（页面通过 CDN 引入 Vue3；不依赖前端构建工具）
- 后端依赖：`fastapi`、`uvicorn[standard]`、`pydantic>=2`、`python-dotenv`、`openai`、`json-repair`、`python-docx`、`reportlab`

虚拟环境创建、依赖安装与启动的完整命令见第四节「快速启动」。

## 三、配置 AI 密钥

```bash
cd meeting-minutes-ai/backend
cp .env.example .env
```

编辑 `.env`：

```env
OPENAI_API_KEY=你的智谱APIKey
GLM_MODEL=glm-4-flash
```

- 接口地址固定为 `https://open.bigmodel.cn/api/paas/v4`，兼容 OpenAI SDK。
- `OPENAI_API_KEY` 留空、缺失或仍为占位值时，系统自动进入测试模式，使用确定性规则生成结构化建议，可用于完整流程演示。
- 测试模式与真实模式的生成结果都会写入 `ai_runs`；降级运行记录状态为 `degraded`。每条成功生成的运行记录通过 `minute_id` 绑定它产出的那一版纪要；人工复核按所复核的纪要版本回写到对应运行记录，旧库无此关联时按创建时间兜底匹配，不会串到最新版。

## 四、快速启动（从零到打开页面）

以下命令均从 `meeting-minutes-ai` 项目根目录开始执行。

**1. 进入后端目录，创建虚拟环境**

```bash
cd backend
python -m venv .venv
```

**2. 激活虚拟环境**

```bash
# Windows CMD
.venv\Scripts\activate.bat

# Windows PowerShell（若提示脚本被禁止，先执行下行）
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
.venv\Scripts\Activate.ps1

# macOS / Linux
source .venv/bin/activate
```

激活成功后命令行前面会出现 `(.venv)`。

**3. 安装依赖**

```bash
pip install -r requirements.txt
```

**4. 配置 AI 密钥（可选）**

```bash
cp .env.example .env
```

用文本编辑器打开 `.env`，填入智谱 Key：

```env
OPENAI_API_KEY=你的智谱APIKey
GLM_MODEL=glm-4-flash
```

不配置或留空也能启动，系统会自动进入**测试模式**，完整流程仍可演示。

> 提交给老师时请只提交 `.env.example`，**不要提交含真实 Key 的 `.env`**。如需演示真实模型，让老师自行填入即可。

**5. 启动服务**

```bash
uvicorn main:app --reload --host 127.0.0.1 --port 8000
```

看到 `Uvicorn running on http://127.0.0.1:8000` 即启动成功。若 8000 端口被占用，把 `--port` 改成 8030 等未占用端口即可，下面地址中的端口同步修改。

**6. 打开页面并登录**

- 系统页面：<http://127.0.0.1:8000/>
- 健康检查：<http://127.0.0.1:8000/api/health>
- 接口文档：<http://127.0.0.1:8000/docs>

在登录页输入第五节的演示账号（角落也有小字提示），例如 `organizer / Org@123456`。首次启动会自动创建 SQLite 数据库、`users` 表和 `data/snapshot.json`；如需演示数据，再执行第十节的种子脚本。

## 五、登录账号与权限

页面启动后进入登录页，角落以小字标注首次启动的演示账号（用户名 / 初始密码）：

| 用户名 | 初始密码 | 姓名 | 角色 | 权限 |
| --- | --- | --- | --- | --- |
| `organizer` | `Org@123456` | 李组织 | 组织者 | 录入本人记录、查看全部、知识库/统计/风险/账号管理、人工复核 |
| `zhangsan` | `Zhang@123456` | 张三 | 参会人 | 仅查看和修改本人录入的会议与纪要，接收组织者复核反馈 |
| `lisi` | `Li@123456` | 李四 | 参会人 | 同上 |

密码使用 PBKDF2 加盐摘要存储，不明文落库；登录成功发放 Bearer Token，**仅保存在当前页面内存中，不写入浏览器本地存储**。关闭或刷新页面后凭证即失效，必须重新登录；页面不支持点击头像直接切换账号，切换账号请先点“退出登录”再重新登录。后端不再信任 `X-User-Id` 等身份请求头，所有 `/api` 接口（除登录与健康检查）必须带 Token：

```bash
curl -X POST http://127.0.0.1:8000/api/auth/login \
  -H "Content-Type: application/json" \
  -d '{"username":"organizer","password":"Org@123456"}'
# 返回 {"token":"..."}

curl -H "Authorization: Bearer <token>" http://127.0.0.1:8000/api/meetings
```

**严格越权控制：**

- 会议记录的创建、修改、删除、发起生成、生成对照报告，只能由 `meetings.recorder_id` 对应的记录人本人执行；其他账号（包括组织者）操作会返回 403，写入 `op_logs` 的 `DENIED` 日志，并生成一条高风险告警。
- 组织者可以查看全部会议、维护知识库、查看统计、管理账号与风险告警，但不能修改他人录入的会议内容。
- 参会人只能查看和修改本人录入的会议与纪要；他人记录（即使待办里有本人姓名）也不可查看。复核信息仅记录人本人与组织者可见，组织者负责复核兜底。
- 前端非记录人记录的“查看/编辑、生成、删除”按钮会隐藏，并提示“非本人记录，只读”；页面顶部出现红色风险横幅可直达风险警报页。
- 账号管理页可新增、停用、重置密码与删除账号；禁止删除当前账号与最后一个组织者。演示账号删除后不会在重启时自动恢复。

**复核规则：只有记录人本人或组织者可以查看和修改复核。** 会议创建时把当前登录账号 ID 写入 `meetings.recorder_id`，请求体无法伪造。记录人本人复核记为 `reviewer_role = recorder`；其他组织者代复核记为 `organizer_proxy`，两者都在 `op_logs` 与纪要报告中留痕。复核意见按所复核的纪要版本回写到对应的 `ai_runs` 生成记录（`ai_run_match` 字段记录匹配方式），复核历史版本也不会关联到最新一次生成。无权账号即使直接调接口也会被拒绝，并触发风险告警。

**复核反馈闭环：** 组织者查看任意记录人提交的会议纪要后填写复核意见并提交；结论为“不采纳 / 暂不处理”时，记录人本人登录会在纪要页看到醒目的“复核反馈”卡片（含组织者意见、复核人与时间），会议列表同时出现“待你修改”标记，并可一键跳回会议原始记录进行修改，修改保存后重新生成新版本纪要即可再次提交复核。结论为“采纳”时反馈显示“复核通过，可按此版本归档”。其他参会人看不到他人记录，自然也不会收到复核反馈。

## 六、使用流程

1. 登录后可录入会议主题、类型、会议日期、地点、参会人与原始记录；记录人自动设为当前账号，不可伪造。
2. 点击“发起AI生成”：脱敏 → 知识库加权检索 → Prompt 组装 → 模型调用 → JSON 修复与校验 → 补缺字段 → 落库，纪要初始状态为“草稿”。
3. 在“纪要报告面板”查看摘要、议题、决议、待办、风险、知识库参考与逐项结论；记录人可把每条待办标记为“待确认 / 进行中 / 已完成 / 已逾期”，形成待办闭环。每条待办使用按「会议 ID + 任务文本」生成的稳定编号，重新生成纪要后同一任务跨版本保留已确认的状态，状态更新会同步到该会议所有版本；统计看板按会议只取最新一版计数，避免同一任务重复统计。
4. 记录人确认无误后点“提交复核”，状态变为“待复核”；组织者填写“采纳 / 不采纳 / 暂不处理”，状态变为“已归档”或“已反馈待修改”，并记录“记录人本人 / 组织者代复核”。复核字段独立写入，不覆盖 AI 结论与原文。
5. 若复核不通过或暂不处理，记录人本人的会议列表出现“待你修改”，报告页显示复核反馈卡片，可一键回到原始记录修改，重新生成新版本后再次提交复核。
6. 在“知识库管理”页维护判定条目；“通用判定口径”强制引用且不可删除。在报告面板点“生成对照报告”可按知识库逐条输出符合情况、依据与建议。
7. 模型失败或返回非法 JSON 时，不生成纪要内容；页面显示“分析失败，待人工处理”和原因，可直接重试。
8. 会议列表支持按关键词、会议类型、会议日期、纪要状态、工作流状态和复核状态筛选；报告页支持 Word/PDF/Markdown/CSV 导出与历史版本对比。
9. “统计看板”查看会议数、生成成功率、复核采纳率、待办完成率/逾期率、知识库符合率及状态分布。
10. “操作审计日志”按账号、动作、结果筛选，追溯登录、录入、生成、提交复核、人工复核、待办变更与越权拒绝。
11. “风险警报”处理登录失败与越权告警；“账号管理”由组织者新增、启停、重置密码与删除账号。

## 七、输入输出示例

下面是一组与演示数据一致的真实样例，展示“录入原始记录 → 生成结构化纪要”的过程。

### 7.1 输入：会议原始记录

在“会议记录管理”页录入以下字段（记录人由当前登录账号自动写入）：

| 字段 | 示例值 |
| --- | --- |
| 会议主题 | 项目双周例会 |
| 会议类型 | 项目例会 |
| 会议日期 | 2026-12-01 |
| 会议地点 | 3楼会议室A |
| 参会人 | 李组织、张三、李四 |
| 原始记录 | 讨论灰度发布范围与SLA。决议：同意本周启动灰度发布，先覆盖10%流量。待办：张三负责在12月5日前提交验证报告，李四负责跟进监控面板。风险：SLA指标待确认。联系人13812345678，邮箱zhang.san@example.com。 |

对应的接口请求：

```bash
curl -X POST http://127.0.0.1:8000/api/meetings \
  -H "Authorization: Bearer <token>" -H "Content-Type: application/json" \
  -d '{"title":"项目双周例会","meeting_type":"项目例会","meeting_date":"2026-12-01","location":"3楼会议室A","attendees":"李组织、张三、李四","raw_note":"讨论灰度发布范围与SLA。决议：同意本周启动灰度发布，先覆盖10%流量。待办：张三负责在12月5日前提交验证报告，李四负责跟进监控面板。风险：SLA指标待确认。联系人13812345678，邮箱zhang.san@example.com。"}'
# 再调用 POST /api/meetings/{id}/generate 发起 AI 生成
```

注意：手机号、邮箱在发往模型前自动打码，所以下方议题里显示的是 `138****5678`、`zh***@example.com`；未打码的原文仍保存在 SQLite 中供追溯。

### 7.2 输出：结构化纪要

在“纪要报告面板”查看生成结果（字段与 `GET /api/minutes/{id}` 返回一致）：

```json
{
  "title": "项目双周例会",
  "summary": "本次会议围绕“项目双周例会”展开，从原始记录中整理出5条要点、1条决议、1条待办；以上均为系统建议，需人工复核。",
  "topics": [
    "讨论灰度发布范围与SLA。",
    "决议：同意本周启动灰度发布，先覆盖10%流量。",
    "待办：张三负责在12月5日前提交验证报告，李四负责跟进监控面板。",
    "风险：SLA指标待确认。",
    "联系人138****5678，邮箱zh***@example.com。"
  ],
  "decisions": [
    {
      "content": "决议：同意本周启动灰度发布，先覆盖10%流量。",
      "evidence": "决议：同意本周启动灰度发布，先覆盖10%流量。"
    }
  ],
  "action_items": [
    {
      "id": "todo_255_85c6338ced",
      "task": "待办：张三负责在12月5日前提交验证报告，李四负责跟进监控面板。",
      "owner": "张三",
      "deadline": "12月5日",
      "evidence": "待办：张三负责在12月5日前提交验证报告，李四负责跟进监控面板。",
      "status": "done"
    }
  ],
  "risks": ["风险：SLA指标待确认。"],
  "need_human_review": true,
  "knowledge_base_hits": [
    {
      "id": "KB-GL-002",
      "category": "公司术语表",
      "title": "术语-灰度发布",
      "content": "灰度发布指先面向部分用户或流量开放新版本，再逐步扩大范围；相关决议应记录范围与观察指标。"
    }
  ],
  "workflow_status": "archived",
  "review_action": "adopted"
}
```

要点说明：

- 每条决议和待办都带 `evidence` 原文依据；待办带稳定编号 `id`、责任人 `owner`、截止时间 `deadline` 与状态 `status`。
- `need_human_review` 恒为 `true`；`knowledge_base_hits` 是按会议类型/术语命中的知识库条目。
- `workflow_status` 与 `review_action` 属于人工复核链路，重新生成会新增纪要版本，不覆盖旧版。

### 7.3 输出：知识库对照报告与导出文件

在报告面板点“生成对照报告”，按知识库全部 12 条逐条输出符合情况、依据片段与复核建议，例如：

```json
{
  "summary": "已完成知识库对照，结论需人工复核",
  "items": [
    {
      "title": "术语-灰度发布",
      "category": "公司术语表",
      "status": "符合",
      "evidence": "同意本周启动灰度发布，先覆盖10%流量。",
      "suggestion": "已记录灰度范围与流量比例，建议补充观察指标。"
    }
  ]
}
```

报告与纪要都可通过“导出纪要/导出报告”下载为 **Word（.docx）、PDF、Markdown 或 CSV** 四种格式；`samples/` 目录提供了导出的 Word 与 PDF 样例文件。

## 八、接口清单

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/health` | 服务与数据库健康检查 |
| POST | `/api/auth/login` | 账号密码登录，返回 Bearer Token |
| POST | `/api/auth/logout` | 注销当前会话 |
| GET | `/api/auth/me` | 查询当前登录身份 |
| GET | `/api/users` | 账号列表（仅组织者） |
| POST | `/api/users` | 新增账号（仅组织者） |
| PUT | `/api/users/{id}/active?active=true\|false` | 启用或停用账号（仅组织者） |
| POST | `/api/users/{id}/reset-password` | 重置密码并注销旧会话（仅组织者） |
| DELETE | `/api/users/{id}` | 删除账号（仅组织者，禁止删当前账号与最后组织者） |
| GET | `/api/risks` | 风险告警列表与未处理数量（仅组织者） |
| POST | `/api/risks/{id}/resolve` | 标记风险为已处理（仅组织者） |
| DELETE | `/api/risks/{id}` | 删除单条风险（仅组织者） |
| DELETE | `/api/risks?resolved_only=true` | 批量清空已处理风险（仅组织者） |
| GET | `/api/meetings` | 会议记录列表；支持 `keyword`、`meeting_type`、`meeting_date`、`minute_status`、`review_action` 筛选 |
| POST | `/api/meetings` | 新建会议记录 |
| GET | `/api/meetings/{id}` | 查询会议记录 |
| PUT | `/api/meetings/{id}` | 更新会议记录 |
| DELETE | `/api/meetings/{id}` | 删除会议记录及纪要 |
| POST | `/api/meetings/{id}/generate` | 发起生成或重新生成 |
| GET | `/api/meetings/{id}/minutes` | 查询会议最新纪要 |
| GET | `/api/meetings/{id}/minute-versions` | 查询该会议全部纪要版本 |
| GET | `/api/minutes` | 纪要列表 |
| GET | `/api/minutes/{id}` | 查询纪要报告 |
| POST | `/api/minutes/{id}/submit` | 记录人提交复核（草稿/已反馈 → 待复核） |
| POST | `/api/minutes/{id}/review` | 人工复核；仅“待复核”状态可操作 |
| PUT | `/api/minutes/{id}/todos/{todo_id}` | 更新单条待办状态（仅记录人本人） |
| GET | `/api/op-logs` | 操作审计日志；支持 `actor_id`、`action`、`result` 筛选（仅组织者） |
| GET | `/api/minutes/{id}/export?format=docx\|pdf\|md\|csv` | 导出纪要（需 Bearer Token） |
| GET | `/api/minutes/{id}/compare?with_id=` | 对比两份纪要差异 |
| GET | `/api/minutes/{id}/kb-report-versions` | 查询该纪要全部对照报告版本 |
| GET | `/api/knowledge` | 查询知识库条目 |
| POST | `/api/knowledge` | 新增知识库条目（组织者） |
| PUT | `/api/knowledge/{item_id}` | 修改知识库条目（组织者） |
| DELETE | `/api/knowledge/{item_id}` | 删除知识库条目（组织者，通用口径不可删） |
| POST | `/api/minutes/{id}/kb-report` | 按知识库生成对照报告 |
| GET | `/api/minutes/{id}/kb-report` | 查询最近一次对照报告 |
| GET | `/api/kb-reports/{id}` | 查询单份对照报告 |
| GET | `/api/kb-reports/{id}/export?format=docx\|pdf\|md\|csv` | 导出对照报告（需 Bearer Token） |
| GET | `/api/kb-reports/{id}/compare?with_id=` | 对比两份对照报告差异 |
| GET | `/api/stats` | 统计看板数据（仅组织者） |

## 九、数据与容错说明

- SQLite 是唯一真源；`database.py` 中的写事务在提交后自动把八张表（`meetings`、`minutes`、`op_logs`、`ai_runs`、`kb_reports`、`users`、`sessions`、`risk_alerts`）全量同步到 `data/snapshot.json`。
- 旧数据库缺列时，启动时通过 `ALTER TABLE ADD COLUMN` 自动补齐；新增表通过 `CREATE TABLE IF NOT EXISTS` 自动创建。
- 手机号、邮箱、证件号在发往模型和写入日志前都会打码；原始记录本身保留在 SQLite 中，便于追溯。
- 知识库检索权重固定为：会议类型 3 > 公司术语 2 > 记录词 1，取 top3，并强制注入全部“通用判定口径”条目。
- 对照报告使用知识库全部条目逐条检查，缺失条目由后端补齐；状态仅允许“符合 / 需人工复核 / 不符合”。
- `needHumanReview` 由后端无条件设为 `true`，不信任模型返回值；报告生成失败时只写 `degraded` 运行记录，不生成报告内容。
- 历史版本不覆盖旧数据：重新生成会新增纪要或报告记录，对比接口按新增、删除、修改三类返回差异。
- 导出支持 Word（.docx）、PDF、Markdown 与 CSV：Word 由 `python-docx` 生成，PDF 由 `reportlab` 内置中文字体生成，无需额外安装字体；CSV 带 UTF-8 BOM，Excel 打开不乱码。四种格式均执行纪要可见性与复核字段隔离，浏览器直接下载。
- 统计看板仅组织者可访问，数据全部来自现有表，不额外写入数据库；参会人请求返回 403 并记录 `DENIED` 日志。
- 登录失败、未授权访问与非记录人越权操作会同时写入 `op_logs`（`DENIED`）与 `risk_alerts`（`level = high`），组织者可在风险警报页集中处理。
- 账号密码使用 PBKDF2-HMAC-SHA256 加 16 字节盐值、12 万次迭代摘要；会话 Token 由 `secrets.token_urlsafe(32)` 生成，过期或账号停用/删除后立即失效。

## 十、模拟数据与测试

项目内置演示数据与测试脚本，位于 `backend/scripts/seed_demo.py` 和 `backend/tests/test_core.py`。

写入演示数据（默认测试模式，不消耗真实模型额度）：

```bash
cd backend
python scripts/seed_demo.py
```

重置并重新生成全部演示数据：

```bash
python scripts/seed_demo.py --reset
```

如需用真实 GLM 生成演示纪要（会消耗额度）：

```bash
python scripts/seed_demo.py --reset --real
```

演示数据包含 12 场会议：组织者录入 8 场，张三、李四各录入 2 场；每场都填好会议日期、地点与参会人，覆盖正常提取、决议待办混合、无责任人、模糊截止时间、手机号/邮箱/证件号脱敏等场景。14 份纪要预置了草稿、待复核、已反馈待修改、已归档四种工作流状态，待办也预置了已完成/进行中/已逾期，便于直接演示“提交复核 → 组织者反馈 → 记录人修改 → 再提交”的完整闭环。参会人录入的纪要由组织者代复核，反馈可在记录人本人账号中查看。每份纪要均生成知识库对照报告（始终使用测试模式，不消耗模型额度），并有两场会议的第二版纪要与报告可演示历史版本对比。

运行核心逻辑测试（无需额外安装 pytest）：

```bash
python -m unittest discover -s tests -v
```

测试覆盖脱敏、json-repair、知识库强制条目与增删改、对照报告字段补缺与降级分支、会议筛选、Word/PDF/Markdown/CSV 导出、版本差异计算、统计数据汇总、数据库 CRUD 与快照同步、参会人待办过滤与复核字段隔离、密码摘要与会话校验、登录失败告警、请求头伪造身份被拒、非记录人越权修改/删除/生成被拒且写入风险告警、记录人本人可修改自己的记录、账号删除与最后组织者保护，以及待办稳定编号、跨版本进度继承与状态同步、看板跨版本去重、复核按纪要版本回写 AI 记录与旧数据兜底匹配。

## 十一、常见问题

**Q：页面显示空白或 Vue 未加载？**  
A：前端通过 CDN 引入 Vue3，请确认浏览器能访问 `https://unpkg.com/vue@3/dist/vue.global.prod.js`，或把该文件下载到本地后修改 `index.html` 的脚本地址。

**Q：为什么生成结果是测试模式？**  
A：`backend/.env` 未配置有效 `OPENAI_API_KEY`。填入智谱密钥并重启服务即可切换到真实模型模式。

**Q：为什么参会人看不到某些会议？**  
A：参会人只能查看本人录入的会议与纪要，看不到他人记录（即使待办里写了本人姓名）。可用“张三 / 李四”账号验证：各自只能看到自己录入的会议；组织者能看到全部并进行复核兜底。

**Q：模型返回了带代码块的非标准 JSON 会怎样？**  
A：系统会先剥离代码块，再用 `json-repair` 修复；仍无法解析时进入降级分支，不生成纪要内容。

**Q：重新生成会覆盖人工复核结果吗？**  
A：不会。重新生成会新增一条纪要记录；历史纪要仍保留，人工复核字段只更新被复核的那条纪要。

**Q：修改知识库后，已有纪要的对照报告会自动更新吗？**  
A：不会。知识库改动影响后续生成；已有报告可在纪要报告面板点击“重新生成”按最新知识库重做对照。

**Q：为什么“通用判定口径”条目不能删除？**  
A：这三条是强制引用项，每次生成和对照都会注入。可以编辑内容，但删除会被后端拦截并返回 400。

**Q：删除演示账号后重启会不会恢复？**  
A：不会。演示账号只在 `users` 表完全为空时初始化一次；删除后可通过“账号管理”新建任意账号。

**Q：忘记密码怎么办？**  
A：用任一组织者账号登录后，在“账号管理”中点击“重置密码”；重置会同时注销该账号的所有旧会话。

**Q：怎么切换账号？关闭页面后还需要登录吗？**  
A：需要。登录凭证只保留在当前页面内存中，关闭或刷新页面后自动失效，再次打开会先看到登录页。页面顶部没有头像切换账号入口，切换账号必须先点“退出登录”，再用另一个账号登录。

**Q：为什么组织者不能修改别人录入的会议？**  
A：为防止非记录人误改，记录内容的修改、删除与重新生成都严格绑定 `recorder_id`。组织者仍可查看全部内容、复核、管理知识库与账号；确需修改时请使用记录人本人账号。

**Q：启动时提示端口被占用怎么办？**  
A：把启动命令里的 `--port 8000` 换成未占用的端口，例如 `--port 8030`，然后访问 `http://127.0.0.1:8030/`。

**Q：Windows PowerShell 激活虚拟环境提示“禁止运行脚本”？**  
A：先执行 `Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass`，再执行 `.venv\Scripts\Activate.ps1`；或改用 CMD 执行 `.venv\Scripts\activate.bat`。

**Q：把项目发给老师后，演示数据还在吗？**  
A：在。只要保留 `backend/data/meeting_minutes.db`（SQLite 真源）和 `backend/data/snapshot.json`（JSON 快照），老师启动后即可看到全部 12 场会议、14 份纪要及复核/待办状态。数据不在代码里，若误删数据库文件，可通过 `python scripts/seed_demo.py --reset` 重新生成。提交前请**删除含真实智谱 Key 的 `backend/.env`**，只保留 `.env.example`。
