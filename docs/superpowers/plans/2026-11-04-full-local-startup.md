# 全功能本地启动计划

用户已确认范围为本项目及共用Redis，采用既有启动器与容器身份复用方式。

1. 增加tools/runtime/dependencies.py，按工作区和Compose身份识别9个服务，修改restart、显式start并等待健康；tools/tests/test_runtime_dependencies.py覆盖外部工作区、共享Redis、缺失/重复、停止/健康状态。
2. preview.ps1在原只读预检之前启动基础设施，预检之后启动知识Worker，保留原Web/MCP进程身份保护；不修改业务数据或Migration。
3. 同步Compose、运行文档及core/ai_storage/support_ai版本。保留开始任务前已存在的OCR/重排序端口改动。
4. 执行定向单元、PowerShell语法、模块归属检查；实际应用容器策略并通过统一入口启动，核对Docker健康与本机配置指向；保存正式证据，不提交或推送。

已完成：最终14项测试通过，9个容器restart=no且运行，Web/MCP及OCR双端连接实际核对通过。见[验收](../../sdd/evidence/2026-11-04-full-local-startup/verification.md)。
