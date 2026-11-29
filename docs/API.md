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
