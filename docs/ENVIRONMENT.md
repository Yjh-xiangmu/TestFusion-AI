# Windows 环境与安装计划
以下为用户提供，尚未在本机实际检测：JDK 21、Maven 3.9.11、MySQL 8.0.26、IntelliJ IDEA 2022.3.3、Node.js v22.21.1、Navicat、微信开发者工具、Python 3.10、PyCharm 2022.1.3。项目根目录 E:\TestFusion AI。

## 先检查（PowerShell）
```powershell
Get-Location
python --version
python -m pip --version
node --version
npm --version
git --version
java -version
mvn -version
mysql --version
Get-Command python,node,npm,git,java -ErrorAction SilentlyContinue
```
MySQL CLI 未在 PATH 不等于数据库未安装；检查服务及实际连接，使用单独项目账号/schema，不获取或提交用户真实密码。

## 需要的额外依赖（按阶段）
- Git：如缺失建议安装，https://git-scm.com/download/win 。
- 基础：Python venv、FastAPI、Uvicorn、SQLAlchemy、Alembic、PyMySQL、Pydantic、认证/哈希及测试库；用兼容版本锁定。前端 npm 项目依赖（Vue/Vite/Element Plus 等）；现有 Node 是否兼容所选 Vite 版本由实际安装/构建核验。
- AI：HTTP 客户端或厂商 SDK，所选模型有效 API Key；不需要提前购买或配置。
- API：requests、httpx、pytest、jsonpath-ng、JSON Schema 验证；无需 Postman。
- JMeter：官方 https://jmeter.apache.org/download_jmeter.cgi ，安装后校验 Java 与 JMeter 版本兼容。压测模块才需要；不提前安装。
- Web UI：`python -m pip install playwright pytest-playwright`，`python -m playwright install chromium`（在锁定兼容版本后执行）。官方 https://playwright.dev/python/docs/intro 。
- Android：Android SDK/Platform-Tools (ADB)、Appium Server、UiAutomator2 driver、Appium Python Client、Android 真机/模拟器，Appium Inspector 推荐。https://developer.android.com/studio 和 https://appium.io/ 。按所选 Appium 版本核对 Node/JDK/SDK 要求，必要时升级 Node；不要假定现有版本一定兼容。iOS 非本机首期目标。小程序后续核对微信开发者工具官方能力。
- 部署/扩展：Docker Desktop、Redis/Linux Worker、Nginx、监控等按需。第一版 Windows 使用 MySQL 队列 + 独立 Worker；不依赖原生 Windows Celery。
- Python 3.12 可作为升级备选，不强制卸载 3.10。Maven/IDEA 非 Python 后端必需。

任何全局安装和环境改动先说明目的、版本、来源和影响并征求确认。开发时实际记录命令、版本、缺项和验证结果。


## 本机实查（2026-11-29）

