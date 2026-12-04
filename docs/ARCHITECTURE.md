# 技术架构（建议，待环境核验）
- 用户端与管理端：Vue 3、TypeScript、Vite、Element Plus、Pinia、Vue Router、Axios、ECharts、Vue Flow；独立入口，共享 UI/类型的方式可由实际代码决定。
- API：FastAPI、Pydantic、SQLAlchemy、Alembic、MySQL 8，JWT/会话、RBAC、SSE/WebSocket。优先 Python 3.10 兼容版本，必要时明确升级建议。避免 Java/Python 两套业务后端。
- 任务：MySQL 持久队列 + 独立 Worker，APScheduler 仅负责任务触发；避免多实例重复触发。后续 Linux/Redis/Celery 或分布式调度可选，Windows 先行。
- 业务模块：auth、team、project、requirement、case、plan、execution、defect、report、ai、admin、audit。API→服务→仓储→数据库；任务执行层与 API 解耦。
- 数据存储：MySQL 持久化业务/任务；受限附件存储路径，后续 S3/MinIO；文件元数据、归属、校验、生命周期。
- AI：供应商适配器、模型注册表、能力协商、路由、结构校验、脱敏、审计、额度；所有调用由服务端发起。
- 引擎：统一 TaskSpec / RunResult / StepResult / ArtifactRef；API、JMeter、Playwright、Appium、SQL 适配器。引擎独立进程；严格网络/资源权限。
- 任务状态 queued→running→succeeded/failed/cancelled/timed_out；执行结果 pass/fail/blocked/skipped/error 独立。事务领取、lease/心跳、超时回收、任务幂等、取消、日志持久化。非幂等请求不自动重试。
- Agent 后续主动认证连接，节点按租户授权和能力匹配，禁止共享敏感凭据。监控真实数据，未来 Prometheus/Grafana、Docker Compose、Nginx。

```mermaid
flowchart TD
  U[用户端] --> A[FastAPI]
  M[管理后台] --> A
  A --> DB[(MySQL)]
  A --> G[AI Gateway]
  G --> P[授权模型供应商]
  A --> Q[持久任务队列]
  Q --> W[独立 Worker]
  W --> E[API / JMeter / Playwright / Appium / SQL]
  W --> DB
  W --> S[受控证据存储]
  W --> N[实时日志与结果]
```

初始目录：frontend/、admin-frontend/、backend/app/{api,core,models,schemas,services,repositories,ai,engines,workers,scheduler}、backend/migrations/、backend/tests/、agent/、scripts/、storage/、deploy/、docs/。未生成代码前保留空目录即可。


## 阶段 0 架构决策（2026-11-29）

以 Windows 本机和模块化单体为基线。用户端与独立管理端使用 Vue 3 + TypeScript + Vite + Element Plus，共享基础类型和组件的设计契约。两个入口访问同一 FastAPI，后端分别保护用户和管理员路由。阶段 1 采用 Vite 同源代理，服务监听本机回环，开发地址建议为用户端 5173、管理端 5174、后端 8000，以实测报告为准。

后端使用 FastAPI + SQLAlchemy + Alembic + MySQL，按路由、服务、数据访问组织。注册事务、登录会话、管理员初始化、健康检查和审计进入基础范围，保持 API 契约与授权集中。文件、任务、模型网关的目录作为后续边界保留。

接口自动化阶段引入 Windows 独立 Worker 和 MySQL 持久队列。领取和租约更新在事务内完成，使用领取版本校验结果回写。开始前重新判断任务权限、目标授权和执行限额。进程重启后仅安全重试允许重放的任务，未知副作用进入人工核对。Windows 单机先行，Redis、远程 Agent、Linux Worker 在部署期根据实际需要评估。

## 阶段 1 实施决策（2026-11-29）

