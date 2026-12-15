# 精准查询与业务导航验证

日期：2026-11-05，Asia/Shanghai。任务 AI-NAV-20261105；CAP-AI-003 规格0.4.0，设计0.2.0。用户在设计后要求“实现”，包含此前明确允许的旧AI助手历史清理；不包含Git提交、推送或生产发布。

## 源码与范围

基线提交 `f02a2a5b177b230ea864b8ee2055a5275319a433`，加本次未提交增量。最终增量指纹见同目录 `source-manifest.json`。模块为 support_ai0.33.0、web0.40.0、core0.20.0。其他任务已有支付、启动、OCR和重排增量保留；历史Migration内容不变，本次没有新Migration。

实现：单笔或最多三笔创建日期摘要、固定订单中心／商品采购入口、移除助手业务分页、保留私有展示序号、幂等与revision。新客户端契约为 focused-query-v1；旧协议不能进入SSE或回放。多任务局部澄清保留独立入口，MCP坏DTO不应用私有效果，合规阻止不发布映射。聊天历史自身分页保留。

## 实际验证

所有数据库测试使用本次独立内部网络、tmpfs PostgreSQL／Redis及合成数据；无业务卷或业务环境文件挂载，外部模型地址指向不可调用的合成端点。Python3.13／Django5.2。

| 命令／范围 | 结果 |
| --- | --- |
| 本机runner `run_tests.py orders-red support_ai.test_focused_orders`，改实现前 | 5项、10个子断言失败，确认旧分页与事件日期缺口 |
| `run_tests.py final-integration support_ai carts orders pays engagement` | 642项全部通过，43.018秒，测试库正常销毁 |
| 最终补丁后 `run_tests.py final-boundaries support_ai.test_focused_orders support_ai.test_focused_navigation support_ai.test_order_page support_ai.test_mcp_data support_ai.test_history_reset` | 74项全部通过，3.061秒，测试库正常销毁 |
| `node --test client/tests/*.test.js` | 163项全部通过；随后恢复夹具命名空间修订的定向21项也通过 |
| Agent规划、语义与导航定向 | 最终51项通过，覆盖前后顺序、无标点并列、共同否定、局部澄清及本地预算 |
| AST、活动SDD YAML、MCP schema重生成一致性、`git diff --check` | 通过；换行转换提示不作为行为验证 |
| 本地唯一新版Web/MCP真实接口 | 旧契约409、两个固定入口、原生MCP三项摘要、更多导航、导航后第二笔实时重读通过 |

642项后新增／修订的日期、静态越界和导航语义补丁由最终74项覆盖；最终74项源码快照与当前全部Python／JS／CSS／HTML内容指纹一致，不将前一批成绩冒充最终全量重跑。过程日志、各批源快照及命令保留于本机 `.scratch/ai-nav-20261105/`。

## 清理与运行

限定清理、排空及唯一运行结果见 [activation.md](activation.md)。清理工具的13项真实组件／准入用例已包含在最终74项，覆盖CASCADE范围、目标变化、晚到提交、Redis中断续跑及新咨询保护。本次两个临时容器及内部网络已按ID／任务标签核验后回收，日志和源指纹保留；没有删除共享镜像或业务服务。

## 限制

没有调用真实外部模型、没有真实支付或生产发布。新页面浏览器已打开并确认未登录提交提示；浏览器会话未登录，因此没有完成认证后双入口的人工视觉／窄屏／键盘验收。该部分由真实JS VM及实际HTTP/MCP测试覆盖，不能说完整实机AC已经逐条验收。保留verificationStatus=partial-evidence，本轮证据不替代整项历史开放问题的确认。
