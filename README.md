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

如果端口已占用，按脚本输出核对占用进程。如果 API 未就绪，检查 `storage/phase1/` 下的运行日志及项目 MySQL 状态。完整实测命令和结果见 [平台测试报告](docs/TEST_REPORT.md)。

## 开发文档

- [项目规则](AGENTS.md) 与 [现行开发计划](docs/DEVELOPMENT_PLAN.md)
- [需求索引](docs/PRD.md) 与 [35 节需求来源保留件](docs/PRD_ORIGINAL_35.md)
- [架构](docs/ARCHITECTURE.md)、[数据库](docs/DATABASE.md)、[API](docs/API.md)、[导航和 UI](docs/UI_DESIGN.md)
- [AI 模型](docs/AI_MODEL_DESIGN.md)、[执行引擎](docs/TEST_ENGINE.md)、[安全](docs/SECURITY.md)
- [实际环境](docs/ENVIRONMENT.md)、[开发进度](docs/DEVELOPMENT_PROGRESS.md)、[变更](docs/CHANGELOG.md)
- [环境配置模板](.env.example) 与 [忽略规则](.gitignore)

阶段 0 的原始 ZIP 及历史初始化脚本保留在原位置，来源和对照结果见 [开发进度](docs/DEVELOPMENT_PROGRESS.md#阶段-02026-11-29)。
