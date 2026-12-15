# TASK-STATE-20261111 后续修复与验证

2026-11-11，主工作区 `codex/core-local-ocr-wip-20261104`，HEAD `f02a2a5b177b230ea864b8ee2055a5275319a433` 上的未提交增量。用户授权修正[真实新问句测试](live-browser-test.md)中的失败与展示问题。support_ai从当前工作区0.36.0增至0.36.1，保留自动偏好及其他既有工作；本轮不提交、推送或创建PR。

## 修复边界

1. 已有商品的详情／推荐理由追问与纯切换分支分开。先验证本人同咨询的任务，再验证已保存结果的任务身份、轮次、方案和商品位置。无有效商品引用、跨任务引用或越界位置不能绕过验证。读商品不会修改推荐条件或任务revision。
2. “一套”不能独立支持`composition=single`。仅在当前原话及引用均符合受限套餐语法时撤去模型错误增加的单款条件，保留预算、币种、类别。真实款数、同种、不混配及未知附加条件、伪造来源均不通过该纠正消除。取消后另建仍使用新任务UUID，不复活旧任务。
3. 提交前脱敏保留严格小写32位十六进制追踪元数据。JSON、SSE、历史及幂等回放一致；自由文本中的号码和无效标识仍脱敏。已有历史损坏标识不猜测修复。
4. 标题按当前茶类与预算生成。新建／真实变更保存；旧行读取只做投影，不写库、不改revision或TTL。按显示标题定位旧任务最多检查本人同咨询50项有效任务，模型仍最多看到5项／4000字符。
5. 制作“差别”纳入双对象覆盖。检索关键词缺口交给最终引用核验，旁支草稿被拒绝不再自动产生“其余部分资料不足”尾注。真实未找到／未核实的要点仍具体说明。未扩大ReAct调用预算。
6. 结果任务身份仅由程序及数据库建立，所有模型历史入口统一递归去除任务UUID、revision及私有来源绑定字段。模型继续看到临时目录引用与业务结果，不获得数据库授权。
7. 已绑定任务的纯重新执行可由服务器提供空购买增量，再复用原合并和来源核验，不要求模型复制旧条件。带修改、清除、商品引用、款数变化或混合任务时不走此分支。唯一一次控制补正的schema锁定原操作和已核实目标，并限制兼容action，后置校验继续执行；不会把错误create自动改成use。

## 本地程序验证

最终一次统一PostgreSQL定向回归 **239项全部通过**，Django检查0问题；不是全项目回归。使用一次性PG16／pgvector、随机本地端口与tmpfs，全部迁移仅在合成测试库执行。容器`tea-saas-task-state-pg-20261111`、ID `4679fe0aab78099a5a72730e76f91584f94bd5f6cda6c6a2f00246777077b7ae`运行完已正常回收。

```text
.scratch/runtime-py313/Scripts/python.exe .scratch/independent-task-state/run_isolated_tests.py support_ai.test_task_repository support_ai.test_task_binding support_ai.test_task_state_api support_ai.test_task_mcp support_ai.test_task_control_repair support_ai.test_task_result_followups support_ai.test_task_package_word support_ai.test_initial_budget_evidence support_ai.test_model_context support_ai.test_task_projection support_ai.test_grounding_limitations support_ai.test_answer_coverage support_ai.test_rag_coverage support_ai.test_bounded_rag_retry support_ai.test_grounding support_ai.test_mcp_data support_ai.test_task_metadata support_ai.test_semantic_planning support_ai.test_task_tools support_ai.test_approximate_budget support_ai.test_task_rerun
```

原始日志：`.scratch/independent-task-state/isolated-postgres.log`；资源收据：同目录`test-resource-result.json`。该命令内部执行`manage.py test --settings=tea_saas.pg_test_settings --noinput -v 2`。此前188／55／228／234项与纯测试是阶段结果，包含重叠，不与最终239相加。

覆盖包括真实JSON／SSE提交、历史回放、幂等、任务归属、并发版本、跨任务拒绝、旧标题只读投影、预算不串、套餐长引用及反例、失效来源、RAG覆盖／补写／缺项与业务事实保护。

## 真实模型诊断

