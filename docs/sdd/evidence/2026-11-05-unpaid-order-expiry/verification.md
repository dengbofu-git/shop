# 未付款订单自然到期实测

日期：2026-11-05。用户要求停止付款，观察测试订单直到自动失效。本次只做真实本地订单测试及只读核验，不修改实现、迁移、订单期限或库存，不做Git提交／推送。

## 测试对象与基线

- 买家经商城界面选择【模拟1】清香绿茶SKU125一件，人民币31.00元；用户亲自点击确认生成订单，随后明确不付款。
- 订单`0f816b68c51c41e28dd3ce0376f2c547`，checkout=7；固定付款单`pay_0d731a268cdd43639cae9720ffab31c9`；hold=16，账本=101。
- 下单时间17:26:34，付款截止17:41:34.755129（本页时间均为Asia/Shanghai）。初始订单待付款、付款单pending、hold reserved一件；账本quantity=120，reserved_quantity=1，available_quantity=119。
- 测试现场为`codex/core-local-ocr-wip-20261104`，HEAD `f02a2a5b177b230ea864b8ee2055a5275319a433`，包含既有未提交启动器及付款路径改动。新出现的其他任务文档未纳入本次测试改动。

## 实际执行及结果

1. 到期前不访问订单API；到期后先通过Django ORM查询，数据库会话执行`SET default_transaction_read_only = on`，避免调用订单列表的惰性到期逻辑污染后台观察。
2. 17:42:38首次只读确认：订单已于17:42:00.135639自动关闭，close_reason=expired、paid_at为空；距离截止约25.38秒，符合后台30秒扫描周期。本次未调用expire_orders、close_order或任何付款确认服务。
3. 固定付款单status=invalid、payment_exception=expired、paid_at为空；hold16=released，released_at与订单关闭时间一致。账本reserved_quantity恢复0、available_quantity恢复120、quantity仍120；无付款收据、未扣款。
4. 释放日志仅一条，数量1，可用量119→120；原reserve日志可用量120→119。该checkout仅一条timeout风险事件。
5. 首次数据库确认之后，才在已登录买家订单页点击“刷新”。指定订单实际显示“已关闭”，仅保留隐藏订单等入口，“去付款”和取消按钮已消失，未点击隐藏订单。
6. 17:44:46再次强制只读核验：关闭时间、库存及hold状态不变，仍仅一条release日志、一条timeout事件、零付款收据，未重复释放库存。

此场景通过：自然到期自动关闭、归还一件预留库存及买家页面移除付款入口均已实际观察。观察完成后删除本次临时监控，保留项目服务运行。

## 边界

- PaymentAllocation当前枚举仅pending／paid／review；父付款单失效时分摊仍pending，保留固定金额快照，不独立控制付款资格。付款资格按订单与父付款单状态判断，未为测试修改该字段。
- 代码只读核对：原订单入口对已关闭订单返回ORDER_NOT_PAYABLE；原checkout付款尝试只有invalid时返回PAYMENT_ATTEMPT_INVALID。未再次点击或调用生成付款接口，以免引入额外业务操作。
- 此结果验证商城付款入口失效，不代表已向支付宝主动撤销先前生成的渠道链接；未进行过期链接付款、迟到到账、退款、发货或收货测试，也不代表已修复此前付款结果同步缺口。
- 本机忽略目录`.scratch/payment-real-order-20261105/`保留`baseline.json`、`unpaid-order.json`、`expiry-first.json`、`expiry-repeat.json`、`monitor.json`及`expired-order.png`。结果不含密码、令牌、私钥或收货信息；截图未展开收货信息。