- 用户端、管理端分别监听回环地址的 5173、5174 端口，使用各自的路由和登录界面，经 Vite 同源代理访问同一个 8000 端口的 FastAPI 服务。两个入口共用账号体系，管理 API 对每次请求独立校验管理员角色。
- 使用已安装的 MySQL 8.0.26 二进制启动项目专用开发实例，默认监听 `127.0.0.1:3307`。配置、数据和日志保存在项目的忽略目录内。现有 MySQL80 服务及 3309 的禅道实例继续使用各自原目录和配置。
- 模块化单体当前包含基础认证、会话、账号资料、审计、就绪检查、工作台摘要和管理总览。工作台根据 API 返回的模块可用性展示空态。业务表、异步执行、任务队列和跨团队权限在对应阶段实现。
- Windows 脚本负责项目本地依赖、独立实例与进程启动和停止。首次数据库迁移使用专用迁移账号，应用使用限制在项目库内的运行账号。运行时检查迁移版本，启动脚本不执行破坏性回滚。

接口调试首版由已认证的用户端提交结构化配置，FastAPI 向测试配置下的独立演示进程发起一次受限 HTTP 请求，再返回响应和断言。演示进程固定监听 `127.0.0.1:8001`，演示记录保存在进程内。该调试路径无需 Worker 队列或 AI 服务。

完整接口工作台提前开放。同一个结构化 HTTP 执行器供 API 同步调试、单用例和顺序场景，以及批量 Worker 使用。FastAPI 保存单次证据，批量任务保存计划与数据快照，独立 Worker 在 MySQL 中领取任务并逐步回写。Windows 启动脚本在迁移及 API 就绪后启动 Worker。任务详情按账号查询，页面在任务活动期间轮询。

目标策略按账号授权目标、方法与路径，HTTP 连接使用固定 IPv4，HTTPS 保留域名用于证书验证。导入由本地解析器完成。个人模型只接收经用户确认的字段元数据和测试重点，返回草稿供审核保存。[HTTPX TLS 主机扩展](https://www.python-httpx.org/advanced/extensions/#sni_hostname)

项目数据库配置使用平台会话核对归属并保存元数据。测试连接、表结构和 SQL 操作在释放平台会话后使用独立的 PyMySQL 短连接。凭据解析和外部执行函数可供后续数据库断言复用。

项目 SQL 浮窗用 MySQL 多语句协议处理原生脚本，按服务器返回顺序读取每个结果集，兼容客户端 `DELIMITER`。数据页签通过参数化查询分页读取选中的表。历史快照保存到平台库，AI 草稿沿用个人模型配置和结构化响应处理。[MySQL 多语句协议](https://dev.mysql.com/doc/c-api/8.0/en/c-api-multiple-queries.html)

SQL 知识库将人工说明与 MySQL 元数据合并。生成草稿时先依据表名、别名、字段和关系说明匹配，再沿外键及业务关系查找匹配表之间的最短路径。结构在 30,000 字符预算内时直接发送。超出预算时优先保留明确提到的表、中间表和复合连接字段。库中有超过 40 张表时，裁剪后的详细结构最多包含 25 张表。MySQL 元数据通过 `INFORMATION_SCHEMA` 读取。[MySQL 字段元数据](https://dev.mysql.com/doc/mysql-infoschema-excerpt/5.7/en/information-schema-columns-table.html) [MySQL 外键元数据](https://dev.mysql.com/doc/mysql-infoschema-excerpt/5.7/en/information-schema-key-column-usage-table.html)

知识库文档导入抽取 Word 正文与表格或接收文本，脱敏后优先按空行或 Markdown 标题切分，分段间最多保留 300 字符用于衔接。客户端逐段调用个人模型并汇总。结构超出 14,000 字符时，只选择当前段落命中的表和直接关联表，完整保留选中表的字段，最多展开 20 张表。另附最多 300 个物理表名用于核对。页面将选中的草稿合并到现有编辑表单，保存继续使用知识库文档版本控制。
