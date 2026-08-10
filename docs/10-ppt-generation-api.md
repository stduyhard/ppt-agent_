# PPT 生成 API 与调用链追踪

本文档描述当前代码已经实现的 PPT 生成 HTTP API、阶段闸门、内部调用链，以及实时/事后追踪生成数据变化的方法。

## 1. 基本约定

| 项目 | 值 |
|---|---|
| 默认服务地址 | `http://127.0.0.1:8000` |
| API 前缀 | `/api/v1` |
| OpenAPI UI | `/docs` |
| OpenAPI JSON | `/openapi.json` |
| 认证 | 当前未配置认证依赖 |
| JSON Content-Type | `application/json` |
| 后台任务 | 默认在线程中异步执行；设置 `RUN_JOBS_INLINE=true` 后同步执行 |
| 实时追踪 | SSE：`GET /projects/{project_id}/events/stream` |
| 历史追踪 | JSON：`GET /projects/{project_id}/events` |

项目创建、需求确认和页面生成动作会触发后台任务。页面动作立即返回 `queued` 与 `agent_run_id`，调用方应通过 SSE 或历史事件 API 跟踪结果，不能把 HTTP 202/200 等同于生成完成。

## 2. 端到端状态机

当前实现不是“一个 POST 自动生成整份 PPT”，而是显式阶段闸门：

```mermaid
flowchart LR
    A["POST /projects<br/>创建项目"] --> B["初始化研究<br/>RequirementForm"]
    B --> C["POST /requirements/confirm"]
    C --> D["生成 OutlineVersion<br/>创建 ProjectPage"]
    D --> E["逐页 Search"]
    E --> F["逐页 Summary"]
    F --> G["逐页 Draft SVG"]
    G --> H["逐页 Design SVG"]
    H --> I["POST /exports<br/>生成 PPTX"]
    I --> J["GET /download"]
```

导出 PPTX 的硬前置条件是：项目中的每一页都满足 `design_status == "ready"`，且当前 `DesignVersion.design_svg_markup` 非空。否则导出返回 `422`，并在同一 `agent_run_id` 下记录 failed trace。

## 3. 核心 API

### 3.1 创建项目

`POST /api/v1/projects`

请求：

```json
{
  "title": "2024 年人工智能发展趋势",
  "request_text": "生成一份关于 2024 年人工智能发展趋势的报告"
}
```

`request_text` 至少 3 个字符；`title` 可省略，由模型生成。接口创建 `Project`、`RequirementForm` 和初始消息，随后调度初始化研究任务。响应是项目快照，后台任务进度通过项目事件获取。

### 3.2 获取与确认需求

| 方法与路径 | 用途 |
|---|---|
| `GET /projects/{project_id}/requirements/form` | 获取需求单、固定项、AI 问题和初始化资料状态 |
| `POST /projects/{project_id}/requirements/answers:batch` | 批量提交答案 |
| `PATCH /projects/{project_id}/requirements/answers/{question_code}` | 修改单个答案 |
| `POST /projects/{project_id}/requirements/confirm` | 确认需求并异步生成大纲 |
| `POST /projects/{project_id}/assets/backgrounds` | 上传背景图，使用 multipart 字段 `file` |

批量答案请求：

```json
{
  "answers": [
    {"question_code": "page_count_target", "value": 10},
    {"question_code": "style_preset", "value": "business"}
  ]
}
```

确认请求：

```json
{"note_md": "按当前需求生成大纲"}
```

需求确认后，`Project.current_stage` 进入 `outline`；后台大纲任务创建 `OutlineVersion`、`ProjectPage` 和每页首个 `PageBriefVersion`，成功后阶段切换为 `search`。

### 3.3 获取与编辑大纲

| 方法与路径 | 用途 |
|---|---|
| `GET /projects/{project_id}/outline` | 获取当前大纲版本 |
| `PATCH /projects/{project_id}/outline/storyboard` | 修改章节与内容页结构 |
| `GET /projects/{project_id}/pages` | 获取页面及各阶段状态 |
| `PATCH /projects/{project_id}/pages/{page_id}/outline` | 修改单页标题、要点和章节 |

