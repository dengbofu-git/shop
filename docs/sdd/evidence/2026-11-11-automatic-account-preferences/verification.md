# PROFILE-AUTO-20261111 账户偏好自动维护交付

后续状态：用户另行要求“应用”后，2026-11-11已核验本机迁移并开启自动维护、统一后台及实际接口验证，见[启用证据](../2026-11-11-automatic-account-preferences-activation/verification.md)。以下“默认关闭／未迁移”等描述保留原实现交付时点，不代表当前本地运行状态。

日期：2026-11-11。依据用户经“问答”chat转交的设计实施授权。实施位于主工作区原开发分支；context-cache工作区的独有WIP未切换、覆盖或回收。主项目已有SupportTask、支付、检索、导航等改动保留。本次不提交、不推送、不创建PR，不对业务库迁移，不启动实际偏好worker。

## 设计与结果

已实现[自动账户偏好规格](../../modules/ai-support/automatic-account-preferences.md)及[ADR0017](../../../adr/0017-automatic-account-preferences.md)所述默认关闭方案。ADR保持proposed，不把实现默认阈值、代理审阅或隔离测试当作生产策略确认。

成功提交的本人用户消息与outbox同事务写入；后台仅接收该轮脱敏原句，提取本轮增量like／hate及逐字quote。字段、PII、来源、长期性、极性、冲突和重复由程序验证。JSON／SSE在模型处理前记录服务器准入时间，避免跨咨询慢请求晚提交后覆盖较新纠正；时间、身份和来源不由模型或客户端决定。原预算口径仍走规则与原LLM，没有恢复NLI模型。

购买行为使用完成且有可靠支付时间的标准／试单／预售订单，先按结算组合并跨店子单；legacy同日支付合并，件数不增加复购次数。180天窗口，复购、短间隔与金额形成分级权重，单次大额仅弱信号。周期核对覆盖bulk update及现存退单／取消事实，空快照清除旧行为贡献；行为generation防旧快照回写。行为不会推断hate或给提取模型发送订单详情。

人工与聊天明确表达优先于行为，实际事件时间决定先后。人工提交字段具有时间屏障，已知删除项保留neutral，清空保留reset_at；旧未知候选也不能恢复被人工替换字段。旧三字段档案按原更新时间按需引导，DELETE保留原公共API的投影删除语义，独立State保留屏障。正负偏好、关键词和受控茶类别名按规范键合并，原value和quote不被翻译改写。

推荐只做软加权／降权；required与excluded的实际筛选不变。普通、分茶类和总价组合复用同一软排名，组合优化器使用共同偏移满足非负输入而不排除不喜欢的商品。本人偏好API与页面支持正负六字段，旧三字段PUT不清空未提交的新字段。

## 实际文件与版本

| 范围 | 新增／修改 |
| --- | --- |
| 状态、队列和审计 | ai_storage/profile_models.py、profile_service.py；models.py仅注册新模型；migrations/0005_auto_profiles.py |
| 聊天候选 | support_ai/profile_contracts.py、profile_extraction.py |
| 行为与worker | support_ai/profile_behavior.py、profile_worker.py、management/commands/profile_worker.py |
| 接入原应用 | support_ai/context.py、views.py、contracts.py |
| 软推荐消费 | support_ai/recommendations.py、bundle_recommendations.py、mcp_backend.py |
| 页面 | client/templates/buyer_support.html、client/static/js/buyer-support.js |
| 测试 | ai_storage/test_auto_profiles.py；support_ai/test_profile_extraction.py、test_profile_behavior.py、test_auto_profile_flow.py；client/tests/profile-preferences.test.js |
| 配置 | tea_saas/settings.py、.env.example增加默认false开关，实际.env未修改 |
| 正式文档 | README、自动偏好规格、ADR0017及索引、当前Agent／MCP规格、数据访问边界、catalog与feature-inventory |
| 版本 | support_ai 0.36.0、ai_storage 0.9.0、web 0.42.0、core 0.20.2，模块清单、版本说明与各changelog同步 |

上述共享文件为保留已有WIP后的本次增量；不能将其完整git diff当作本任务独有内容提交。可核验最终文件指纹见source-manifest.json。

## 数据迁移与兼容

仅新增本轮ai_storage.0005：BuyerPreferenceState、PreferenceUpdateJob、PreferenceAudit三表；不改旧BuyerMemory列，不回填或重写旧用户档案。历史0001—0004内容逐字与HEAD核对一致。

