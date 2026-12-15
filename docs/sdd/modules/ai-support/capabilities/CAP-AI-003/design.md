# 精准订单工具、有限导航和部分完成技术设计

设计0.4.0，目标规格0.4.0，2026-11-05。用户批准[实施方案0.2.0](../../focused-query-navigation-design.md)并要求实现；本轮实施中，完整技术验证、清理与启用待本轮证据。2026-10-30的[原证据](../../../../evidence/2026-10-30-rule-implementation/verification.md)保持原范围，不代填技术评审或新AC通过。

## 执行顺序

2026-10-28新增架构约束：[模型 Agent 数据访问统一经 MCP](../../../../architecture/agent-data-access.md)。0.24.0已使订单读取经 MCP 复用查询服务，并以签名私有通道交接 `OrderQueryContext` 的绑定效果；会话控制和最终提交仍属宿主职责，见[运行设计](../../mcp-runtime.md)。这不更改本 CAP 的业务选择、整体验收或技术评审状态。

1. 校验方法、有效买家及X-Support-Contract: focused-query-v1；缺失／失配在SSE及幂等回放前返回409、SUPPORT_CONTRACT_CHANGED、retryable=false。再校验输入大小及字段、计算原请求指纹；本人同request_id成功／部分成功重放返回确定性脱敏投影，内容冲突409。
2. 校验本人会话及revision；不可见会话404、冲突409，整轮不执行工具。读取允许的短期历史。
3. 本地提取并替换所有订单引用；明确单笔／摘要及导航按固定模板规划，复杂语义仅在必要时使用模型。模型不得设置owner、真实ID、SQL、工具名或URL。多个订单事实查询须澄清，不静默取首项。
4. 根据计划按任务装配业务、知识、偏好依赖；普通订单不做偏好或模型服务前置检查。明确偏好任务才强制偏好读取。无法可靠解析复杂任务时明确不可用／澄清，不能猜测。
5. 订单工具仅在本人未隐藏范围查询：explicit／selected／position最多一笔，recent或创建日期范围先筛后取最近最多三笔，无业务游标、页码或额外COUNT。明确对象与日期只取交集；无效日期及不支持筛选只澄清本任务。纯订单明确不可见404，无成功轮次；混合任务保留独立结果。敏感引用不向后续模型泄漏。
6. 本地show_navigation仅从buyer_orders／buyer_products生成固定actions，最多两个严格type／target对象，按任务顺序去重。独立导航不读取业务、不消耗外部调用预算；其他工具失败或参数澄清不吞导航。按api-contract聚合complete/partial及HTTP，no_match／needs_clarification本身不算技术partial。
7. 完整响应投影检查PII／私有字段，再以PostgreSQL/default短事务重查revision、幂等和必要归属；部分完成一轮提交，失败订单不设置active_order_id。最终冲突409，不重跑工具。

## 私有结果映射（R09）

最小内容为owner、conversation、展示顺序到真实订单的映射及产生结果的提交revision，全部留在应用授权范围。公开order_result只含status、匿名orders、query、queried_at和returned_count，不含has_more、next_cursor、page_offset、snapshot_at或total_count。客户端或模型序号须与真实展示列表匹配。

当前展示映射最多三项、24小时，序号同时检查实际长度。新成功查询替换映射；no_match或已提交引用失效清映射与所选，参数澄清／技术失败不替换。纯导航／无关知识保留旧映射且不续期，不能发布空映射。输入“第二笔”先选对象再读实时状态，新订单插入不能换人；隐藏、归属改变、过期及歧义不猜。恢复本人咨询须安全读取映射，缺失不能用模型历史补齐。

存储选择见[ADR0011](../../../../../adr/0011-displayed-order-page-redis.md)：专用Redis键绑定买家和会话，24小时自动到期；成功提交后发布、Lua序列比较及最新SQL轮次核对避免旧页误用。Redis失败不阻止普通查询，序号追问澄清。映射不进入公共response或模型上下文，只随现有签名MCP私有结果通道返回宿主；无新表。

## 事务及回放

模型和工具外部调用在提交事务外；短事务按用户→会话顺序核查，部分结果和revision一次提交。完整／部分成功均可幂等重放，失败404／503不伪装成功；无结果／澄清可作为明确业务结果保存。安全投影不改历史业务结果，回放不延长或重排映射、不刷新状态。SSE在途结果不作为持久绑定，成功提交后才发布。

## 导航、推荐状态与共享显示

navigation_target仅在navigation意图合法，不能混入order_query、预算、数量或对象引用；任务按(kind, navigation_target)去重，保留两个不同页面。入口装配不另建模型任务，纯导航不生成order_result。受控历史result_domains从真实已提交结果派生；单独“更多／下一页”仅用最近有效轮次的唯一焦点，不追溯更早领域，不用残留Redis猜焦点。

无新推荐时保留最近有效推荐快照，包括待补预算；订单插入和导航不能取消。推荐子任务按其结果更新，当前结果领域由本轮事实决定。纯导航仍需可靠会话保留快照，不能用未读历史的固定回答路径覆盖pending。坏日期／多个订单／歧义只澄清订单子任务，独立导航继续。

共享结果区在compliance_blocked之后、showBundles提前返回之前渲染原生链接。前端仅固定映射到/buyer_orders.html与/buyer_products.html；附加URL、未知字段／目标不执行。单笔detail_url沿用本人绑定HMAC及目标页重新鉴权。中心不支持日期恢复，采购页不自动继承整套预算；不得声称已应用。

## 直接切换与验证边界

JSON／SSE、历史／重放、预览、MCP严格DTO及生成schema统一新契约，拒绝旧all/page，不提供旧响应／状态转换。历史列表和轮次读取分页保留；长期偏好接口不受聊天契约门槛影响。

按实施方案显式核实PG／Redis目标、冻结助手并排空旧HTTP／SSE／MCP提交链后清理旧咨询及专属映射；旧卡片不能新加车，成功同操作回执继续幂等。保护登录、偏好、知识、配置、监控、订单、采购车及买卖双方咨询，禁止启动或请求自动清库。同步前端资产、Web／MCP／预热进程后再验收启用。

浏览器仅移除旧助手专用key，使用新namespace；契约失配或CONVERSATION_NOT_FOUND清除pending／草稿／方案／cartOperations并要求刷新，不自动重放。普通ORDER_NOT_QUERYABLE、revision冲突仍按原语义处理；pageshow／BFCache校验失配，同版本返回保留新咨询。完整AC、真实组件、清理、浏览器及启用由本轮证据分别登记。
