# 客服对话区域展示精简

2026-11-11，用户在同一chat确认“减少常驻任务信息、切换入口收进右上角、快捷问题只在空白新对话显示”后授权实现。主工作区`codex/core-local-ocr-wip-20261104`，HEAD `f02a2a5b177b230ea864b8ee2055a5275319a433`，保留其他未提交工作，不提交／推送／创建PR。web从当前0.42.0增至0.42.1，后端模块不升版。

## 展示和边界

- 原输入区下方的“当前推荐”及常驻任务标签移除。只有至少两项pending／completed推荐时，头部显示“切换推荐”，默认收起。
- 展开后当前项高亮，取消／过期项不出现在选择列表。选择仍发送原`task_selection`和expected_revision，成功后收起；失败不伪切换、原焦点保持，可重新选择。草稿只在同账号、同咨询且不要求刷新时恢复。
- Escape、外部点击、打开历史及开始请求关闭列表。菜单查看不发新问答。移动端采用起始侧定位和受视口限制的宽度。
- 快捷问题仅空白新咨询显示，首次发送后（包括失败重试）、恢复历史后隐藏；新对话／移出当前咨询转为干净新咨询时恢复。
- 任务状态、条件、历史、后台偏好、模型、接口及数据库结构均保持。目标歧义继续由现有语义流程澄清，不按页面文字猜测任务或预算。

## 文件

`client/templates/buyer_support.html`、`client/static/js/buyer-support.js`、`client/static/css/buyer-support.css`、`client/tests/support-task-selection.test.js`及web版本／changelog、现行独立任务规格。模板JS和CSS缓存键更新为`20261111-compact-support`。

## 定向程序检查

```text
node --check client/static/js/buyer-support.js
node --test client/tests/support-task-selection.test.js client/tests/support-history-restore.test.js client/tests/profile-preferences.test.js client/tests/buyer-support-navigation.test.js
```

37项全部通过；覆盖0／1／多项推荐显隐、取消／过期过滤、折叠／选择／失败、版本冲突、草稿、历史旧快照不替换焦点、首次失败后的快捷隐藏、新咨询恢复、账号／契约失效保护，以及既有偏好和导航。测试均使用合成记录和替身传输，0模型调用、0业务数据库写入。

## 页面与运行验收

首轮真实页面发现Django进程缓存了旧模板，静态脚本已更新，导致新增DOM缺失及初始化错误。该失败保留，不将语法或VM通过当作浏览器已通过。沿用用户跨chat协调和重启交接授权，请“功能补全”按正式入口刷新运行服务，保留独立任务与自动偏好开关。

自动审批拒绝从真实买家数据库读取咨询原话作为验收样本，本次未执行该查询，改用完全合成的前端夹具及替身传输验证交互。不用历史调用授权扩大数据范围，不绕过该拒绝读取真实对话。

正式入口统一刷新已完成：Web8228、MCP17848、launcher22160，库存清理39200保持，偏好worker37244就绪；独立任务和自动偏好保持开启。公开HTML返回200，四个新DOM入口齐备，JS／CSS缓存键均为`20261111-compact-support`。浏览器重新加载正式8000页面后确认新入口存在、无旧输入区任务栏；当前无多项可继续推荐时，入口及列表隐藏，历史咨询的快捷问题也隐藏。保留原未发送输入，没有发送问句或使用真实历史选取样本。

完整交互改用独立8769纯前端夹具：复用当前模板客服panel、真实JS/CSS，移除Django页面外壳include并注入明确标识的合成AuthStorage、fetch／SupportStream。CSP禁止外连，替身没有真实网络fallback，不加载.env、模型或数据库。合成账号、咨询、两项活跃推荐与一项取消推荐均为虚构。**该夹具验收交互与布局，不是服务端业务或生产主题的再次验收。**

真实浏览器验证通过：

- 两项推荐时默认仅见头部入口，快捷问题隐藏，无输入区“当前推荐”与常驻标签。
- 展开只有绿茶300／乌龙450两项，取消项不出现；当前项高亮，选择另一项后列表自动收起，重新打开高亮准确。
- 版本选择只产生一次合成`task_selection`请求，原草稿保持。Escape／外部点击均关闭，不产生额外请求。
- 390px视口弹层左38.67、右358.67，未越界；测试后视口已恢复。
- 新对话隐藏切换入口并恢复快捷问题；重新打开合成历史后快捷隐藏、菜单收起、原草稿恢复。
- 页面合成请求审计确认0外部模型调用、0业务数据库访问、0普通问句提交。正式审计见[browser-audit.json](browser-audit.json)。

截图：[默认收起](desktop-collapsed.jpg)、[展开](desktop-expanded.jpg)、[窄屏展开](mobile-expanded.jpg)。页面顶部明确标识合成验收；夹具不替代商城主题或真实账号验收。

最终源码SHA256：template `9a1f10d7295434c20d37a7cbb2d569f63ddc69e75aed51e69ce60952c273ff80`，JS `1764b10d2880d67521e5c1f97fe6d28900a4c216ce3f95cd1eaa0a4673d2fa73`，CSS `e53e75893670bc3ff96eea837d42a9f1b2ebd1fcc624cdaf6ae56526700d787b`；与夹具启动收据一致。

8769服务器已核验进程命令及创建时间后回收，listener8048／launcher38376均退出，端口释放。收据为`.scratch/compact-support-20261111/cleanup-receipt.json`，脚本及证据保留，业务8000仍运行。无数据库迁移、模型复测或Git提交／推送；不以此宣称后端自然语言准确率提高。