在专用、随机本地端口、tmpfs存储的pgvector PostgreSQL16容器中验证完整创建；另建test_profile_auto_upgrade，先前进至0004、写入合成旧三字段BuyerMemory，再只前进至0005，核对原行各字段不变、新三表为空。不回退任何数据库。临时测试库与容器均在收尾回收，未连接业务库。

新人工接口也维护删除屏障，因此**部署新代码前必须先授权并应用0005，即使自动开关保持false**。关闭自动处理后，人工删改仍保持屏障；不使用Redis作为唯一档案／队列事实。

## 最终验证

以下均为程序、替身模型和合成数据验证，没有真实模型调用，不代表提取语义准确率。

| 验证 | 结果 | 证据 |
| --- | --- | --- |
| 统一PostgreSQL联合回归 | 234/234，通过；Django检查0问题 | backend-tests.log |
| 前端脚本VM／Node回归 | 30/30，通过 | web-tests.log |
| 带旧三字段数据的0004→0005前进迁移 | 旧行不变，新增三表，无回填 | forward-migration.json、forward-migration.log |
| 迁移模型状态 | No changes detected in app ai_storage | migration-state.log |
| 模块归属 | 15个模块，工作区文件均有归属 | 本轮tools/module_versions.py check |
| 本次共享文件diff空白检查 | 通过 | 本轮git diff --check |

联合后端包括：自动存储48项（含真实PostgreSQL并发）、行为20项、提取25项、API／提交／worker／软排名集成27项，以及原预算、成本、推荐组合、SupportTask仓储/API和原客服114项。前端含六字段往返、DELETE不携带缓存值、失败不清输入，以及现有历史／任务选择／导航回归。

实际后端命令为：

```text
python -X utf8 -B manage.py test ai_storage.test_auto_profiles support_ai.test_profile_behavior support_ai.test_profile_extraction support_ai.test_auto_profile_flow support_ai.test_budget_scope_semantics support_ai.test_colloquial_budget support_ai.test_cost_control support_ai.test_bundle_priority support_ai.test_bundle_optimizer support_ai.test_task_repository support_ai.test_task_state_api support_ai.tests --settings=profile_pg_settings --noinput -v 1
```

profile_pg_settings仅用于本轮专用临时实例，基于tea_saas.pg_test_settings，AI_STORAGE_DB_ALIAS=default、禁用真实API，PROFILE_TEST_DB限定test_profile_auto_前缀；端口来自本轮专用Docker映射，不得复用该端口连接未知实例。前端实际命令：

```text
node --test client/tests/profile-preferences.test.js client/tests/support-history-restore.test.js client/tests/support-task-selection.test.js client/tests/buyer-support-navigation.test.js
python -X utf8 -B manage.py makemigrations ai_storage --check --dry-run --settings=profile_pg_settings --noinput
python -X utf8 -B tools/module_versions.py check
```

初始问题未隐藏：子任务早期合成username超真实11字限制，修正fixture后重跑；联合227项发现DELETE投影未物理删除，恢复原API语义并保留State；新增容量用例发现code/error_code契约不一致，修正为error_code。最终234项重新全过，不用先前失败或部分通过代替最终证据。本机保留阶段日志。

## 运行、限制及未执行项

- 自动维护仍默认false，业务库未迁移，原后端／MCP未因本任务重启；没有实际后台提取服务、模型付费调用、Git提交／推送／PR或生产部署。已撤销NLI资源保持撤销。
- 未来启用顺序：另行授权业务库备份及恢复核验→仅应用ai_storage.0005→部署／重启相应单一版本→授权启用SUPPORT_AUTO_PROFILE_ENABLED→单独运行profile_worker。默认轮询30秒、批次20；--once可用于有界检查，修复死信后--retry-dead只重排指定UUID并保留原身份、来源和累计操作次数。
- 未执行真实模型语义评测与浏览器视觉验收。程序守卫仅覆盖当前明确中英文支持域，复杂指代、讽刺和未知表达可能保守拒绝；不能把25项替身测试宣称为模型准确率。
- 当前SKU／SPU标签不冒充购时不可变分类。退款依据库内可核验状态；库内未反映的外部退款无法识别。单账户超过1000完成订单或10000商品项时报告snapshot_limit并跳过部分统计，旧行为仍衰减；未声称全量大账户即时一致。
- 内部500条上限包含neutral屏障；达到后明确409，不自动丢弃显式记录。keyword消费沿用商品名称匹配，不臆造未配置的口感属性。

本轮交付的是可审阅、已隔离验证的实现及默认关闭配置，实际启用和真实语义质量仍须单独完成。