只发送新编问句和硬编码合成上下文到当前DeepSeek服务，不发送真实买家历史、偏好或订单。第一次诊断3次调用分别复现“商品引用被纯切换拒绝”与“套餐词被误提取为单款且引用补正未能消除”的失败；修复后两条各1次调用均通过规划。合计5次调用，原始结构化计划及usage保存在`.scratch/independent-task-state/repair-20261111/synthetic-plans.jsonl`。

这确定了可复现的同型问题；旧失败请求没有保留原始结构化输出，不能据此声称其当次模型输出逐字段完全相同。规划层通过也不能代替完整工具与浏览器验收。

## 完整验收中的新发现

第一批隔离HTTP实测D1“大概600块”被抽成同额`price_min=price_max=600`；D2补充总价后成为`budget_min=budget_max=600`。两款合成乌龙已正常入候选，单价68与108元，整数购买数量无法恰好合计600元，因此工具正确返回硬区间无解；596元本可满足未设下限的预算。这是金额证据未区分约数与硬下限的问题，不是库存夹具缺失或求解器加总错误。

本次最小修复只处理当前原话中的明确约数／单一金额及可信当前证据，撤去模型错误增加的同额下限。真实最低额、范围、正好等额和历史／记忆证据不清理。旧咨询不回写，复测采用新合成咨询；第一批结果保留在`full-http.jsonl`。

测试脚本首轮曾误从历史轮次顶层读取request_id，首问已提交但脚本中断。修正为读取response.request_id后，使用原request_id幂等恢复首轮，没有再次调用模型；该行不把恢复请求耗时当首轮模型耗时。准备阶段还发现默认迁移会创建admin账户，放宽了仅针对已知种子账号的夹具断言；这些测试工具错误与应用失败分别记录。

## 业务启用与完整链路

正式入口只读预检发现另一任务新增的`ai_storage.0005_auto_profiles`尚未应用，因此未直接停止旧服务或绕过门禁。用户本轮单独授权业务库备份、恢复核验、仅新增三表并重启；本轮迁移时`SUPPORT_AUTO_PROFILE_ENABLED=false`。

完整自定义备份`business-full-20261111T082555Z.dump`为1,568,167字节，SHA256 `95fc8b458f94e184da17d0a32d42c2481f0fc41d344e0864321580f49e98b6bc`，保存在`.scratch/independent-task-state/repair-20261111/activation/`。在独立PG16实际恢复，81张表、8518行、69条序列与导出快照全部一致。目标库`tea_saas_unified_20261102`及集群`7695676255368507431`经守卫核实，只应用`ai_storage.0005_auto_profiles`，三新表当时为空。旧业务内容不变，正常新增3条contenttypes、12条权限、目标迁移记录及对应序列递增；不回写旧快照、不回退业务库。

本轮08:43:27 UTC正式重启就绪时Web35188、MCP39336、launcher34544，保留唯一库存watcher34520，任务开关true、自动偏好false、profile worker为0。对应210文件启动前后指纹一致，`backend.py --check`通过。精确收据为上述activation目录的`backup-verified.json`、`post-migrate-metadata-verification.json`、`restart-verification.json`和`resource-cleanup-verification.json`。

随后发现另一用户chat“功能补全”也获得自动偏好启用授权。用户在本chat明确允许协调及交接重启，已将迁移收据和最终源码指纹交给该chat，避免重复迁移和开worker。**最终业务统一启动及自动偏好true由该chat负责，08:43的false不是交接后的当前状态。**其证据见[自动偏好启用验收](../2026-11-11-automatic-account-preferences-activation/verification.md)，此前[实现证据](../2026-11-11-automatic-account-preferences/verification.md)保留原时点。本chat交接后不再重启8000，不覆盖其运行配置。

### 完整真实模型结果

使用UUID `e82310421eb74037b7cf848ae6ec5e7d`所属的独立tmpfs PostgreSQL、Redis及正式Web8769／MCP18083，合成账号无真实偏好或历史，12款合成茶商品、4条合成知识片段。浏览器8770仅用测试代理将原`init.js`硬编码8000改成同源，其他页面和API转发正式后端；生产前端源码没有因此改写。**这验证完整模型／工具／提交／页面行为，不代表生产知识库所有主题或真实用户偏好已评测。**

