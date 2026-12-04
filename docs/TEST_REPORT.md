# 平台自身测试报告
以下为初始文档包的历史待验证计划，当前阶段实测见文末。

| 验收项 | 状态 |
|---|---|
| 真实 Windows 环境检测及项目启动 | 未执行 |
| 用户注册登录、权限、团队隔离 | 未执行 |
| 用例评审、计划、手工执行 | 未执行 |
| Bug 指派、修复、回归、关闭 | 未执行 |
| 真实数据库及重启持久化 | 未执行 |
| 多模型接入及密钥安全 | 未执行 |
| API、性能、UI、APP 执行 | 未执行 |
| 授权范围、SSRF、任务限额及取消 | 未执行 |
| 报告统计、附件归属、审计 | 未执行 |

后续记录测试时间、环境、代码版本、命令、通过/失败/跳过数量、失败详情、证据、修复后复测。缺模型凭据、设备或授权目标需明确阻塞；不得伪造数据。


## 阶段 0 实际核查（2026-11-29）

| 检查 | 观察 |
| --- | --- |
| E 盘与项目目录 | 可读，目录和骨架存在 |
| 初始化来源 | 读取 ZIP，17 个基线文件与 E 盘原件逐一核对一致 |
| 35 节需求 | 章节 1–35 连续。E 盘保留件与旧 C 盘文件 SHA-256 一致 |
| 同名冲突 | 12 项已记录。C 盘文件未删除或改写，E 盘保留各文件原始文本 |
| Windows 工具 | 实测版本及差异见 [环境](ENVIRONMENT.md) |
| MySQL  | MySQL80 服务运行，3306 读到 8.0.26 握手。账号认证、SQL、迁移和真实业务数据待阶段 1 |
| 业务与浏览器 | 阶段 0 无业务代码、应用服务、浏览器功能测试或正式应用地址 |

核查方法包括目录枚举、ZIP 内容和文件 SHA-256 比对、章节序列核对、工具版本命令及产品元数据、本机 MySQL 服务和握手检查。阶段 1 用 [浏览器验收顺序](DEVELOPMENT_PLAN.md) 单独记录测试及修复结果。

## 阶段 1 实测（2026-11-29 至 2026-11-30）

### 环境及专用 MySQL

