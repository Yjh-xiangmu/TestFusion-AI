# AI 模型网关设计
供应商：OpenAI GPT、Anthropic Claude、DeepSeek、Google Gemini、通义千问、GLM、Ollama、自定义 OpenAI 兼容服务。协议不同：各适配器按供应商当前官方文档实现，不能假定所有厂商使用相同 endpoint；第一批 GPT/Claude/DeepSeek/自定义，逐步扩展。模型 ID 由用户动态配置，不写死。

配置：名称、供应商、Base URL、Key（密文引用）、模型 ID、超时、最大输出 Token、可选参数、能力（结构化/流式/多模态）、启停、所属团队/个人/系统。连接测试、模型能力检查、管理公共模型、授权 BYOK、按任务分配、用户明确选用→团队任务默认→团队默认→管理员授权默认（无权限则拒绝）。备用模型仅在数据策略允许且用户授权时调用，避免未经授权跨供应商传输。

统一服务输入 TaskType、model_config_id、project_id、source_refs、sanitized_context、schema_version。输出结构化结果、来源/不确定项、使用量、耗时、状态。模型调用日志脱敏且限制访问；记录真实 Token（缺失标未知）。超时、429、有限重试、限流、取消。敏感文档外发需授权，模型输出不执行命令。Prompt 版本化，外部文档/日志视为不可信；不能覆盖安全策略。密钥不得出现在前端、日志、Prompt 或导出。

功能：需求分析、测试点、功能/接口用例、测试数据、自动化步骤/脚本导出、失败定位、Bug 草稿、回归推荐、性能分析、报告、重复/覆盖优化、项目知识问答。结构化结果 Pydantic 校验，预期结果缺证据标记待确认；用户确认后保存版本。AI 不自行改变业务断言、关闭 Bug 或判断自动化测试通过。任意脚本执行需要隔离沙箱，否则仅导出/白名单动作。


## 配置和 AI 功能分期（2026-11-29）

阶段 6 验收供应商适配、授权配置、密钥更新和脱敏、连接测试、超时与限流、使用记录。每种提供商的真实验收取决于对应授权凭据，本地模拟适配器的结果单独记录。阶段 7 验收 AI 草稿、Prompt 版本管理、结果预览与人工接受/驳回。保存来源、模型配置标识、模板版本、结构校验结果和审核人。未解决的业务规则列为待确认。

## 提前开放个人模型配置

用户可为自己的账号新增、更新或删除 OpenAI 与 DeepSeek 的配置。连接验证请求固定官方模型目录，检查保存的模型 ID 是否存在，记录验证时间和状态。关联的 API Key 以本机分环境密钥加密，接口仅返回是否已配置。[OpenAI 模型目录](https://developers.openai.com/api/reference/resources/models/methods/list) · [DeepSeek 模型目录](https://api-docs.deepseek.com/api/list-models/)

接口工作台已接入个人模型生成。模型输入包括方法、字段位置及类型、字段范围、文档响应码和用户填写的测试重点。置信依据来自导入规范或已观察的请求结构。模型返回结构化摘要、待确认项和用例草稿。后端约束模型只能提出已有字段的常规标量修改或鉴权缺失场景，未获文档支持的预期标为待确认。用户审核并采纳后保存用例，再单独触发执行。[OpenAI Chat Completions](https://developers.openai.com/api/reference/resources/chat/subresources/completions/methods/create) · [DeepSeek JSON 输出](https://api-docs.deepseek.com/guides/json_mode/)

数据库知识库导入与 SQL 草稿沿用 DeepSeek 默认思考模式。结构化调用超时时记录事件名、超时阈值、输入 JSON 字符数和请求编号。导入分段可由用户继续分析，写 SQL 返回可审阅的草稿。[DeepSeek 深度思考](https://api-docs.deepseek.com/guides/thinking_mode/)