单页大纲请求：

```json
{
  "title": "行业现状",
  "content_outline": ["市场规模", "主要玩家", "关键趋势"],
  "section_title": "现状分析"
}
```

### 3.4 逐页生成

所有生成动作都返回：

```json
{
  "status": "queued",
  "agent_run_id": "9e9f2a7b-..."
}
```

| 阶段 | 方法与路径 | 请求体 | 主要产物 |
|---|---|---|---|
| 搜索词 | `POST /projects/{project_id}/pages/{page_id}/search-queries:generate` | 无 | `page_search_queries_json` |
| 搜索 | `POST /projects/{project_id}/pages/{page_id}/search:run` | 见下方 | 页资料池、`page_corpus_digest_json` |
| 摘要 | `POST /projects/{project_id}/pages/{page_id}/summary:generate` | 无 | `ResearchSession`、summary、citations |
| 初稿 | `POST /projects/{project_id}/pages/{page_id}/draft:generate` | 无 | `DraftVersion.draft_svg_markup` |
| 设计 | `POST /projects/{project_id}/pages/{page_id}/design:generate` | 无 | `DesignVersion.design_svg_markup` |

搜索请求：

```json
{
  "action_type": "page_search_run",
  "replace_existing": true
}
```

`action_type` 可用 `page_search_run` 或 `page_search_refresh`。查询当前产物：

| 方法与路径 | 返回 |
|---|---|
| `GET /projects/{project_id}/pages/{page_id}` | 页面状态、查询、资料、summary 和当前版本 ID |
| `GET /projects/{project_id}/pages/{page_id}/draft` | 当前 `DraftVersion`，包含 SVG |
| `GET /projects/{project_id}/pages/{page_id}/design` | 当前 `DesignVersion`，包含 SVG、风格和背景 |

### 3.5 批量生成

`POST /api/v1/projects/{project_id}/actions/batch`

```json
{"action_type": "project_batch_design"}
```

可用动作：

- `project_batch_search`
- `project_batch_summary`
- `project_batch_draft`
- `project_batch_design`

批量任务返回 `queued + agent_run_id`。每个实际处理的页面都会产生带 `page_id` 和 `changes.before/after` 的 `workspace.data.updated` 事件；不满足前置条件的页面被计入 `skipped`。

### 3.6 导出与下载

`POST /api/v1/projects/{project_id}/exports`

```json
{"export_format": "pptx"}
```

当前支持 `pptx` 和 `zip`。导出是同步调用，成功响应示例：

```json
{
  "export_id": "75d9f45c-...",
  "project_id": "e8e95e4e-...",
  "export_format": "pptx",
  "status": "completed",
  "file_path": "backend/data/exports/e8e95e4e-....pptx",
  "created_at": "2026-08-10T03:00:00+00:00",
  "updated_at": "2026-08-10T03:00:00+00:00",
  "agent_run_id": "f62ba31a-..."
}
```

`agent_run_id` 用于查询这次导出的完整 trace。后续接口：

| 方法与路径 | 用途 |
|---|---|
| `GET /projects/{project_id}/exports/{export_id}` | 查询导出记录 |
| `GET /projects/{project_id}/exports/{export_id}/download` | 下载文件 |

## 4. 调用链

