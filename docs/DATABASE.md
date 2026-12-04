# 数据库设计草案（需经实现及迁移验证）
独立 schema `testfusion_ai`（名称可配置），不触碰其他业务数据库。MySQL 8.0.26；utf8mb4；时间统一 UTC 保存并按用户时区显示；主键建议 BIGINT 或 UUID 统一选型。租户资源带 team_id，项目资源带 project_id；所有查询基于成员关系及对象归属校验，复合索引涵盖归属及常用筛选。敏感凭据只存密文及密钥版本。软删除/归档按业务需要；执行和审计记录不可被常规编辑覆盖。

| 实体表（建议） | 核心字段/关系 |
|---|---|
| users, roles, permissions, role_permissions, user_roles | 用户登录、密码哈希、状态、权限关系 |
| teams, team_members, project_members | owner_id、角色与成员关系；唯一组合索引 |
| projects, project_modules, project_versions | team_id、模块父节点、版本 |
| environments, environment_variables | project_id、base_url、secret 标志及密文 |
| requirements, requirement_versions | project_id、编号、状态、验收、快照 |
| test_cases, case_versions, case_steps, requirement_cases | 类型、级别、优先级、步骤顺序及预期、审核状态、版本、需求关联 |
| test_plans, plan_cases, task_assignments | 项目版本、环境、人员、case_version_id、计划时间 |
| test_runs, step_runs | plan_case_id、case_version_id、环境快照、状态、实际结果、时间、证据 |
| defects, defect_history, defect_comments | 编号、严重/优先级、状态、指派、关联需求/用例/执行、处理原因 |
| defect_run_links | 缺陷与多次回归记录 |
| api_collections, api_definitions, api_assertions, extraction_rules, datasets | 接口与参数、断言、提取、数据集 |
| scenarios, scenario_versions, scenario_nodes, scenario_edges | DAG/循环定义、版本、节点类型与配置 |
| performance_tasks, performance_metrics | JMX/阈值/执行、采样时间、请求/事务指标及来源 |
| ui_pages, ui_elements, mobile_apps, devices | 页面、定位器、APK、设备占用及节点 |
| database_sources | 连接信息密文、归属及读写授权 |
| ai_providers, ai_model_configs, ai_routes, ai_call_logs | 供应商、模型、能力、密钥引用、用途、耗时、Token、状态 |
| prompt_templates, prompt_versions | 分类、版本、模板与结构定义 |
| execution_tasks, execution_nodes, task_logs | 状态、优先级、租户、lease、心跳、幂等键、资源、结果 |
| reports, attachments | 归属、快照、文件键、大小、哈希及 MIME |
| system_configs, audit_logs | 配置、操作人、目标、时间、脱敏信息 |

关键关系：Team 1:N Project；Project 1:N Requirement/Case/Plan/Defect；Requirement N:M Case；Case 1:N CaseVersion；Plan 1:N PlanCase→CaseVersion；PlanCase 1:N Run→StepRun；Defect N:M Run（含回归）；Task→Run；Task→Node。计划锁定用例版本；后续修改不得改变历史执行预期。编号在项目内唯一。添加索引及外键前根据数据范围和事务关系验证；Alembic 迁移需可复现、备份、测试升级。禁止默认自动 drop schema。


## 阶段 1 的基础 ER 与迁移计划（2026-11-29）

目标 schema 为 `testfusion_ai`，本机地址默认 `127.0.0.1:3306`，字符集 `utf8mb4`，预选排序规则 `utf8mb4_unicode_ci`。统一使用 UTC，主键预选 BIGINT。运行账号建议为只获本 schema 必要权限的 `testfusion_user`。管理/迁移凭据由授权人员在本地提供，只在需要初始化或迁移时使用。

| 表 | 关系及约束 |
| --- | --- |
| `users` | 规范化用户名与邮箱分别唯一，密码哈希，状态，创建和更新时间 |
| `roles`、`user_roles` | 阶段 1 固定成员/管理员角色，用户至角色多对多，关联键唯一。权限定义及角色配置归阶段 2 |
| `user_sessions` | 多对一关联用户。令牌摘要唯一，记录绝对过期和撤销时间。按用户和有效状态索引 |
| `login_logs`、`audit_logs` | 记录时间、结果、事件、可用时关联用户，保留请求标识和脱敏元数据 |
| `system_configs` | 唯一配置键、值和更新时间。保存注册开关等普通设置，凭据独立 |

注册唯一性以数据库约束为准。固定角色迁移可重复执行，管理员通过本地交互式初始化幂等创建，不提供默认密码，重复执行不重置密码。团队成员、项目成员、需求、用例及执行表在对应阶段追加。项目查询以归属和成员关系为前置条件，执行和报告读取不可变版本快照。

阶段 1 使用 Alembic，在专用首次初始化和已初始化环境上验证升级、重启、持久化和启动前的迁移状态。首次准备前核对 schema 名称及是否已有同名库，由用户确认其归属。迁移作用域限定项目库，已有其他数据库不参与测试。

## 阶段 1 本机隔离（2026-11-29）

启动脚本使用项目目录内的独立 MySQL 数据目录和回环端口 3307，原服务的 3306 连接继续由原实例处理。项目实例默认 schema 是 `testfusion_ai`。脚本为运行和迁移创建不同本地账号，密码随机生成并保存在项目本机配置。运行凭据用于 API 和管理员初始化，迁移凭据仅用于 Alembic。

