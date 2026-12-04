# TestFusion AI

企业内部智能自动化测试与质量管理平台。项目按 [现行阶段计划](docs/DEVELOPMENT_PLAN.md) 交付。阶段 1 提供用户账号、会话、工作台、个人中心和独立管理总览。尚未开放的业务入口会显示计划阶段。

## Windows 本机启动

使用本机已安装的 Python 3.10、Node.js 22 和 MySQL 8.0。首次运行将安装锁定的项目本地依赖和准备专用 MySQL，在 PowerShell 运行以下命令。

```powershell
& 'E:\TestFusion AI\scripts\Start-TestFusion.ps1' -InstallDependencies
```

日常启动和停止使用以下命令。停止保留项目数据库中的账号和会话，登录会话仍受有效期与退出控制。

```powershell
& 'E:\TestFusion AI\scripts\Start-TestFusion.ps1'
& 'E:\TestFusion AI\scripts\Stop-TestFusion.ps1'
```

也可以在资源管理器中双击 `Start-TestFusion.cmd` 或 `Stop-TestFusion.cmd`，两个文件均位于项目 `scripts` 目录。

| 服务 | 默认地址 |
| --- | --- |
| 用户端 | [127.0.0.1:5173](http://127.0.0.1:5173/) |
| 独立管理端 | [127.0.0.1:5174](http://127.0.0.1:5174/) |
| API 就绪检查 | [127.0.0.1:8000/api/v1/health/ready](http://127.0.0.1:8000/api/v1/health/ready) |
| 专用 MySQL | `127.0.0.1:3307`，库名 `testfusion_ai` |

安装目录路径找不到时，传入 `-MySqlBin`，参数为含 `mysqld.exe` 和 `mysql.exe` 的目录。项目 MySQL 使用 `storage/phase1/` 内的数据目录。启动前根据迁移版本执行升级，数据库凭据留在本机忽略路径。

## 账号与验收

普通账号在用户端注册。初始管理员由本机操作人员在服务启动后交互式创建，密码输入时隐藏。选用尚未注册的用户名和邮箱。

```powershell
Push-Location -LiteralPath 'E:\TestFusion AI\backend'
try {
    & 'E:\TestFusion AI\backend\.venv\Scripts\python.exe' -m app.cli bootstrap-admin
} finally {
    Pop-Location
}
```

1. 注册普通账号并登录，查看工作台空状态和个人中心的真实账号信息。再试重复注册、错误密码和退出。
2. 逐项点击侧栏，确认 20 个入口可打开。切换浅色和深色主题并刷新，检查导航和主题恢复。
3. 在管理端用普通账号确认无权限，再用本地创建的管理员账号登录，核对用户数、管理员数、会话及数据库状态。
4. 停止并重新启动项目，用之前的普通账号登录，确认数据保留。

### 接口测试体验

在 PowerShell 启动测试库 `testfusion_ai_test`。切换环境前先停止当前服务。省略 `-TestDatabase` 可启动体验库 `testfusion_ai`。

```powershell
& 'E:\TestFusion AI\scripts\Stop-TestFusion.ps1'
& 'E:\TestFusion AI\scripts\Start-TestFusion.ps1' -TestDatabase
```

1. 登录后打开「接口测试」。填完整 HTTP 或 HTTPS URL 即可手动发送。可以直接在地址栏粘贴浏览器 Network 请求或 cURL，也可以分别在「请求头」和「Body」粘贴、修改和添加字段。测试配置可用 `GET http://127.0.0.1:8001/items/1?include_details=true` 查看实际响应。[接口测试](http://127.0.0.1:5173/api-tests)
2. 在顶部新建项目，通过项目的「+」新建模块。模块下可以新建单接口和业务流程。从树中拖动接口可更换位置或调整顺序，用右键菜单的「复制到…」可复制接口或整条流程。
3. 测试长链路时，在流程里新建或引入步骤。测试配置可以用 `POST /items` 创建物料，在「后置提取」里将 `$.id` 保存为 `item_id`，然后用 `GET /items/{{item_id}}` 查询。流程页设置轮数、等待及失败策略，点「一键运行」查看逐轮结果。步骤标签的面包屑可返回流程。
4. 从顶部、项目或模块的变量池入口，管理固定变量、动态随机、Python 和 CSV 数据。从接口的「接口变量」管理私有值。CSV 表头可在请求中用 `{{列名}}` 引用。单接口可点「循环运行」，失败的步骤可生成 Bug 草稿。
5. 用「导入」可预览浏览器请求、URL、cURL、HAR、OpenAPI/Swagger JSON 和 Postman 导出文件。左侧项目操作和单接口支持导出 Pytest。批量结果可下载为 JSON。

测试配置自动启动隔离的本地演示服务。演示物料随进程重启清空，已保存的接口、流程和执行记录存放在当前数据库。

新接口的单次请求默认等待 30 秒。点接口名称旁的归属标签，打开「请求设置」可调整「超时时间（毫秒）」，最高 120000。已有接口可在这里调整之前保存的时限。循环及批量任务默认总时限为 5 分钟。

#### 配置长链路的执行目标

业务流程和循环执行需要账号及路由授权。以下示例仅使用本机端口 `8100` 和账号 `123`。更换配置前先停止当前进程。

```powershell
& 'E:\TestFusion AI\scripts\Stop-TestFusion.ps1'
$env:API_TEST_TARGETS_ENABLED = 'true'
$env:API_TEST_TARGETS_JSON = '[{"id":"qa-service","name":"本机测试服务","origin":"http://127.0.0.1:8100","address":"127.0.0.1","user_ids":[123],"routes":[{"method":"GET","path":"/items/{id}"}]}]'
& 'E:\TestFusion AI\scripts\Start-TestFusion.ps1' -TestDatabase
```

使用自己的账号 ID 和测试服务的方法、路径及地址。完整 URL 可自动匹配授权目标，相对路径使用请求关联目标或顶部选择的环境。环境可以保存测试凭证变量，同一授权目标内的流程步骤可以传递专用测试账号的响应 Token。

### 项目数据库与 SQL

在「接口测试」点击项目行的「＋」→「配置数据库」，新增 MySQL 连接。可先用主机、端口和账号测试服务器登录，再填写数据库名后测试和保存。编辑时密码留空会保留原密码。同一个项目可以保存多个连接。

业务 MySQL 连接最多等待 15 秒，读取和写入各等待最多 30 秒。连接测试会区分连接超时和等待数据库响应超时。

从同一菜单打开「SQL 执行器」。浮窗可拖动、缩放、最大化和最小化，接口工作台可继续使用。点左侧表名直接打开数据网格，通过「表结构」查看字段，通过筛选和翻页定位记录。

查询页签支持「执行全部」和「执行选中」。MySQL 按当前连接账号权限解析原生 SQL，每次运行共用一个短会话，支持脚本中的事务和存储过程。每个结果最多显示 200 行，历史保留每个连接最近 20 次运行的语句与结果快照。

选中数据库连接后，点击「数据库知识库」查看已同步的表注释、字段注释和外键。可以补充表的业务别名、字段含义、单位和枚举值，以及数据库未声明的业务关系。保存的说明按连接管理。

在知识库打开「AI 文档导入」，选择 Word（`.docx`）、TXT、Markdown 或 CSV 说明文档，选模型后点击「提交给模型分析」。系统会按当前库的表和字段生成草稿，并把无法映射的条目列在「待核对」。勾选要采用的结果，点击「填入所选草稿」，核对后再保存。导入只补充空白说明和新关系。

文档支持最多 300,000 字符，按最多 3,000 字符切分。每段模型分析最多等待 5 分钟。某段失败时，点击「继续分析」重试该段，已完成的预览会保留。

右上角「AI 生成 SQL」使用已配置的个人模型。选择模型并描述需求，系统会结合表结构与知识库选取相关表，并沿业务关系补充中间表及连接字段。描述中写明关键表名可提高优先级。「本次参考结构」显示送给模型的表和关联，结构精简时也显示当前库可见表总数。草稿可填入查询页签或确认后运行。业务 MySQL 与平台数据库使用独立实例。

SQL 草稿生成最多等待 4 分钟。大型库优先发送相关表结构，在裁剪时最多展开 25 张表。「AI 文档导入」使用当前段落命中的表和直接关联表，裁剪时最多展开 20 张表，并附物理表名供匹配。

启动脚本运行 `python -m alembic upgrade head`，应用 `0010_api_sql_knowledge`。先停止当前平台，再选择以下一种启动方式。

| 平台数据库 | PowerShell 启动命令 |
| --- | --- |
| 主库 `testfusion_ai` | `& 'E:\TestFusion AI\scripts\Start-TestFusion.ps1'` |
| 测试库 `testfusion_ai_test` | `& 'E:\TestFusion AI\scripts\Start-TestFusion.ps1' -TestDatabase` |

### AI 模型配置

登录后打开「AI 模型配置」，填写供应商、模型 ID 和 API Key。保存后可验证连接。密钥按数据库环境加密存放。

从「AI 分析中心」粘贴或上传接口文档，也可以选择「需求 + 接口」并带入当前请求。先确认、编辑或补充测试点，再生成用例。核对每条用例的请求改动和预期状态码后，选择项目和模块入库。变量池的「AI 变量规则」用同一模型配置生成可预览的变量定义。

完整实测命令及结果见 [平台测试报告](docs/TEST_REPORT.md)。

## 开发文档

- [项目规则](AGENTS.md) 与 [现行开发计划](docs/DEVELOPMENT_PLAN.md)
- [需求索引](docs/PRD.md) 与 [35 节需求来源保留件](docs/PRD_ORIGINAL_35.md)
- [架构](docs/ARCHITECTURE.md)、[数据库](docs/DATABASE.md)、[API](docs/API.md)、[导航和 UI](docs/UI_DESIGN.md)
- [AI 模型](docs/AI_MODEL_DESIGN.md)、[执行引擎](docs/TEST_ENGINE.md)、[安全](docs/SECURITY.md)
- [实际环境](docs/ENVIRONMENT.md)、[开发进度](docs/DEVELOPMENT_PROGRESS.md)、[变更](docs/CHANGELOG.md)
- [环境配置模板](.env.example) 与 [忽略规则](.gitignore)

阶段 0 的原始 ZIP 及历史初始化脚本保留在原位置，来源和对照结果见 [开发进度](docs/DEVELOPMENT_PROGRESS.md#阶段-02026-11-29)。