| 顺序 | 边界/函数 | 输入 | 数据变化或副作用 |
|---:|---|---|---|
| 1 | FastAPI `create_project` → `PptAgentService.create_project` | title、request_text | 新建 Project、RequirementForm、消息 |
| 2 | `dispatcher.dispatch(run_bootstrap_job)` | project_id | 后台线程边界 |
| 3 | `run_bootstrap_flow` | 项目需求 | 查询计划、搜索结果、初始化语料、补充问题 |
| 4 | `confirm_requirements` → `run_outline_job` | 答案、note | 阶段设为 outline，调度大纲任务 |
| 5 | `run_outline_flow` → `GenerationService.generate_outline` | 需求、证据、页数、风格 | OutlineVersion、ProjectPage、PageBriefVersion，阶段变为 search |
| 6 | 页面 action API → `queue_page_action` → `run_page_action_job` | project_id、page_id、action_type | 返回 agent_run_id，后台线程执行 |
| 7 | `_run_page_summary` | brief、页资料池 | ResearchSession、summary、citations；旧 draft/design 变 stale |
| 8 | `_run_page_draft` → `generate_draft_svg` | brief、summary、sources | 新 DraftVersion，更新 current_draft_version_id |
| 9 | `_run_page_design` → `generate_design_svg` | draft SVG、style_preset、背景 | 新 DesignVersion，更新 current_design_version_id |
| 10 | `create_export` → `_build_export_pptx` | 所有 ready DesignVersion | 每个 SVG 作为一页写入 PPTX，创建 ExportJob |
| 11 | `download_export` | export_id | `FileResponse` 返回文件 |

模型边界是同步的 OpenAI-compatible HTTP 调用；因为页面工作运行在后台线程中，HTTP 入队接口不会等待模型完成。PPTX 导出不调用模型，直接由 `python-pptx` 把已完成的 SVG 设计稿逐页嵌入。

## 5. 数据变化

### 5.1 关键实体转换

| 阶段 | 读取 | 新建/更新 |
|---|---|---|
| 创建 | 请求 JSON | `Project(request_text, current_stage=init)`、`RequirementForm` |
| 大纲 | Project + RequirementForm + 项目证据 | `OutlineVersion.outline_json`、ProjectPage、PageBriefVersion |
| Summary | PageBriefVersion + 页资料池 | `ResearchSession.summary_md`、`ProjectPage.page_summary_md/citations` |
| Draft | brief + summary + selected_sources | `DraftVersion.draft_svg_markup`、`current_draft_version_id` |
| Design | draft SVG + style + background | `DesignVersion.design_svg_markup`、`current_design_version_id` |
| Export | 按顺序排列的 ready DesignVersion | `.pptx` 文件、`ExportJob(status=completed, file_path)` |

### 5.2 Trace 快照字段

页面的 `workspace.data.updated.payload.changes` 使用固定的紧凑快照：

```json
{
  "before": {
    "summary_status": "ready",
    "draft_status": "empty",
    "design_status": "empty",
    "summary_length": 1180,
    "draft_version_id": null,
    "draft_svg_length": 0
  },
  "after": {
    "summary_status": "ready",
    "draft_status": "ready",
    "design_status": "empty",
    "summary_length": 1180,
    "draft_version_id": "c70280f0-...",
    "draft_svg_length": 8452
  }
}
```

完整快照还包括 search/design 状态、搜索词/结果数量、citation 数量、research/draft/design 版本 ID、SVG 长度和 staleness 标记。事件不会复制 summary 正文、SVG 正文、模型 prompt 或 API key，避免事件表膨胀与敏感数据扩散。

导出的 change.after 包含 `export_id`、格式、状态、页数和文件大小；不记录文件内容。

## 6. 调用链追踪 API

### 6.1 实时 SSE

`GET /api/v1/projects/{project_id}/events/stream`

```bash
curl -N \
  -H "Accept: text/event-stream" \
  -H "Last-Event-ID: 0" \
  "http://127.0.0.1:8000/api/v1/projects/$PROJECT_ID/events/stream"
```

断线重连时把最后收到的 `stream_id` 放入 `Last-Event-ID`，服务会从该位置之后回放。事件按 `stream_id` 升序输出。

### 6.2 历史 JSON

`GET /api/v1/projects/{project_id}/events`

查询参数：

| 参数 | 默认值 | 说明 |
|---|---:|---|
| `after` | `0` | 只返回 `stream_id > after` 的事件 |
| `limit` | `200` | 1–1000 |
| `agent_run_id` | 空 | 只看一次页面动作/批量动作/导出 |
| `event_type` | 空 | 只看一种事件 |

```bash
curl "http://127.0.0.1:8000/api/v1/projects/$PROJECT_ID/events?agent_run_id=$RUN_ID&limit=1000"
```

