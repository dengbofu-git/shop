# 客服改动整合交付验证

日期：2026-11-11。此次只交付用户确认的“本 chat 全部客服改动及必要依赖”，并按追加授权修复数据导入对新增任务关联的兼容。原工作区及其他任务原样保留，业务库、运行服务与外部模型均未操作。

## 交付对象与主干整合

- 来源 HEAD：`f02a2a5b177b230ea864b8ee2055a5275319a433`，以交付前保存的授权文件快照为来源。
- 整合主干：`b9dd04ddc78133d2cd9577b7bd596714a60410e5`。最终提交 SHA 记录在 PR 的验证段与本地交付收据，测试源码指纹与最终提交另行核对。
- 版本：support_ai 0.37.0、web 0.42.1、core 0.20.4、ai_storage 0.9.2（新增导入安全回归）。保留主干已经交付的账户偏好、队列提交及不确定性表达，不混入支付、登录、OCR、容器启动等其他本机改动。
- 交付独立推荐任务及精简切换入口、商品理由与任务重跑修复、宽泛推荐委托、预算语义修复、精准订单及固定导航、RAG 回答已有证据覆盖修复。历史模型与浏览器证据保持原始失败和分阶段修复，不作为本次整合树的新增真实模型验收。

## 新任务关系与离线导入

SupportTask.conversation 与 SupportConversation.active_task 形成可空回指。原导入器对任何表循环都会拒绝，完整回归真实发现此问题。此次只为模型元数据确认的这一可空回指增加明确两阶段处理：Conversation 先以 NULL 导入 active_task，任务记录插入后在同一个 PostgreSQL 事务中恢复原指针，再执行既有约束检查、全表内容哈希验证及准备令牌消耗。原外键、锁、基线守卫与失败回滚保留；未知循环仍拒绝。

测试覆盖有效的非空互指归档往返、悬空引用整笔回滚、普通有向无环顺序、未知循环拒绝以及既有并发写入守卫。新增关系没有以关闭外键或放宽完整性校验的方式处理。

## 本次隔离验证

环境：Python 3.13、pgvector/pgvector:0.8.7-pg16-bookworm，任务独占 tmpfs PostgreSQL、随机本机端口及 locmem 缓存。连接前验证实例标识，模型地址及密钥固定为不可用的合成配置，真实模型调用 0 次。完成后按容器 ID 与归属标记核验并回收临时实例。

1. `python manage.py test support_ai ai_storage tools.tests.test_database_transfer --settings=tea_saas.pg_test_settings --noinput -v 1`：Ran 816 tests in 44.356s  OK (skipped=26)。
2. `python manage.py check --settings=tea_saas.pg_test_settings`：通过。
3. `python manage.py makemigrations support_ai --check --dry-run --settings=tea_saas.pg_test_settings`：通过，无遗漏迁移。
4. `get_template('buyer_support.html')`：在隔离配置中编译通过。
5. `node --check client/static/js/buyer-support.js` 及 `buyer-support-stream.js`：通过。
6. `node --test client/tests/support-task-selection.test.js client/tests/support-history-restore.test.js client/tests/profile-preferences.test.js client/tests/buyer-support-navigation.test.js`：37 项通过。

整合首轮原为 806 项，5 失败／6 错误／26 跳过，失败记录保存在本地交付材料：5 个合成账号夹具超出真实字段长度、5 个 RAG 子用例需适配新增目标证据契约、1 个离线导入循环错误。夹具适配保留断言及主干不确定性用例，导入错误按用户追加授权修复后重测。没有删除测试掩盖失败。

## 启用与验证边界

- 新增 `support_ai.0005_independent_recommendation_tasks` 仅在上述隔离 PostgreSQL 经过创建及测试；历史迁移原文保持不变。本轮未迁移业务库。
- 新 ORM 字段在加载代码前即要求目标数据库完成迁移，关闭 `SUPPORT_TASK_STATE_ENABLED` 也不能省略迁移前置。仓库默认开关仍 false，启用须独立核验目标环境。
- JSON／SSE／历史与同版前端契约一并交付；新任务模式使用 recommendation-tasks-v1，基础模式 focused-query-v1。旧客户端不匹配时明确拒绝，不能无声混用旧对话状态。
- 本次没有在最终整合树重新执行真实模型、业务库浏览器或支付验收，既有合成实测链接仅说明其历史范围。部署、业务迁移、开关启用与 PR 合入均不属于本次已执行动作。
- 推送前还需最终提交对象的 Git policy 门禁及最新 main 同步；实际命令和结果写入 PR。本地原现场保留；PR 未合入时，隔离工作区与分支记为 waiting-merge。
