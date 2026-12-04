# API 设计草案
前缀 `/api/v1`，JSON；分页 page/page_size（设置上限）；错误包含 code、message、request_id；适当 401/403/404/409/422/429；敏感字段不返回；所有业务请求在后端检查 team/project/object 权限。采用幂等键防止重复创建执行任务。具体 OpenAPI 由 FastAPI 实现生成并验证。

| 路径或资源 | 核心操作 |
|---|---|
| /auth/register, /auth/login, /auth/refresh, /auth/logout, /me | 注册审核、登录会话、资料 |
| /teams, /teams/{id}/members | 团队成员与角色 |
| /projects, /projects/{id}/modules, /versions, /environments | 项目、模块、版本、环境 |
| /requirements, /requirements/{id}/versions | 需求、版本及用例关联 |
| /cases, /cases/{id}/versions, /cases/{id}/review | 用例与评审；导入导出 |
| /plans, /plans/{id}/cases, /plans/{id}/assignments | 计划与分配 |
| /runs, /runs/{id}/steps, /runs/{id}/complete, /runs/{id}/rerun | 逐步执行、完成、重新执行 |
| /runs/{id}/defects | 从失败执行生成关联缺陷草稿 |
| /defects, /defects/{id}/transition, /defects/{id}/comments, /defects/{id}/regression | 缺陷及受控流转、回归 |
| /api-tests/collections, /api-tests/requests, /api-tests/import, /api-tests/send | 接口管理、调试 |
| /performance/tasks, /ui/scenarios, /mobile/apps, /mobile/devices, /database/sources | 专项测试配置 |
| /scenarios, /tasks, /tasks/{id}/cancel, /tasks/{id}/logs | 编排、任务、取消和日志 |
| /ai/models, /ai/models/{id}/test, /ai/generate, /ai/diagnose | 模型配置、连接、AI 草稿及诊断 |
| /reports, /reports/{id}/export | 统计、报告导出 |
| /attachments | 授权上传及下载 |
| /admin/users, /admin/teams, /admin/roles, /admin/permissions | 管理员资源 |
| /admin/models, /admin/prompts, /admin/usage, /admin/tasks, /admin/nodes, /admin/settings, /admin/audit, /admin/health | 管理配置、模型、任务、监控及审计 |

建议设计：CRUD 用 GET/POST/PATCH/DELETE（删除可语义归档），状态变更使用专门 action 校验；SSE/WebSocket 日志订阅检查任务归属。文件上传限制及扫描/校验。API Key 更新只接收写入值，不回显；模型连接测试及 URL 访问先过授权和网络策略。任务创建返回 202/task_id，查询执行结果及证据；取消采用幂等请求。细化契约、请求示例和错误码后实现契约测试。


## 阶段 1 API 契约草案（2026-11-29）

路径前缀为 `/api/v1`。页面使用服务端会话，取消上方历史草案中的阶段 1 JWT 刷新依赖。前后端在阶段 1 实测前共同核对以下输入输出。

| 方法与路径 | 成功和边界 |
| --- | --- |
| GET `/health/live`、`/health/ready` | 进程存活 200。就绪检查数据库和迁移状态，失败返回 503 及请求标识，隐藏连接细节 |
| POST `/auth/register` | 接收用户名、邮箱、密码。写入真实 MySQL，返回普通账号公开字段 201。重复 409、格式有误 422 |
| POST `/auth/login` | 核对密码与状态，建立会话及 HttpOnly Cookie，返回账号概要 200。失败 401，限流 429 |
| POST `/auth/logout` | 撤销会话并清除 Cookie。幂等返回 204 |
| GET `/me` | 返回当前账号公开字段及角色，过期/撤销会话返回 401 |
| GET `/dashboard/summary` | 返回有来源的统计和各模块可用性。尚未实现的数据标为不可用，前端据此展示空状态 |
| GET `/admin/overview` | 已认证系统管理员可读真实基础计数和服务状态，普通账号 403 |

其余业务路由随各阶段开放。管理员入口和接口均验证已登录角色。错误沿用 `code`、`message`、`request_id`，窗口内可见的未上线页面由前端路由提供。

## 阶段 1 实施契约（2026-11-29）

公开账号字段为 `id`、`username`、`email`、`roles`、`created_at`。注册提交 `username`、`email`、`password` 并返回公开账号字段。登录提交 `identifier` 和 `password`，`identifier` 可用用户名或邮箱。登录和 `GET /me` 在同一响应对象另带 `csrf_token`，供已登录客户端提交状态变更时使用。