响应：

```json
{
  "items": [
    {
      "stream_id": 41,
      "event_id": "f30d2b0c-...",
      "event_type": "workspace.data.updated",
      "project_id": "e8e95e4e-...",
      "stage": "draft",
      "scope_type": "page",
      "target_page_id": "a94624cd-...",
      "agent_run_id": "9e9f2a7b-...",
      "payload": {
        "entity": "page",
        "page_id": "a94624cd-...",
        "update_kind": "draft",
        "changes": {"before": {}, "after": {}}
      },
      "created_at": "2026-08-10T03:00:00+00:00"
    }
  ],
  "next_after": 41
}
```

下一页查询使用响应的 `next_after`。核心事件顺序通常是：

```text
agent.run.started
router.decision
action.step.started
action.step.progress          # 可能出现 0..N 次
workspace.data.updated        # 关键数据快照
action.step.completed|failed
agent.message                 # 页面/批量任务通常存在
agent.run.completed           # payload.status 为 completed/failed
```

## 7. 最小联调流程

以下示例省略从响应中提取 ID 的命令，调用方应保存 `project_id`、`page_id`、每次动作的 `agent_run_id` 和 `export_id`。

```bash
BASE=http://127.0.0.1:8000/api/v1

# 1. 创建项目
curl -X POST "$BASE/projects" \
  -H "Content-Type: application/json" \
  -d '{"title":"AI 趋势","request_text":"生成一份关于人工智能趋势的报告"}'

# 2. 开始实时追踪（另一个终端）
curl -N "$BASE/projects/$PROJECT_ID/events/stream"

# 3. 提交并确认需求；等待 outline 任务完成
curl -X POST "$BASE/projects/$PROJECT_ID/requirements/answers:batch" \
  -H "Content-Type: application/json" \
  -d '{"answers":[{"question_code":"page_count_target","value":10},{"question_code":"style_preset","value":"business"}]}'
curl -X POST "$BASE/projects/$PROJECT_ID/requirements/confirm" \
  -H "Content-Type: application/json" -d '{}'

# 4. 对内容页依次执行 search → summary → draft → design
curl -X POST "$BASE/projects/$PROJECT_ID/pages/$PAGE_ID/search-queries:generate"
curl -X POST "$BASE/projects/$PROJECT_ID/pages/$PAGE_ID/search:run" \
  -H "Content-Type: application/json" \
  -d '{"action_type":"page_search_run","replace_existing":true}'
curl -X POST "$BASE/projects/$PROJECT_ID/pages/$PAGE_ID/summary:generate"
curl -X POST "$BASE/projects/$PROJECT_ID/pages/$PAGE_ID/draft:generate"
curl -X POST "$BASE/projects/$PROJECT_ID/pages/$PAGE_ID/design:generate"

# 5. 所有页面 design_status=ready 后导出
curl -X POST "$BASE/projects/$PROJECT_ID/exports" \
  -H "Content-Type: application/json" \
  -d '{"export_format":"pptx"}'

# 6. 用导出响应的 agent_run_id 回放本次导出，再下载
curl "$BASE/projects/$PROJECT_ID/events?agent_run_id=$RUN_ID"
curl -OJ "$BASE/projects/$PROJECT_ID/exports/$EXPORT_ID/download"
```

每个异步动作必须等待对应 `agent.run.completed`，并检查 `payload.status`，再进入下一阶段；否则会因前置产物未完成而失败。

## 8. 错误语义

| HTTP 状态 | 场景 |
|---:|---|
| `400` | 不支持的导出格式等业务参数错误 |
| `404` | project/page/export 或当前 draft/design 不存在 |
| `422` | Pydantic 请求校验失败，或仍有页面设计稿未 ready 导致 PPTX 无法导出 |
| `200 + queued` | 页面/批量动作已入队，不代表生成成功 |

后台动作失败不会改变入队响应；失败会写入 `action.step.failed` 与 `agent.run.completed {"status":"failed"}`。调用方必须消费 trace 或重新查询页面状态。