| 项目 | 实际观察 |
| --- | --- |
| 系统、路径 | Windows 10 家庭中文版 22H2，19045.7846。E: 及 `E:\TestFusion AI\` 可读，目录为本机实体目录 |
| Java、Maven | Java 与 javac 21.0.8，Maven 3.9.11。当前 `JAVA_HOME` 未设置，Maven 打印版本并以 0 退出，另有 “Access is denied.” 提示，按需复核 |
| Node、npm | Node 22.21.1，`npm.cmd` 10.9.4。PowerShell 优先显式 `npm.cmd` |
| Python、pip | Python 3.10.6，pip 25.1.1，另有 Anaconda 3.9。项目须显式绑定选定解释器 |
| Git、JMeter | Git 2.38.1.windows.1。已发现 JMeter 5.6.3，并核对安装 JAR 的版本。阶段 9 再验 CLI 和 Java 配合 |
| MySQL | 客户端和服务器二进制均 8.0.26。MySQL80 服务运行。对 `127.0.0.1:3306` 得到 MySQL 8.0.26 握手，未用凭据认证或执行 SQL。3306 监听各接口。独立禅道实例使用 3309，保持原配置 |
| IntelliJ IDEA、PyCharm | IDEA 2022.3.3。PyCharm 安装登记 2022.1.3，产品元数据及二进制实为 2022.1.4 |
| Navicat、微信开发者工具 | Navicat Premium 15.0.17，微信开发者工具 1.06.2504060 |
| Android 和 Locust | PATH 当前未发现 ADB、Appium 或 Locust，未设置 Android SDK 环境变量。未验证设备与全盘其他安装 |

### 兼容性和依赖安装时机

- 阶段 1 在项目本地建立 Python 虚拟环境和 npm 锁文件。Node 22.21.1 符合 Vite 当前文档中的 22.12+ 条件，最终以选定版本和实际构建为准。[Vite 官方指南](https://vite.dev/guide/)
- Python 3.10 已结束上游维护。当前 FastAPI 和 SQLAlchemy 最新包元数据要求 Python 3.11+，Alembic 元数据仍接受 3.10。阶段 1 优先评估获准的受维护项目解释器。若使用现有 3.10 进行本机开发验收，先解析可安装的完整依赖树并锁定，运行构建与测试，部署前重新验收受维护版本。[Python 版本状态](https://devguide.python.org/versions/) · [FastAPI](https://pypi.org/project/fastapi/) · [SQLAlchemy](https://pypi.org/project/SQLAlchemy/) · [Alembic](https://pypi.org/project/alembic/)
- MySQL 8.0 已结束上游维护。原机 8.0.26 用于获准的本地阶段 1 验收，阶段 13 在企业部署前协商受支持版本。项目库连接采用最小权限，实际认证和迁移在阶段 1 测试。[MySQL 发行说明](https://dev.mysql.com/doc/relnotes/mysql/8.0/en/)
- 阶段 6 才安装选定模型客户端并配置授权密钥，阶段 8 安装 Requests/Pytest 等项目依赖，阶段 9 核查已安装 JMeter，阶段 10 准备 Playwright 和浏览器，阶段 11 准备 SDK、ADB、Appium 和设备。Locust 和 Redis 按后续需求评估。
- 阶段 0 本轮只核查环境，不安装软件、不更新系统 PATH、不修改数据库。

## 阶段 1 环境复核（2026-11-29）

| 项目 | 实际环境 |
| --- | --- |
| 项目根目录和 Git | `E:\TestFusion AI` 可访问。开工时目录无 `.git`，`git status --short --branch` 返回当前目录不是 Git 仓库 |
| PowerShell | Windows PowerShell 5.1.19041.7844，工作会话 PowerShell 7.6.9 |
| 后端工具 | 已有 Python 3.10.6 / pip 25.1.1；使用项目的 `backend/.venv`。阶段 1 在本地验收环境保留现有解释器 |
| 前端工具 | Node.js 22.21.1、npm 10.9.4，用户端和管理端各自维护 package-lock.json |
| MySQL | 现有 `E:\mysql\MySQL\MySQL Server 8.0\bin\mysqld.exe` 为 8.0.26，3306 有服务。开工时 3307、8000、5173、5174 可用 |
| 浏览器 | Chrome 158.0.8127.38。阶段 1 浏览器验收复用本机 Chrome，预检可无头启动和读取页面 DOM |

Vite 所需的 Node 版本见 [官方指南](https://vite.dev/guide/)。项目数据目录初始化使用 MySQL 官方二进制和 [初始化流程](https://dev.mysql.com/doc/refman/8.0/en/data-directory-initialization.html)。Python 3.10 的维护状态见 [Python 官方版本说明](https://devguide.python.org/versions/)；企业试点前需针对受支持环境另行验收。

阶段 1 本机安装锁定 FastAPI 0.162.5、Uvicorn 0.54.0、SQLAlchemy 2.0.58、Alembic 1.20.1、PyMySQL 1.2.4。`backend/requirements.lock` 固定完整依赖树。两个前端锁文件均解析到 Vue 3.5.46、Vue Router 4.6.5、TypeScript 5.9.3、Vite 7.3.8、Element Plus 2.14.9、Lucide Vue 1.82.0。Lucide 的现行 Vue 包名是 `@lucide/vue`。[Lucide Vue 官方文档](https://lucide.dev/guide/vue)