- `POST /auth/register` 和 `POST /auth/login` 校验 `Origin`。有活动会话时，`POST /auth/logout` 还要求 `X-CSRF-Token`。退出后旧会话失效，重复退出返回 204。
- `GET /dashboard/summary` 返回 `modules` 对象，阶段 1 的 `projects`、`cases`、`plans`、`runs`、`defects`、`reports` 均标为 `unavailable`。前端据此呈现空态。
- `GET /admin/overview` 返回 `users`、`administrators`、`active_sessions`、`database`。统计由专用 MySQL 读取，未认证返回 401，普通成员返回 403。
- `GET /health/live` 验证 API 可响应。`GET /health/ready` 同时验证数据库连接和 Alembic 版本。

阶段 1 用户名为 3–32 个英文字母、数字、下划线、句点或连字符，首字符为英文字母或数字。用户名和邮箱以小写保存。注册密码为 12–128 个字符。`LOGIN_RATE_LIMITED` 返回 429 和 `Retry-After`。正常的就绪响应带 `status: ready`、`database: ready` 及 `revision: 0001_phase1`。

## 阶段 2 · 用户列表

`GET /api/v1/admin/users` 仅供已登录管理员调用。`page` 默认 1，范围 1–1,000,000。`page_size` 默认 20，上限 100。可选 `q` 最长 254 字符，按用户名或邮箱做不区分大小写的字面子串查找。

响应包含 `items`、`total`、`page`、`page_size`。结果按账号 ID 降序，每项返回 `id`、`username`、`email`、`roles`、`created_at`、`status`。未登录返回 401，普通用户返回 403，参数越界返回 422。

## 阶段 2 · 新建用户和密码重置

- `POST /api/v1/admin/users` 接收 `username`、`email`、`password`，创建普通成员并返回用户列表字段及 201。用户名或邮箱重复返回 409。
- `POST /api/v1/admin/users/{user_id}/reset-password` 接收 `password`。成功返回 204，立即撤销该成员所有会话。账号不存在返回 404，目标并非普通成员或新密码与当前密码相同返回 409。

这两个操作都要求管理员会话、允许的 `Origin` 和当前会话的 `X-CSRF-Token`。密码为 12–128 个字符，写入时使用 Argon2id。

## 接口测试 · 单请求调试

允许已登录用户通过 `GET /api/v1/api-tests/targets` 获取本机演示目标。测试环境返回 `local-demo`，体验环境默认返回空列表。

`POST /api/v1/api-tests/run` 要求已登录、来源通过校验且携带 `X-CSRF-Token`。请求包括目标、方法、路径，可选参数、请求头、JSON 请求体和断言。测试目标只开放 `GET /items/{id}` 与 `POST /items`。结构校验异常返回 422。响应包含 `status`、`status_code`、`duration_ms`、`content_type`、`body`、`body_truncated`、`error` 和 `assertions`。`completed` 表示未配置断言且收到了响应，`passed` 或 `failed` 对应断言结果，`error` 表示传输失败。

## 个人接口工作区

以下路径使用 `/api/v1/api-tests` 前缀。资源按账号归属校验，跨账号的对象 ID 返回 404。修改与运行请求需要同源和会话 CSRF。原 `/targets`、`/run` 继续提供早期的演示调试契约。

