# 执行引擎设计
统一 TaskSpec（任务、租户、项目、版本、环境、节点、超时、资源限额、已审核步骤、目标授权）、StepResult（状态、起止时间、断言、错误分类、脱敏证据）、RunResult（终态、汇总、指标、证据）。Worker 获取凭据短期授权，取消/超时、心跳、失败清理；执行状态与用例结果分开；任务恢复不得重放非幂等操作。

| 引擎 | 机制 | 依赖/阶段 |
|---|---|---|
| API | Requests/HTTPX 发 HTTP，请求构造、变量、提取、断言；Pytest 导出及受控验证 | Python 项目依赖，无需 Postman |
| Performance | JMeter 受控生成 JMX，非 GUI 独立进程，JTL 解析与报告；Locust 预留 | JDK 已有，后续下载 JMeter |
| Web UI | Playwright 结构化动作，录制/回放、截图、Trace | Python 依赖及浏览器二进制 |
| Android | Appium Server + UiAutomator2 + ADB，设备独占、日志 | Android SDK、Appium、设备 |
| SQL | SQLAlchemy/数据库驱动，默认只读账号与查询白名单 | MySQL 驱动，其他后续 |
| 安全 | 经授权的用例/规则，目标范围、限流、审计 | 不默认执行主动扫描 |

JMeter 示例（仅本地授权测试）：`jmeter.bat -n -t test.jmx -l result.jtl -e -o report`。报告目录需为空或新目录。导入 JMX 需严格禁用任意脚本/插件执行，可靠隔离前只允许安全子集。按采样时间计算请求吞吐、分位数和错误率；事务 TPS 需事务采样，不能等同请求 QPS；资源指标仅从真实监控获取。性能任务与功能执行隔离。

跨模块编排：节点白名单、变量作用域、条件/循环限额、并行限额、失败停止/继续、清理、人工确认；性能测试作为隔离节点。Agent 后续支持认证、心跳、团队归属、能力标签及设备独占。首期用本地独立 Worker。


## 执行能力交付顺序（2026-11-29）

阶段 5 先闭合手工执行和 Bug 回归。阶段 8 引入持久化队列、Windows Worker 和 Requests/Pytest。阶段 9 接 JMeter，核对 JTL 原始样本、误差和指标口径。阶段 10 验收 Playwright 真实证据，阶段 11 验收 Android Appium/ADB 真实设备或模拟器。阶段 12 加入只读数据库断言、授权防御性核查及跨引擎编排，保留 Agent 协议扩展点。阶段 13 验证部署、故障恢复与整体性能。

任务失败、基础设施错误和业务断言失败分别记录，只有真实的步骤结果和证据用于报告。历史运行读取固定版本，保留取消、重试和人工批准记录。
