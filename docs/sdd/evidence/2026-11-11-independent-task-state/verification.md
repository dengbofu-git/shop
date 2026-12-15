# TASK-STATE-20261111 独立推荐任务实施验证

本文保留首次实施与默认关闭阶段的验证事实。后续授权迁移、启用、运行修复、真实模型及浏览器验收见[启用记录](activation.md)。

2026-11-11，Asia/Shanghai。实施于主工作区 E:/django/dadashop，分支 codex/core-local-ocr-wip-20261104，原 HEAD f02a2a5b177b230ea864b8ee2055a5275319a433。工作区原有支付、导航、RAG、启动等未提交改动全部保留。预算口径的独立NLI实验已于同日撤销，继续使用原有规则与LLM受限语义解析，见[撤销记录](../2026-11-11-budget-scope-restoration/verification.md)；不影响本任务实施内容。

## 设计与实现

正式规则见[独立推荐任务](../../modules/ai-support/independent-recommendation-tasks.md)，对外字段见[接口契约](../../modules/ai-support/capabilities/CAP-AI-003/api-contract.yaml)。本次使用数据库直接读取，后续需要时再增加已提交版本缓存，因此不存在任务缓存迟到写覆盖最新状态的路径。

新增 SupportTask 和 SupportConversation.active_task。DialogueState 支持 2.0 身份与任务版本，兼容 1.0 历史。规划器在现有完整规划调用中联合选择任务操作和条件增量，在绑定目标后合并。界面明确选择及当前槽位的规则路径继续使用受控快路径。同轮要求修改多个推荐转为业务澄清。

提交时锁定用户、会话和目标任务，检查会话及任务版本，统一保存任务、指针、轮次快照和 task_update。任务条件来源按本人、同会话的真实轮次定点读取，至多六个来源、6000 字符、24 小时，预算口径解释链保留两端真实来源。读取和切换不会延长原事实期限。过期的省略补充要求重新确认条件。

前端从偏好 GET 引导同版契约，然后恢复咨询。任务选择包含 UUID 和 expected_revision，成功提交后更新当前任务。JSON、SSE 和历史只返回公开摘要，不暴露完整任务条件来源。浏览历史及隐藏／恢复咨询不会切换任务。任务 UUID、会话及请求标识的受控投影避免被普通文本脱敏误改。

集成中修复了三条边界。SSE 线程退出时关闭本线程数据库连接，提交前后检查断开信号。推荐失败或被跳过时保存原有任务快照或空闲状态，避免下一轮按旧格式提升失败草稿。功能开关关闭时继续使用原规划调用接口。

版本为 support_ai 0.35.0、web 0.41.0、core 0.20.1。新增 support_ai.0005_independent_recommendation_tasks，历史迁移没有改写。

## 验证命令

运行时使用 .scratch/runtime-py313/Scripts/python.exe。测试入口为 .scratch/independent-task-state/run_isolated_tests.py，创建本机临时端口和内存数据盘的独立 pgvector/pgvector:0.8.7-pg16-bookworm 容器，测试后核对容器 ID 并停止，自动移除。不使用业务数据库或真实模型凭据。

    python .scratch/independent-task-state/run_isolated_tests.py support_ai.test_task_repository support_ai.test_task_binding support_ai.test_task_state_api support_ai.test_semantic_planning support_ai.test_planning support_ai.test_budget_scope_semantics support_ai.test_broad_recommendation support_ai.test_initial_budget_evidence support_ai.test_colloquial_budget support_ai.test_streaming.StreamProtocolTests support_ai.test_streaming.StreamingChatTests support_ai.test_streaming.ProviderStreamTests support_ai.test_mcp_data
    python .scratch/independent-task-state/run_isolated_tests.py --migration-check

最终 146 项测试全部通过，用时 9.693 秒。数据库测试通过真实 PostgreSQL 执行新增迁移，覆盖创建、分离、切换、取消、实际双线程竞争、陈旧版本、幂等、回滚、跨用户／跨会话拒绝、六轮以外证据和预算解释链、来源过期、旧格式按需提升、失败草稿及 JSON／SSE／历史入口。模型使用结构化替身。

迁移一致性结果为 No changes detected in app 'support_ai'。前端 42 项测试通过，日志为 .scratch/independent-task-state/frontend-tests.log，包含任务选择、历史恢复、导航、卡片和采购车入口。JS 语法、API YAML 解析、versions JSON 及 git diff --check 通过。

本机原始日志与容器回收证明位于 .scratch/independent-task-state/isolated-postgres.log、test-resource-result.json、migration-check.log、migration-resource-result.json。

## 覆盖与运行边界

T01–T14、T16–T24 分别在仓库、规划及 API 测试中验证。T15 采用数据库直接读取，缓存故障／迟到写场景属于后续缓存实现验收。SSE 使用真实 Django 流式视图及合成传输，前端使用 Node DOM 替身，未对启用后的页面进行浏览器视觉验收。测试不代表真实自然语言任务选择准确率、模型时延或成本结论。

SUPPORT_TASK_STATE_ENABLED 默认为 false。本轮没有执行业务库迁移、后端重载、默认启用、真实模型评测、提交、推送或 PR。新 ORM 包含 active_task 列，加载新代码前仍需要完成新迁移，关闭功能开关不替代数据库结构准备。临时 PostgreSQL 容器已回收，测试原始材料保留在主工作区忽略目录，原有 worktree 未改动或回收。