| 路径 | 当前契约 |
| --- | --- |
| `GET /workspace`、`GET /library` | 个人接口、业务流程和最新记录。目标、项目、模块、变量数量、环境和数据集摘要由 `library` 返回 |
| `POST /collections`、`/folders`、`/environments`、`/datasets` | 新建对应资源。带 ID 支持 `PUT`、`DELETE`，数据集还可 `GET` 行数据 |
| `PUT /variables` | 保存工作区变量。环境变量随环境维护。已存敏感变量在保持原名时省略 `value` 即保留 |
| `POST /datasets/parse` | 解析 CSV 或 JSON 数组，返回预览行，格式错误返回 422 |
| `POST /import` | 提交 `format`、`text`，预览浏览器请求、cURL、Swagger/OpenAPI JSON 或 Postman 集合。`headers` 和 `body` 分别解析请求头片段和 JSON 请求体片段。导入阶段只解析文本 |
| `POST /ai-drafts` | 提交 `model_config_id`、`request`、`evidence`、`share_metadata: true` 及可选 `objective`。返回 `summary`、`notes`、`drafts`，草稿包含字段变更及鉴权处理标记 |
| `POST /cases`、`/cases/adopt`、`/scenarios` | 保存请求或最多 30 步的业务流程。`adopt` 接收最多 24 个已审核用例，按项目、模块、流程、名称和请求去重 |
| `POST /debug`、`/cases/{id}/run`、`/scenarios/{id}/run` | 执行当前请求或已保存配置。可提交 `environment_id`、`timeout_ms` 及非敏感 `variables`。`/debug` 也支持 `public_read: true` 以发送单次匿名公开 HTTP/HTTPS 请求。返回 `RunRecord` |
| `GET /runs?before={id}` | 按 ID 倒序分页，每页最多 30 条 |
| `GET/POST /jobs`、`GET /jobs/{id}` | 创建返回 202。可选项目、接口列表或业务流程，可配置数据集、环境、总时限和失败策略。详情按 `offset` 分页 |
| `POST /jobs/{id}/cancel`、`GET /jobs/{id}/report` | 取消剩余步骤。完整 JSON 报告包含真实结果和行号 |
| `GET/POST /bug-drafts`、`DELETE /bug-drafts/{id}` | 从已收到 HTTP 响应的失败步骤保存草稿证据。批量结果需同时提供行号与步骤号 |
| `POST /exports/pytest` | 选择 `case_id` 或 `collection_id`，获得调用本机平台执行器的 Python 脚本 |

已授权请求支持路径占位符、查询、请求头、JSON、表单和原文。请求的 `extract` 支持 JSON 字段和响应头，场景还可追加提取规则。场景的 `failure_policy` 默认 `stop`，可选 `continue`。响应证据记录实际状态、字节数、耗时、断言、脱敏请求、响应头、脱敏响应体和变量来源。

链路步骤以 `case_id` 引用已保存请求，可使用 `extraction_rules` 配置来源、字段、变量名和敏感标记。之前保存的 `extract` 和 `extract_headers` 映射继续有效。

完整 URL 在请求结构中拆为可选的 `origin`、`path` 和 `query`。`origin` 包含 HTTP(S) 协议、域名或 IPv4 与可选端口。授权执行时，`origin` 须与目标地址相符。开启 `public_read` 的单次调试按地址的原协议发送 GET 或 HEAD，请求使用默认端口和公网 IPv4，不引用环境凭证与变量。

### 项目树、变量池与流程

| 接口 | 契约 |
| --- | --- |
| `POST /tree/move`、`POST /tree/copy` | 接收 `kind`、`id`、`destination`，可带原流程步骤与排序落点。跨作用域缺变量或需要重选数据集时先返回提示，用户确认后以 `confirm_missing` 重试 |
| `POST /tree/flow-import` | 接收流程及接口 ID，复制接口配置到目标流程，返回更新后的有序步骤 |
| `GET /pools` | 用 `scope_type`、`scope_id` 读取分类、本层变量及生效变量。可用 `inherited=false` 只读取本层 |
| `POST /pools`、`PUT/DELETE /pools/{id}`、`POST /pools/categories` | 管理固定值、随机规则、受限 Python、AI 规则与分类 |
| `POST /pools/preview`、`POST /ai-var-rules` | 预览定义或生成最多三组 AI 规则样例，确认采纳后用变量池接口保存 |
| `POST /ai-test-points`、`POST /ai-test-cases` | 先从文档或需求拆解测试点，再按用户选择改写基准请求。草稿返回真实字段变更，采纳走 `/cases/adopt` |
| `GET /jobs/{id}?live=true`、`POST /jobs/{id}/rows/{row}/rerun` | 查询本人短时有效的明文提取值，或按原任务计划重跑指定轮次 |

项目和模块沿用接口里的 `collection_id`、`folder_id`。业务流程使用 `scenario_id`，流程内接口额外记录 `flow_id`。流程步骤接受 `enabled` 和 `wait_ms`。循环接受 `repeat`、`dataset_id` 和 `read_mode`。请求支持 `pre_script`、启停的请求参数和请求头、Raw JSON 及 JSONPath、正则和响应头提取。

单次调试的 `live_extractions` 和本人有时限的任务调试详情可返回用户标为明文的结果。运行历史、报告与 Bug 证据使用脱敏版本。Bug 草稿可保存严重程度与建议处理人。

## 个人 AI 模型配置

`GET`、`POST /api/v1/ai/model-configs` 查询或新增配置，`PATCH`、`DELETE /api/v1/ai/model-configs/{id}` 修改或删除。`POST /api/v1/ai/model-configs/{id}/verify` 执行用户触发的官方模型目录校验。新增提交 `name`、`provider`、`model_id`、`api_key`。已有配置可修改名称、模型 ID 和密钥。响应通过 `has_key` 显示密钥是否已配置，并记录最近验证结果。写入、执行、验证和导入要求登录、允许来源和会话 CSRF。

