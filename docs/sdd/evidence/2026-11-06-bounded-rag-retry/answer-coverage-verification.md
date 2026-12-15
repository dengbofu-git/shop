# RAG 答案要点覆盖验证

2026-11-06，support_ai 0.34.1。使用[真实场景对照](real-scenario-ab.md)第 12 题及已检索片段构造可重放的模拟模型响应。Django 测试使用隔离的内存数据库和模拟模型。

| 场景 | 实测结果 |
| --- | --- |
| 首稿只回答土耳其一般待客习俗，沙特片段已有咖啡先于茶的依据 | 保留原结论及引文。用同批资料补写并核验沙特顺序，单独说明土耳其的上桌顺序资料不足。 |
| 首稿已完整覆盖原题 | 一次生成及一次复核。 |
| 提供的目标引句与原文不符 | 跳过补写，提示该分项未能核实。 |
| 补写超时、预算拒绝、结构解析失败或补写复核失败 | 保留已核实部分，提示未能核实遗漏分项。 |
| 整批证据扫描预算不足 | 退回核验草稿已经引用的片段。未扫描的分项维持未核实。 |
| 白茶和黄茶工艺比较带闷黄参数要求 | 另设黄茶闷黄温度和时长目标，普通加工描述和只有时长的内容无法完成该目标。 |
| 不同对象各有指定主题 | 绿茶冲泡和红茶制作各自核验，避免生成反向组合。 |

运行 `manage.py test --settings=support_ai.test_settings --noinput`，选取 `support_ai.test_answer_coverage`、`test_rag_coverage`、`test_bounded_rag_retry`、`test_grounding`、`test_cost_control`、`test_hybrid_retrieval`、`test_mixed_tea`、`test_mcp_data` 及流式协议、视图、模型聚合类，132 项通过。另在允许本机临时端口的隔离环境运行 `support_ai.test_streaming.StreamingWireTests`，1 项通过。

对照报告的原数据继续用于追溯。本次未重新请求 DeepSeek，补写质量、真实调用成本和延迟仍待新版对照验证。