自动化验收使用 `testfusion_ai_test`，在同一个专用实例内配备各自的账号和迁移配置。测试库可以保留自动化产生的数据，体验库用于操作人员注册和初始化自己的管理员。

初始 Alembic 修订 `0001_phase1` 创建下列表。表使用 InnoDB、`utf8mb4` 和 UTC。用户名与邮箱先统一为小写后按二进制排序规则分别保证唯一。MySQL 的 DDL 可独立提交，初次迁移中断后重跑会保留已创建的表和记录，并补齐初始角色。

| 表 | 阶段 1 约束 |
| --- | --- |
| `users` | 自增 BIGINT 主键、唯一用户名、唯一邮箱、密码哈希、活动状态和时间戳 |
| `roles`、`user_roles` | 固定 `member`、`admin` 角色，以用户和角色构成关联表联合主键 |
| `user_sessions` | 唯一令牌摘要、用户外键、绝对失效时间和撤销时间 |
| `login_throttles` | 摘要键唯一。事务锁保护五分钟时间窗内的失败计数 |
| `login_logs`、`audit_logs` | 可选用户外键、结果或事件、请求标识和时间，为登录、注册、初始化管理员和退出提供记录 |

注册开关当前从本地配置读取。`system_configs`、审核和可配置权限在阶段 2 实现。

## 提前实现的个人接口工作区与模型配置

迁移链从 `0001_phase1` 升级到 `0002_api_workspace`、`0003_ai_models`。`api_workspace_cases` 保存请求和断言，`api_workspace_scenarios` 保存有序用例及字段提取，`api_workspace_runs` 保存按次执行的名称与结果快照。历史快照保留当时名称和断言结果。`ai_model_configs` 保存供应商、模型 ID、加密后的 API Key 和上次连接验证状态。四表均以用户 ID 确定归属。

### `0004_api_workbench`

| 表 | 新增或扩展 |
| --- | --- |
| `api_collections`、`api_folders` | 账号下的集合及其一级目录，范围内名称唯一 |
| `api_workspace_cases` | 集合、目录外键，可选的接口文档字段摘要，最近运行结果及时间。请求 JSON 可保存完整 URL 的 `origin` |
| `api_environments`、`api_workspace_variables` | 账号和可选授权目标，变量按环境密钥加密 |
| `api_datasets` | 账号、名称和相同字段的标量数据行 |
| `api_workspace_scenarios`、`api_workspace_runs` | 场景失败策略、运行环境名称、支持无用例或场景来源的调试快照 |
| `api_batch_jobs`、`api_batch_results` | 账号任务、计划和数据行快照、状态、领取令牌与时限。结果以任务、行和步骤为复合主键 |
| `api_bug_drafts` | 账号、脱敏执行证据、来源标识，账号与来源唯一 |

删除集合或目录时保留用例。工作区执行快照保留历史请求与响应证据。迁移对分步执行的 MySQL DDL 检查对象是否存在，旧用例、场景、运行记录和模型配置继续使用。

### `0005_api_regression_templates` 与 `0006_api_workbench_scopes`

回归模板保存任务来源、数据集、环境和失败策略。项目和模块沿用 `api_collections`、`api_folders` 的原有 ID。流程增加项目、模块、排序、循环和数据集字段，历史流程尝试继承首个接口的位置。请求增加流程归属和同级排序，历史流程步骤引用持续有效。

| 表 | 新增或扩展 |
| --- | --- |
| `api_pool_variables`、`api_pool_categories` | 以用户、作用域及对象 ID 隔离。同一作用域名称唯一，固定值按环境密钥加密 |
| `api_datasets` | 作用域、分类、CSV 分隔符、表头与读取方式 |
| `api_batch_results` | 脱敏证据及加密的短时调试值，明文视图有效期 30 分钟 |
| `api_bug_drafts` | 沿用证据 JSON 保存可选的草稿严重程度和建议处理人 |

## 项目业务数据库连接

`0008_api_project_databases` 在平台库创建 `api_project_databases`。每行记录 MySQL 主机、端口、数据库名、账号、加密密码、连接名称、备注及创建和更新时间。主键和归属字段使用 BIGINT。`owner_id` 和 `collection_id` 分别关联用户和接口项目并级联删除。连接名称在 `(owner_id, collection_id, name)` 范围内唯一。业务表和查询结果由各自连接实时读取。

`0009_api_project_sql_runs` 在平台库创建 `api_project_database_runs`。每个连接最多保留最近 20 次原生 SQL 执行，明文字段记录状态、模式、结果数、耗时和时间。SQL 文本、结果、消息和目标标签以加密快照保存，密文绑定连接 ID。删除连接或项目时快照级联清理。

`0010_api_sql_knowledge` 在平台库创建 `api_project_database_knowledge`，以 `(database_id, scope_key)` 为主键。`scope_key` 由目标主机、端口和库名计算。`content` 保存表及字段说明和业务关系，`revision` 防止并发编辑覆盖，`updated_at` 记录修改时间。连接切换到另一个库时使用对应的知识库，切回可继续使用原有说明。删除连接或项目时级联清理。数据库原生注释和外键通过当前连接实时读取。
