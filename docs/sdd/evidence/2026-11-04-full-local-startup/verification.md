# 本地完整启动验收

2026-11-04，E:/django/dadashop。用户明确范围为本项目及共用Redis；不调整其他项目容器。本次无提交、推送、Migration、数据库修补或生产部署。

## 变化

- core0.19.0／ai_storage0.8.2／support_ai0.32.6。保留进入任务前5个OCR/重排序配置文件的增量，沿用19080/19081。
- 本项目Compose及现有容器均使用restart=no。共享Redis只调整现有tp-local-redis-1，其他项目Compose不修改；其被其他项目重建后的策略边界见[规格](../../architecture/local-startup.md)。
- preview入口依次启动基础设施、等待Docker及监控HTTP健康、检查PG连接和迁移、配置OCR宿主/Worker连接、重启知识Worker加载配置，随后启动Web/MCP。
- 30秒清理进程按工作区和进程树复用，缺失时通过同一配置入口补启。本次复用既有17660进程树，没有启动第二份清理服务。
- 没有重建容器、镜像、卷或网络，没有下载新模型。OCR配置仅写入被忽略的本机目录，未将密钥写入证据。

## 实际验证

1. `python -X utf8 -m unittest tools.tests.test_runtime_dependencies tools.tests.test_runtime_backend`：最终14项通过；覆盖外部工作区、共享Redis身份、缺失/重复服务、健康/停止状态、不重建服务、OCR两种客户端地址、非回环拒绝、监控HTTP不可用、迁移预检及独立清理命令分流。
2. 初次OCR临时目录用例在Windows沙箱遭遇WinError5；同一测试在允许临时目录访问的环境重跑通过，没有修改业务行为规避错误。
3. PowerShell Parser检查preview.ps1：无语法错误；`python tools/module_versions.py check`：15模块、全部文件有归属；`git diff --check`通过（CRLF提示非失败）。
4. 使用`.scratch/runtime-py313/Scripts/python.exe`实际执行最终`tools/runtime/preview.ps1 -Restart`成功；PG只读预检、迁移就绪检查均通过，未自动迁移。
5. PostgreSQL、共享Redis、Ollama、OCR、重排序、Collector、Jaeger、Prometheus及知识Worker共9容器全部running，restart均为no。具备Docker健康检查的服务均healthy；三项监控HTTP为200。
6. Web登录页200；MCP `/health`为ready且2 workers可用；重排序19081 `/health`为200，运行配置rerank_enabled=true，地址指向19081。
7. OCR19080鉴权 `/ready`成功；宿主端和知识Worker实际使用各自DocumentConfig访问同一OCR，ready=true且revision一致。Worker访问host.docker.internal:19080，宿主访问127.0.0.1:19080。

## 边界与记录

未重启Docker Desktop模拟开机，避免影响其他项目；取消自启动以实际HostConfig.RestartPolicy=no和Compose源配置核对为证。未执行真实OCR识别、RAG模型质量、外部模型调用、支付或下单验收；就绪不替代这些业务验收。

本机私有配置与运行记录在`.scratch/runtime/`、`.scratch/paddleocr/`；最终容器/HTTP及运行PID证据位于`.scratch/full-startup-20261104/verification.json`。现有WIP全部保留，未暂存或提交。
