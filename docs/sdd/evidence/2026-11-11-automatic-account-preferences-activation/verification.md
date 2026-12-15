# 自动账户偏好本机启用

日期：2026-11-11。任务：PROFILE-AUTO-ACTIVATE-20261111。用户在实现交付后明确要求“应用”。仅授权本机备份、迁移、开关、统一重启及验证；未提交、推送、创建PR或部署生产。主工作区为`E:/django/dadashop`，保留原开发分支与并行任务增量，未改动context-cache工作区的独有WIP。

## 备份、迁移接管与原数据保护

本chat对业务PostgreSQL执行一致性导出快照及原生custom备份，归档保留owner/ACL。在临时tmpfs容器实际恢复，80张可枚举应用表、8517行完整内容摘要一致；恢复采用`--no-owner --no-acl`，本轮证明内容可恢复，不宣称账户／权限灾备已验收。备份留在主工作区私有忽略目录，不提交客户数据。

随后在恢复实例仅前进应用`ai_storage.0005_auto_profiles`，原80表全部旧行不变，新三表为空；额外仅1条migration、3条contenttype、12条permission。源库名、PostgreSQL集群身份及备份SHA在执行前后分别核对。

并行“主项目”chat也已获得同一迁移的独立用户授权，并在本chat切换前完成业务迁移。发现后明确交接重启控制，**本chat没有重复应用迁移或恢复旧快照到业务库**。接管其迁移及post_migrate收据，再于08:50 UTC停写窗口独立比较本chat原备份的80表8517行，旧内容全部一致。只对Django元数据排除已确认的新增ID（migration原65、contenttype原75、permission原300），没有排除或修改业务行。迁移后无待应用项、新三表为空。

另一chat备份口径为81张表、8518行；逐项核对表名后，差异仅为非默认schema的`tea_saas_transfer.receipt`原迁移收据表及其1行，本chat的Django默认应用表枚举不包含它。该表由另一chat完整备份及迁移保留收据覆盖；两份口径分别保留，不把数量差异当作数据丢失或回写理由。

具体收据：`backup-receipt.json`、`restore-migration.json`、`migration-receipt.json`。本机原生归档为`.scratch/profile-auto-20261111/activation/backups/before-profile-0005.dump`，SHA256 `ee7046f52ad592fa21348cf99122a38d7cb5348880d933605f89a2240c9c9f6a`。

## 开关、真实提取与人工控制

仅在本地`.env`及`.scratch/runtime/service.env`增加`SUPPORT_AUTO_PROFILE_ENABLED=true`，逐项确认其他配置值不变；`SUPPORT_TASK_STATE_ENABLED=true`保留。仓库默认与`.env.example`仍为false。

在Web/MCP、库存清理和知识Worker停写期间，新建独立合成买家，使用当前真实模型执行严格上限为2次的后台结构化提取，只发送“我平时喜欢乌龙茶”和“我不再喜欢乌龙茶”。不发送真实买家消息或订单。两次均完成，第一次写like，第二次改为hate；来源原句、账户、提交事件及时间匹配。同一request_id重放没有新增事件。

使用真实Django视图及Client验证六字段GET、PUT、DELETE：旧三字段写入保留未提交的负偏好；人工字段屏障和清空屏障均阻止迟到旧候选恢复。此阶段不声称经过网络HTTP或浏览器。2次调用共1330输入Token、147输出Token，无未知用量、预算超限或额外重试；收据见`bounded-acceptance-receipt.json`。这只是两个有界启用样例，不是通用语义准确率评估。

合成账号、会话、轮次、队列、审计、偏好及状态已按精确归属全部清理，未回退序列。此后重新比较启用前83表，内容全部一致，见`post-enable-preservation.json`；自动守护进程尚未运行时，没有修改现有用户档案。

## 运行入口

core升至0.20.3。统一preview入口使用当前Python、源码及配置管理偏好后台，显式启用且单default PostgreSQL迁移齐备才启动。Web/MCP健康后检查后台固定ready标记及存活状态；失败不报告完整就绪。进程来源、父PID、创建时间、多根及并发锁均做保护，关闭并重启时停止已归属后台，保留人工屏障。

2026-11-11 08:54 UTC统一入口恢复服务，08:56核对Web PID39340／MCP39108，后台启动根：Web5888、清理39200、偏好40340；每个业务端口仅1个已归属监听，MCP为2个预热worker。知识Worker运行且只读挂载相同主工作区。PID仅为本次收据，不作为以后重启时的固定身份。

实际网络HTTP及真实MCP使用第二个合成账号完成：未登录偏好读取401；六字段PUT／GET／DELETE成功；页面200且脚本版本`20261111-account-preferences`；MCP只返回本人`id/preferences`投影，无quote、evidence或来源引用，0模型调用。合成账号及逻辑owner记录已全部清理。未通过浏览器渲染，不宣称视觉验收。

后台连续多轮30秒扫描正常。08:57汇总：7条behavior任务均done，queued／running／dead均0，没有聊天存量任务被回放或额外模型调用；新state7条。初次维护旧BuyerMemory会兼容扩展投影，属于本次授权自动维护；再次核对83表时只允许偏好投影／状态／任务／审计变化，所有原交易、账号、会话、知识等保护数据不变。见`runtime-receipt.json`、`live-probe.json`、`worker-state.json`及`post-enable-preservation.json`。

## 定向验证与限制

- 早期当前源码255项隔离PostgreSQL回归通过；协调方最终冻结任务重跑／金额修复后再执行265/265全部通过，16.904秒、Django检查0。fixture为专用恢复实例的独立测试库、stdio合成MCP和LocMem，未发送真实模型请求。207个源码文件运行前后摘要均为`cd75aacd98e58a5c241f9976690fa1484667cc602f35cdaae4786d7fa4ecb9f7`，无漂移；命令与绑定见`final-profile-regression-source.json`，日志见`final-profile-regression.log`。
- 启动器11项Python／真实PowerShell函数配合替身进程测试通过，覆盖禁用不启动、迁移未就绪拒绝、正确启动／失败、异源／多根／PID复用及并发锁；未用真实进程做破坏测试。
- 初次回归fixture继承业务HTTP MCP及Redis导致5项旧集成失败，修正为上述隔离fixture后255项全部通过；保留失败日志，不将其归为偏好业务缺陷。
- 本轮未执行浏览器视觉验收。购买来源、行为衰减、外部退款感知及500条内部容量的既有支持域／限制仍按[规格](../../modules/ai-support/automatic-account-preferences.md)执行。

临时恢复测试库已由测试框架销毁，恢复容器经完整ID、任务标签及tmpfs归属核对后停止并自动移除，未删除共享基础设施或原生备份，见`resource-cleanup.json`。09:00 UTC最后只读核对页面200、MCP2workers和偏好后台存活，207份测试源码仍无漂移。

最终源指纹及13份结果指纹见`source-manifest.json`。所有测试日志、配置私有备份和中间收据保留在`.scratch/profile-auto-20261111/activation/`；正式证据只复制不含凭据、真实消息或订单明细的结果。
