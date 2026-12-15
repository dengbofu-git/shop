# 撤销独立预算口径分类模型并核验原路径

2026-11-11，Asia/Shanghai。依据用户“去除分类模型设计，恢复原有路径”的明确要求执行。本次只撤销独立NLI实验；保留其他任务已有的支付、检索、导航和独立推荐任务改动，不执行Git回退。

## 业务路径

独立模型从未导入业务调用链，本次无需回退业务源码或重启后端。当前源码实际使用：

1. 当前有效推荐为pending且缺少budget_scope时，先验证原条件与来源。
2. 精确短答由budget_scope_reply走确定性规则。
3. 其他候选短答由现有配置LLM的with_structured_output(BudgetScopeDecision)结合当前问题解析。
4. 纯口径回答只确定unit／total；uncertain继续澄清；包含其他要求时把完整原句交给原语义规划器。

保留BudgetScopeDecision、scope_only_candidate、192输出Token的scope阶段及原有成本控制。源码和历史测试中已有的classifier字样指这项结构化语义任务，不能据名称删除原有功能。业务源码、运行配置、README、依赖和SDD核验未发现独立mDeBERTa、19082分类端点或NLI阈值的实际接入。

## 实验退出

- 独立方案、服务实现和评测脚本所在的两个活动目录已移除：`.scratch/budget-scope-classifier-ab/`及`.scratch/budget-scope-classifier-v2/`。
- 删除前分别封存79和194个文件，ZIP逐文件哈希、条目集合、CRC检查通过；删除前重新比对源文件哈希，拒绝重解析点，且限定在上述两个准确绝对路径内。
- 原始设计、测量、费用账本及失败结论仅保存在本机`.scratch/budget-scope-retirement-20261111/archives/`的历史ZIP中，不再作为可运行方案或启用依据；未重置历史费用账本。
- 已删除专用停用容器`tea-saas-scope-classifier-eval`、专用镜像`tea-saas-scope-classifier-eval:cpu-v1`、临时别名`tea-saas-scope-base:1bcd72b47e2f`、专用模型卷`tea_saas_scope_classifier_eval_models`及空网络`tea_saas-scope-classifier-eval_default`。
- 删除前验证专用卷没有其他容器引用、网络没有连接。共享重排镜像`dadashop-reranker-reranker:latest`及其既有容器、模型和网络保留，未启动或停止原重排服务；未使用prune或强制删除镜像。

本地恢复清单保存在同目录retirement-manifest.json。它是被撤销实验的历史备份，不是另一套有效设计；不提交模型权重、原始实验目录或本机恢复ZIP。

## 验证

对当前真实业务源码执行39项定向测试，全部通过：

- SemanticScopeUnitTests：9项。
- ColloquialBudgetTests：12项。
- ProviderBudgetTests：11项。
- RequestIsolationTests：7项。

执行脚本：`python -X utf8 -B .scratch/budget-scope-retirement-20261111/verify_original_route.py`。使用support_ai.test_settings、模型替身和MockTransport，并主动禁止数据库建立连接；未调用真实模型或业务库。测试前后对涉及的8份业务源码及测试文件做SHA256核对，内容一致。日志与摘要见本目录original-route-tests.log和original-route-tests.json。

覆盖精确规则、非字面／否定／英文短答、不确定澄清、新金额及附加条件不丢失、无pending不触发口径阶段、无效输出拒绝、192 Token与关闭thinking、整轮预算及请求隔离。此结果是定向回归，不冒充全量应用、浏览器或真实模型验收。

本次不修改业务实现，不涉及数据库迁移、模块升版、提交、推送、PR或部署。