## 项目业务数据库

以下路径使用前缀 `/api/v1/api-tests/projects/{collection_id}/databases`。项目及连接均校验当前用户归属。写入、测试连接、执行 SQL 和导入知识库文档要求已允许的来源及 CSRF。

| 方法与子路径 | 用途 |
| --- | --- |
| `GET` 根路径 | 列出当前项目的连接及 `has_password` |
| `POST` 根路径 | 保存 `name`、`host`、`port`、`database_name`、`username`、`password`、`description` |
| `PUT /{db_id}` | 修改连接，省略密码或留空时保留原密码 |
| `DELETE /{db_id}` | 删除连接配置 |
| `POST /test` | 测试表单或已存的 `db_id`，新连接表单省略库名时仅验证服务器登录，成功返回 `connected` 与 `version` |
| `GET /{db_id}/tables` | 返回当前库可见的表名与字段概览 |
| `GET /{db_id}/tables/data` | 按 `table`、`page`、`page_size`、`column`、`keyword` 查看单表分页数据 |
| `POST /{db_id}/query` | 提交 `sql` 与 `read_only`，默认只读 |
| `POST /{db_id}/sql-runs` | 提交原生 `sql` 与 `mode`（`script`、`selection`、`ai`），返回顺序结果集、执行消息和快照 ID |
| `GET /{db_id}/sql-runs` | 列出当前连接最近 20 次的时间、状态、模式、结果数量和耗时 |
| `GET /{db_id}/sql-runs/{run_id}` | 读取保存的语句与结果快照 |
| `GET /{db_id}/knowledge` | 返回当前连接和目标库的 `scope_key`、`revision`、`table_notes`、`relations` |
| `PUT /{db_id}/knowledge` | 提交上述完整文档并返回新版本。目标库或版本变化时返回 409 `PROJECT_DB_KNOWLEDGE_CHANGED` |
| `GET /{db_id}/knowledge/schema` | 实时读取当前库的 `mysql_version`、含注释与字段概览的 `tables`，以及 `foreign_keys` |
| `POST /{db_id}/knowledge/import/source` | 验证 `scope_key`，接收 `docx_base64` 或 `text`，返回脱敏并按正文切分的 `sections` |
| `POST /{db_id}/knowledge/import/preview` | 提交 `scope_key`、`model_config_id` 和单个 `section`，返回 `table_notes`、带 `source` 与 `evidence` 的 `relations` 及 `unmatched` |
| `POST /{db_id}/ai-sql` | 提交 `model_config_id`、`description` 和可选 `table`，返回 `sql`、`summary`、参考结构 `context` |

单条查询接口响应包含 `columns`、`rows`、`row_count`、`truncated`、`affected_rows`、`duration_ms`。原生执行返回 `results` 和 `messages`，状态为 `finished`、`error` 或 `incomplete`。查询输出达到 200 行或响应大小上限时标记截断，SQL 错误保留已经收到的前序结果。

`table_notes` 包含表名、业务说明、别名和字段说明，每个字段可填写含义、单位及枚举或取值规则。`relations` 保存来源与目标表、字段映射、关联类型和说明，支持多个字段映射。生成草稿时返回的 `context` 包含实际发送的 `tables`、`relations`，当前库可见表总数 `total_tables`，以及是否按输入预算精简结构的 `limited`。关系来源由 `source` 标明，值为 `manual` 或 `foreign_key`。

导入预览校验实时表名及连接字段，使用 `document` 或 `foreign_key` 标明关系来源。`evidence` 是可在文档分段中核对的原文。用户选取草稿后通过原知识库 `PUT` 保存，提交前从关系条目去除预览属性 `source` 与 `evidence`。

导入正文最多 300,000 字符，`section` 最多 3,000 字符。导入预览与 SQL 草稿的模型等待时间分别为 300 秒与 240 秒。导入模型的结构输入包含最多 300 个 `all_table_names`，以便匹配当前段落中只出现业务名称的表。

数据库连接或响应超时返回 HTTP 504 与 `PROJECT_DB_TIMEOUT`，提示中区分发生阶段。单次工作台 HTTP 请求的 `timeout_ms` 默认 30000 毫秒，可设为 250 至 120000 毫秒。批量任务默认总时限为 300 秒。