分阶段修复后，12条自然问句和2次选择均有通过证据，成功场景共13次模型调用。并非一轮无失败：最初约数误下限D2失败、后续D9控制冲突失败均原样保留。D9硬编码诊断另1次调用复现了错误新建并带历史条件，未将此错误自动接受。诊断、失败和补正均不计为成功样本；整轮保守额度使用30，不能当成实际账单调用数。正式原句、回答、工具、耗时、trace、源码哈希与边界见[结构化结果](repair-results.json)。

| 场景 | 最终结果 | 模型调用 |
| --- | --- | --- |
| D1 乌龙茶大概600元 | 先确认单价或总价，金额保留，无伪下限 | 1 |
| D2 总的，一套加起来 | 600元上限，2款7件596元 | 1 |
| D3 另选绿茶250元以内 | 新任务，2款3件228元，乌龙保持 | 1 |
| D4 制作差别 | 分别回答绿茶／乌龙工艺，无泛化尾注、无品种／成分跑题；焦点不变 | 3 |
| D5 乌龙改450元 | 仅该任务改变，2款5件420元；绿茶250不变 | 1 |
| D6 第二款理由 | 准确解释SKU8岩韵乌龙，未更改条件、版本或TTL | 1 |
| D7 同时改两套 | 具体澄清只操作一项，未修改条件 | 0 |
| D8 先改绿茶300元 | 2款4件280元，乌龙450不变 | 1 |
| U1／U2 任务选择 | 焦点切换，版本及TTL不变，无商品查询 | 0／0 |
| D9 按乌龙原要求再给一次 | 复测通过，仍450元／revision3，2款5件420元 | 1 |
| D10／D11 取消 | 绿茶revision3、乌龙revision4，均cancelled，焦点清空 | 1／1 |
| D12 重新推荐700元以内 | 新UUID、revision1，2款8件664元；两项旧任务保持取消 | 1 |

D9实际sequence14，茶类来源sequence1、预算／币种／口径来源sequence5，均已在最近6轮之外，定点来源复验通过。所有成功方案的单价、正整数件数、可售数量、小计、合计、预算上限及正文／卡片一致通过；全部保存trace为合法32位格式。

浏览器实际登录、打开历史、两次切换、保留未发送草稿及Enter发送理由追问通过。另3次页面提交为切换0次／0次模型、商品理由1次；准确解释当前绿茶方案第二款SKU2翠岭毛峰。数据库审计确认任务revision／TTL未变。最后重载恢复页面显示新700元任务及旧450／300元任务已取消，而非从旧历史恢复错误焦点。[商品理由与当前标题截图](repair-browser-explanation.jpg)。

本轮未进行商品购买、支付、真实用户历史回放、生产部署或Git提交／推送。单件预算、全部语言及知识主题没有追加穷举测试，不能把小样本结果称为总体意图准确率。

### 最终运行与资源收尾

“功能补全”交接后的收据已只读核验：`.scratch/profile-auto-20261111/activation/runtime-receipt.json`于08:56:44 UTC记录Web39340、MCP39108、launcher5888、库存清理39200、profile40340；每端口唯一，MCP2工作进程，偏好worker就绪，知识worker运行且使用同一只读源码。运行配置任务开关及自动偏好均为true。该chat的`live-probe.json`确认页面200、本人偏好投影及鉴权通过；其最终265项联合回归通过，冻结源码hash与本轮D9补丁一致。265与本轮239有重叠，不相加。自动偏好真实抽取和API验收由该chat独立记录，不能并入本轮13次模型调用。

本轮合成验收资源已按精确UUID／PID创建时间核对后全部回收：PG容器`17b3d850da192ec2e787c5576f11ba3bab0332e960ca01e9d56dc0bdedcb46b1`、Redis容器`669347874a4fd935f07e0e7e0275fd6840bb21952b2587f05dd8ff266343fc1a`均正常移除，8769／18083／8770／17818／23116已释放，业务8000仍运行。收据为`.scratch/independent-task-state/repair-20261111/isolated-cleanup-receipt.json`；脚本、失败及成功证据保留，正式截图与结构化结果不依赖临时库继续运行。
