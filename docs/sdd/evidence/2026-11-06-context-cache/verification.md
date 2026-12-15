# 近期工作记忆缓存验证

2026-11-06，Asia/Shanghai。开发分支 codex/support-ai-context-cache 基于 main 0127466829e1c39c65de30f7cbdc244efdf3637c，support_ai 0.35.0。当前基线独立于 RAG 补查 MR。

## 设计与结果

- 同买家、会话、revision 和格式版本按需填充签名 JSON。PostgreSQL 继续校验会话归属和 revision，负责幂等和问答／任务状态提交。命中不读取近期 SupportTurn，也不重跑投影。
- 保留原 24 小时／6 轮／6000 字符和脱敏引用。非空条目最多 5 分钟，同时不晚于最早保留轮次的 24 小时边界；无可用轮次最多 15 秒。缓存不续期，无法容纳投影不当成空结果缓存。
- 检查提交后新键、读取命中期间并发取消、回源读完后并发提交、迟到旧键、回滚不填充、缓存错误或版本无效回源、跨买家／会话隔离、已删除会话在 MCP 查 Redis 前拒绝，以及终端预览保持内存历史。选择方案等额外业务校验继续走已有查询。
- 本地规则导航与重置命令位于原工作区独立改动中。已源码核对导航使用共享 recent_context，重置只扫描订单位置映射。没有合入这些改动或执行重置。隔离测试通过删除合成会话验证旧工作记忆不能再次授权读取。

## 隔离验证

使用 Python 3.13、一次性 PostgreSQL 16（pgvector 镜像）和 Redis 7.4.5，Redis 用专用临时容器的 DB 4，通过 CONTEXT_TEST_REDIS_URL 指向回环地址随机端口。Django 使用合成配置，MCP 使用协议替身，模型不访问外部服务。

    python -X utf8 -B manage.py test --settings=tea_saas.pg_test_settings --noinput -v 1 support_ai.test_context_cache support_ai.test_mcp_data support_ai.test_budget_scope_semantics support_ai.test_bundle_intent_boundary support_ai.tests support_ai.test_stream_connection_cleanup

88 项全部通过，其中缓存定向用例 13 项，Django 系统检查无问题。首次 PostgreSQL 运行的 13 个新增用例在夹具准备阶段因合成账号名超出 11 字符约束失败，调整账号名后重跑全部通过。一次性数据库及两个测试容器均已回收。

检查了模块归属、Python 语法和 Diff 格式。未对真实流量做延时基准，未在生产或现有本机运行实例启用。无新增 Migration。
