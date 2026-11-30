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

在 PowerShell 启动测试配置。它使用 `testfusion_ai_test`。省略 `-TestDatabase` 会启动使用 `testfusion_ai` 的体验配置。切换前先停止当前环境。

```powershell
& 'E:\TestFusion AI\scripts\Stop-TestFusion.ps1'
& 'E:\TestFusion AI\scripts\Start-TestFusion.ps1' -TestDatabase
```

1. 登录后打开 [接口测试](http://127.0.0.1:5173/api-tests)。在「接口 URL 或路径」可直接填写完整 URL 或相对路径。可以在地址栏按 Ctrl+V，或点击「粘贴识别」填入浏览器请求或 cURL。识别后的查询参数、请求头和请求体可手动修改。测试配置下可发送 `GET http://127.0.0.1:8001/items/1?include_details=true`，检查查询参数是否填表，再查看响应和实际请求。
2. 在「导入」粘贴浏览器 Network 请求详情、URL、cURL，或导入 HAR、OpenAPI/Swagger JSON、Postman 集合 JSON。先查看预填字段和断言，再打开调试或勾选入库。文档范围较大时按接口分批导入，每次最多预览 24 条。
3. 新建 `POST /items`，填写 `{"name":"验收物料"}` 并断言 201，点击「加入链路」。用请求标签栏的加号新建 `GET /items/{{item_id}}`，也点击「加入链路」。点「编排并运行」，在第一步把响应字段 `$.id` 提取为 `item_id`，然后点「运行链路」。点击步骤可查看响应与断言。
4. 在「测试数据集」粘贴 `[{"item_name":"一号物料"},{"item_name":"二号物料"}]` 作为 JSON 并保存。把上述 POST 请求改为 `{"name":"{{item_name}}"}`，保存请求，在「批量与报告」选择接口链路和数据集后提交。
5. 在「运行记录」或「批量与报告」选中一个收到 HTTP 响应但未通过的步骤，生成 Bug 草稿。单次和批量报告可下载为 JSON。用例或集合可导出由本机 TestFusion 执行的 Requests/Pytest 脚本。

本地物料演示服务仅在测试配置中启动，监听 `127.0.0.1:8001`。演示物料随进程重启清空，工作台中的配置与执行证据保存在数据库。

用 Windows 本机脚本启动后，公开地址可以直接填完整 URL 并发送单次匿名 GET 或 HEAD。HTTP 与 HTTPS 按地址的原协议发送，支持默认端口、查询参数及常用浏览器请求头。右侧显示实际 HTTP 状态和响应。需要复用的执行环境位于页顶「高级设置」，单条请求的授权目标和超时位于「高级请求设置」。

请求标签可并排保留当前工作中的请求。同一链路可从「添加请求」勾选多条现有用例，支持拖动或上移下移排序。调试器的「加入链路」会保存当前请求，链路步骤引用该请求。点击「运行链路」会先保存当前编排，再使用顶部选定的执行环境发送。

#### 分别编辑请求头和请求体

- 在「请求头」复制 `Content-Type: application/json` 一类的文本，点击「粘贴导入请求头」。点击「＋ 添加请求头」可补一行。也支持粘贴 JSON 键值对象。
- 对 POST 等请求，在「请求体」点击「粘贴导入请求体」可填入 JSON 或浏览器 Network 的 Payload。点击「＋ 添加字段」再填写名称和值，确认后追加到 JSON 对象或表单。账号与密码等凭证识别为变量引用，实际值在对应的「环境与变量」里配置。
- 在「断言」添加 HTTP 状态码等于 `200`，或用 JSON 字段断言核对业务值。在「响应提取」填写实际响应字段路径和变量名。若登录响应为 `data.token`，可将其提取为 `access_token`，并在同一场景下一步的 Bearer 鉴权中引用。

#### 接入真实测试服务

先启动自己管理的测试服务。登录对应环境后可通过本机 `/api/v1/me` 查到显式授权的账号 ID。以下以账号 `123` 和本机服务 `8100` 为示例，在同一个 PowerShell 会话设置目标后重启 TestFusion AI。

```powershell
& 'E:\TestFusion AI\scripts\Stop-TestFusion.ps1'
$env:API_TEST_TARGETS_ENABLED = 'true'
$env:API_TEST_TARGETS_JSON = '[{"id":"qa-service","name":"本机测试服务","origin":"http://127.0.0.1:8100","address":"127.0.0.1","user_ids":[123],"routes":[{"method":"POST","path":"/login"},{"method":"POST","path":"/orders"},{"method":"GET","path":"/orders/{id}"}]}]'
& 'E:\TestFusion AI\scripts\Start-TestFusion.ps1' -TestDatabase
```

替换为自己的账号 ID、测试地址和明确的方法、路径。登录后在「环境与变量」新建绑定该目标的环境，填入测试账号的变量，勾选「敏感值」保存凭证。用例用 `{{变量名}}` 引用，场景可以从登录响应提取敏感 Token，供同一授权目标下的后续步骤使用。真实目标配置默认关闭。HTTP 目标使用固定 IPv4，HTTPS 可配置服务域名和固定 IPv4，并校验服务证书。

授权公网 HTTP 测试服务时，在该目标的 JSON 对象中加入 `"allow_public_http": true`。`origin` 使用实际公网 IPv4 和端口，`address` 填同一个 IPv4。`user_ids` 和 `routes` 指定允许测试的账号、方法和路径。登录时仅使用专用测试账号，HTTP 会以明文传输请求内容。

已授权的接口可按完整 URL 匹配目标并执行。所选环境地址不同时，可切换到匹配的环境，或在调试页点击「使用当前环境地址」。相对路径按所选环境或请求关联的授权目标执行。

### AI 模型配置

登录后打开「AI 模型配置」，选择 OpenAI 或 DeepSeek，输入配置名、模型 ID 和自己的 API Key。保存后可点击「验证连接」检查当前凭证能否发现指定模型。API Key 加密保存，编辑时留空保留已保存的值。Windows 启动脚本为两个数据库环境分别生成本机加密密钥。

在当前请求点「AI 生成用例」，或从导入预览点「用 AI 分析」。选择已配置且支持 JSON 输出的模型，填测试重点，确认共享字段结构后生成草稿。审核时可以逐条改名称和预期 HTTP 状态码，勾选「确认入库」或「入库并加入链路」。模型配置在新标签页打开，返回后可刷新模型列表。

如果端口已占用，按脚本输出核对占用进程。如果 API 未就绪，检查 `storage/phase1/` 下的运行日志及项目 MySQL 状态。完整实测命令和结果见 [平台测试报告](docs/TEST_REPORT.md)。

## 开发文档

- [项目规则](AGENTS.md) 与 [现行开发计划](docs/DEVELOPMENT_PLAN.md)
- [需求索引](docs/PRD.md) 与 [35 节需求来源保留件](docs/PRD_ORIGINAL_35.md)
- [架构](docs/ARCHITECTURE.md)、[数据库](docs/DATABASE.md)、[API](docs/API.md)、[导航和 UI](docs/UI_DESIGN.md)
- [AI 模型](docs/AI_MODEL_DESIGN.md)、[执行引擎](docs/TEST_ENGINE.md)、[安全](docs/SECURITY.md)
- [实际环境](docs/ENVIRONMENT.md)、[开发进度](docs/DEVELOPMENT_PROGRESS.md)、[变更](docs/CHANGELOG.md)
- [环境配置模板](.env.example) 与 [忽略规则](.gitignore)

阶段 0 的原始 ZIP 及历史初始化脚本保留在原位置，来源和对照结果见 [开发进度](docs/DEVELOPMENT_PROGRESS.md#阶段-02026-11-29)。