- 从 `E:\TestFusion AI` 执行 `git status --short --branch`，返回非 Git 仓库。版本实查见 [环境说明](ENVIRONMENT.md#阶段-1-环境复核2026-11-29)。
- 执行 `Initialize-Database.ps1 -IncludeTestDatabase`，实际初始化独立实例和体验库 `testfusion_ai`、测试库 `testfusion_ai_test`。分别从 3306 和 3307 读取 MySQL `8.0.26` 握手，两个端口同时可连接。
- 用 PyMySQL 分别登录两个 schema 的运行账号和迁移账号，共 4/4 通过。`SELECT DATABASE(), @@port, @@collation_database` 显示期望的 schema、3307 和 `utf8mb4_unicode_ci`。`SHOW GRANTS` 确认库名下划线按字面匹配，只有对应迁移账号具备该库的 DDL 权限。
- 使用本机 Playwright 无头启动 Chrome `158.0.8127.38`，验证读取标题和按钮文本。
- 原生 Windows PowerShell 5.1 解析五个 PowerShell 文件，0 语法错误。使用项目虚拟环境的本机 HTTP 探针验证停止脚本可结束 Python 启动器的子进程并释放端口。MySQL 初始化参数已针对本机 8.0.26 调整，修复后重复初始化和数据库停启通过。

### 自动化与构建

| 实际命令 | 结果 |
| --- | --- |
| 后端虚拟环境 `python -m pip check` | 39 项锁定包，无依赖冲突 |
| 后端虚拟环境 `python -m alembic upgrade head`，随后 `python -m alembic check` | 测试库升级至 `0001_phase1`，结构和模型一致 |
| 后端虚拟环境 `python -m pytest -q`，指定测试库且 `TF_TEST_MYSQL=1` | 14 通过、0 失败、0 跳过。测试框架的 httpx 兼容层有 1 条弃用提示 |
| 用户端与管理端分别运行 `npm.cmd run build` | 2/2 通过。均完成 Vue 类型检查和 Vite 构建 |

后端初次实测发现 MySQL `DATETIME` 秒级存储与应用微秒比较在到期边界不一致。统一 UTC 时钟到数据库存储精度，复测 14 项全通过。

在交互式 Windows 终端设置 `TF_ENV_FILE` 指向隔离测试库配置后，运行 `python -m app.cli bootstrap-admin`，依次输入合成用户名、邮箱及两次密码。两次密码均未回显，命令退出码为 0，返回“管理员初始化完成”。重跑同一初始化和拒绝提升普通账号由 MySQL 测试覆盖。

### 浏览器与完整启停

1. 在 Windows PowerShell 5.1 执行 `Start-TestFusion.ps1 -TestDatabase`。两个前端构建通过，API 与两端同源代理均返回数据库就绪，修订为 `0001_phase1`。
2. 用 `E:\python\python3.10\python.exe` 运行 `E:\TestFusion AI\scripts\phase1_browser_e2e.py`。Chrome 158.0.8127.38 最终 14 通过、0 失败、0 跳过。覆盖注册和邮箱登录、普通账号访问管理端的 403、两个入口共 34 个菜单、工作台空态、角色总览、主题、个人中心、刷新和回退、退出并复用旧 Cookie 的 401。
3. 通过用户端 API 代理注册并登录合成账号，记录账号 ID 和会话。在原生 PowerShell 5.1 执行 `Stop-TestFusion.ps1`。3307、8000、5173、5174 经 TCP 探测全部关闭，原 MySQL80 3306 仍可连接。再次 `Start-TestFusion.ps1 -TestDatabase` 后，同一会话可读取账号，退出导致旧会话返回 401，随后同一账号重新登录成功。

在首次整套启停和浏览器验收中修复了 Vite 进程身份记录、提交登录后 Vue 路由切换、浏览器测试的回环解析和 Cookie 路径。上述记录均为修复后的复测结果。浏览器测试仅在隔离测试库写入合成账号。

交付时停止测试环境，并用本机 Windows 用户在 PowerShell 5.1 执行 `E:\TestFusion AI\scripts\Start-TestFusion.ps1`。体验库 `testfusion_ai` 修订为 `0001_phase1`、账号数为 0。用户端及管理端首页 HTTP 200，5173、5174 的同源代理和 8000 的直接 API 共 3/3 就绪。

## 阶段 2 · 用户列表（2026-11-30）

- 后端虚拟环境在 `testfusion_ai_test` 使用 `TF_TEST_MYSQL=1` 执行 `python -m pytest -q`，15 通过、0 失败。覆盖搜索、排序、分页、参数异常、响应字段和 401/403。仍有 1 条 Starlette 测试依赖弃用提示。
- 管理端 `npm.cmd run build` 通过。重启当前测试配置后，用户端、管理端和直连 API 共 3/3 就绪，数据库修订 `0001_phase1`。
- Chrome 158 执行 `E:\TestFusion AI\scripts\phase1_browser_e2e.py`，15 通过、0 失败。覆盖管理端真实用户搜索、无匹配结果、清除搜索和普通账号拒绝访问。

## 阶段 2 · 账号创建与密码重置（2026-11-30）

- 后端虚拟环境在 `testfusion_ai_test` 执行 `TF_TEST_MYSQL=1` 下的 `python -m pytest -q`，17 通过、0 失败。覆盖新建、重复账号、权限、CSRF、禁止重置管理员、重置后两个旧会话失效、新旧密码验证和审计记录。
- Windows PowerShell 5.1 执行 `Stop-TestFusion.ps1`、`Start-TestFusion.ps1 -TestDatabase`。两个前端构建通过，直接 API 与两端代理均就绪，MySQL 修订 `0001_phase1`。
- Chrome 158 执行 `E:\TestFusion AI\scripts\phase1_browser_e2e.py`，16 通过、0 失败。通过管理端创建合成账号、登录、重置后验证旧会话及旧密码失效，再用新密码登录。

## 单请求接口调试（2026-11-30）

- 后端虚拟环境指向 `testfusion_ai_test`，启用真实 MySQL 和独立回环演示服务后运行 `python -m pytest -q`，44 通过、0 失败、0 跳过。覆盖受限请求输入、登录、来源和 CSRF、配置开关、真实回环 HTTP、超时、响应上限和逐条断言。有 1 条已有的 Starlette 测试依赖弃用提示。
- 执行 `Start-TestFusion.ps1 -TestDatabase` 后两端构建成功，直接 API 与两端代理均就绪，MySQL 修订 `0001_phase1`。演示端口 8001 就绪，直接访问演示数据路径返回 403。
- Chrome 158 运行 `E:\TestFusion AI\scripts\phase1_browser_e2e.py`，17 通过、0 失败。页面实测 GET 200 和 JSON 断言通过、GET 404 触发断言失败、POST 201 创建后从同一账号查询成功，另一账号访问该演示记录返回 404。
- 复测 `Stop-TestFusion.ps1` 释放 8001，再次启动测试配置后演示服务和两个前端恢复就绪。
- 旧代理前缀会拦截 `/api-tests` 直达与刷新。代理规则已按 `/api` 路径段匹配，浏览器回归包含直达和刷新测试。

## 接口工作区和个人 AI 配置（2026-11-30）

按用户要求，本轮只交付代码和迁移，构建、启动、数据库升级、浏览器操作、模型连接与功能测试留给用户验收。使用步骤见 [README](../README.md)。

用户运行 `Start-TestFusion.ps1 -TestDatabase` 时，`vue-tsc` 在 `ApiTestPage.vue` 合并断言处返回 `TS2589`，因此启动脚本退出。已修改触发递归类型展开的响应式声明，复测由用户执行。

## 接口测试完整工作台（2026-11-30）

本轮按用户要求只交付代码和验收步骤。构建、前后端启动、MySQL 迁移、浏览器用例、目标 HTTP 和模型调用均待用户运行，本轮暂无通过或失败计数。

- 新增 `test_api_workbench.py`，覆盖导入和凭证去除、OpenAPI 常规及缺参样例、目标和路径约束、变量覆盖、AI 草稿校验、会话/来源/CSRF 及错误输入。执行器单元用例以替换传输层观察请求，实际运行由下一项覆盖。
- `phase1_browser_e2e.py` 已更新单请求用例，并新增测试库下的场景传递、数据集两行批量、结果验证和跨账号读取/执行拒绝。目标仅为项目自带的回环演示服务。
- 手工验收可按 [README](../README.md#接口测试体验) 逐步完成。自动化可在后端虚拟环境执行 `python -m pytest -q tests/test_api_workbench.py`。启用测试配置且已安装 Playwright 时，可运行 `E:\TestFusion AI\scripts\phase1_browser_e2e.py`。
- 真实服务需要已授权的目标与账号。AI 验收还需要有效的个人模型配置及支持 JSON 输出的模型。

完整 URL 与剪贴板回归用例已加入。覆盖无查询参数的 URL、输入带查询串的 URL 自动填表、粘贴并修改 cURL 请求头、URL 与授权目标不匹配。浏览器用例的 HTTP 请求只面向本机演示服务。本次按用户要求未运行构建、启动或测试。

新增整段剪贴板格式、凭证变为变量引用、独立导入头与体后手动补行、区分请求体和响应文本的回归。本轮按用户要求未启动服务或运行构建与测试。

新增公网 HTTP 目标配置校验用例，覆盖显式开启、固定 IPv4、账号隔离、方法及路径，并补充受保护地址和端口断言。用例只解析配置。本轮未运行测试或调用公网接口。

新增链路步骤数量、旧提取规则兼容、敏感提取和工作台浏览器验收用例。浏览器用例覆盖两个请求标签、链路从创建到变量传递、逐步响应和当前请求进入 AI 分析。链路验收目标为本机演示服务，AI 功能用例进入模型选择页。按用户要求，本轮未运行构建、启动、测试或模型调用。

更新公开地址的回归覆盖。HTTP/HTTPS 分别检查原协议、DNS 固定及参数传递，验证混合内外网 DNS 结果及非匿名请求的拒绝。浏览器回归在客户端捕获公开访问请求，随后以本机演示服务验证原入口。按用户要求，本轮未执行构建、启动、测试或请求百度。

## 项目业务数据库与 SQL 执行器（2026-12-03）

- 前端在 `frontend` 执行 `npm run build`，类型检查及生产构建通过。
- 在隔离库 `testfusion_ai_test` 使用其迁移账号执行 `python -m alembic upgrade head` 和 `python -m alembic current`，API 报告 `0008_api_project_databases` 就绪。
- 后端在 `TF_TEST_MYSQL=1`、`TF_TEST_PROJECT_DATABASE_BROWSER=1`、`TF_TEST_API_DEMO=1` 下执行 `pytest -q -rs`，107 项通过。浏览器覆盖项目菜单、测试及保存连接、查看表字段、只读拦截和确认写入。真实 MySQL 集成覆盖双项目与双账号隔离、错误密码、端口不可达、200 行截断、主库保护和级联删除。外部连接失败后保存接口和使用本机授权演示目标调试均通过。
- 从运行中的测试工作台调用「测试连接」，用户授权的本机 3306 和远程 3306 均返回 HTTP 200，MySQL 版本分别为 8.0.26 和 8.0.45。两次临时验证后，验收项目的已保存连接数为零。实际增删改查使用合成测试库数据。
- 使用常见 MySQL 元数据查询语法和 `utf8mb4_general_ci`。MySQL 5.6、5.7 尚未实机验证，当前 PyMySQL 官方支持范围从 5.7 开始。[PyMySQL 兼容范围](https://pymysql.readthedocs.io/en/latest/user/installation.html)

## 项目 SQL 浮窗与原生执行（2026-12-04）

- 前端 `npm run build` 通过类型检查和打包。平台隔离测试库执行 `python -m alembic upgrade head` 并就绪于 `0009_api_project_sql_runs`。
- 开启 `TF_TEST_MYSQL=1`、`TF_TEST_NATIVE_MYSQL=1`、`TF_TEST_PROJECT_DATABASE_BROWSER=1`、`TF_TEST_API_DEMO=1` 执行 `pytest -q -rs --tb=short`，109 项通过。
- 使用独立临时 MySQL 8.0.26 验证表数据筛选分页、建表和批量执行、CTE、事务回滚、存储过程、错误时的前序结果、历史加密与项目隔离。浏览器验收覆盖窗口拖动缩放及最小化、点表切换、执行选区、快照回看和 AI 草稿运行。
- AI 验证使用测试模型响应，覆盖表结构上下文与草稿确认流程。真实模型服务及 MySQL 5.6、5.7 留待有对应测试环境时实机验证。
- 数据库配置弹窗交互回归在旧版复现了从主机地址拖选至弹窗外松开时丢失表单。修复后运行 `npm run build` 及 `pytest -q tests/test_api_project_databases.py::test_project_sql_browser`，构建通过且浏览器用例 1 项通过，验证拖选和点击背景后表单与输入均保留。
- 超时调整后，前端 `npm run build` 通过。启用隔离 MySQL、浏览器及演示 HTTP 用例后运行 `pytest -q -rs --tb=short`，111 项通过。本机慢响应实测中，HTTP 请求在 6.14 秒返回 200，延迟握手的 MySQL 连接在 11.06 秒成功返回版本。隔离测试环境已重启并通过就绪检查。

## SQL 数据库知识库（2026-12-04）

- 隔离测试库 `testfusion_ai_test` 执行 `python -m alembic upgrade head` 和 `python -m alembic current`。测试 API 重启后报告 `0010_api_sql_knowledge` 就绪。
- 前端 `npm run build` 通过。首轮 `pytest -q -rs --tb=short` 有 112 项通过、1 项失败，浏览器测试未能通过文字标签定位关系编辑下拉框。补全下拉框的无障碍名称后，启用隔离 MySQL、原生执行、浏览器和本机 HTTP 目标，复测 113 项通过。
- 临时 MySQL 8.0.26 验证了注释与外键读取、业务说明入库、跨连接、项目和账号隔离、变更目标后恢复原库说明，以及旧版本文档返回 409。单元测试覆盖宽表选取、字段保留、关系匹配和过期字段过滤。
- Chrome 验证了查看注释、补充表别名和字段单位、保存业务关系后重新打开，以及展开 AI 草稿所用表与关系。AI 使用受控响应验证模型入参和已有确认运行流程。真实模型服务、MySQL 5.6 和 5.7 尚待实机验证。

### SQL 长关联路径回归（2026-12-04）

- `pytest tests/test_api_project_databases.py -k 'sql_knowledge_selection or long_join_path' -q --tb=short` 通过 2 项。模拟库含 318 张表，其中 300 张干扰表带相近注释和外键。在结构精简后，18 张业务表及 17 条复合连接关系完整保留。
- `npm run build` 通过。启用隔离 MySQL、原生执行、Chrome 和本机 HTTP 目标后运行 `pytest -q -rs --tb=short`，114 项通过。Chrome 验证结构精简时的可见表数提示。模型响应使用测试替身。
- 隔离测试环境重启后通过 API 就绪检查，数据库修订仍为 `0010_api_sql_knowledge`。

### 知识库 AI 文档导入（2026-12-04）

- `pytest tests/test_api_project_databases.py -k 'knowledge_source or knowledge_document_import' -q -rs --tb=short` 通过 2 项。覆盖 Word 段落和表格、长文档切分、异常文件、脱敏、项目与账号隔离、目标变更和实时表字段校验。
- `npm run build` 通过。启用隔离 MySQL、原生执行、Chrome 和本机 HTTP 目标后运行 `pytest -q -rs --tb=short`，116 项通过。Chrome 验证 Word 上传、查看原文和待核对内容、勾选后填入、保留现有说明与关系，以及显式保存。
- 本轮使用受控响应验证模型入参和返回校验。隔离测试环境加载新版后通过就绪检查，继续使用 `0010_api_sql_knowledge`。

### 大库 AI 超时与继续分析（2026-12-04）

- `pytest tests/test_api_database_ai_scale.py tests/test_api_project_databases.py -m 'not mysql' -q --tb=short` 通过 41 项。覆盖大库表与一跳关系筛选、20／25 张详细表上限、300 个物理表名、146 张表长正文拆分、超时脱敏日志和 DeepSeek 请求格式。
- 用户端和管理端 `npm run build` 均通过。启用隔离 MySQL、Chrome 与本机 HTTP 目标后，`pytest -q -rs --tb=short` 通过 124 项。Chrome 确认第 2 段返回超时后，第 1 段草稿仍可查看，「继续分析」只重试第 2 段。隔离测试环境的 API 与两个前端代理重启后均通过就绪检查。
- 通过现有模型适配器调用真实 `deepseek-v4-pro`，输入仅使用 146 张合成表和对应说明。6 段全部完成，单段耗时 99.7 至 187.8 秒，提取 146 张表的说明，并通过 12 组字段单位、枚举和关联映射核对。模型生成流程只检查草稿。
- SQL 草稿的 240 秒等待和结构裁剪通过本地回归。真实 DeepSeek 的 SQL 草稿请求失败后单独复测，供应商返回 HTTP 402，余额不足。[DeepSeek 错误码说明](https://api-docs.deepseek.com/quick_start/error_codes/)
