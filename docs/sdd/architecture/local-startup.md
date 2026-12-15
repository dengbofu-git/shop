# 本地项目完整启动

2026-11-04。用户确认本项目及共用Redis取消Docker自启动，执行项目启动时加载全部本地功能。

入口为 `tools/runtime/preview.ps1 -Python <Python3.13路径> -Restart`。启动器先确认Docker引擎（未启动时请求Docker Desktop启动），再按Compose项目、service及配置来源核对本工作区的既有容器。覆盖PostgreSQL、Redis、Ollama、OCR、重排序、Jaeger、Collector、Prometheus和知识Worker。共用Redis只接受 `tp-local` 项目的 `redis` 服务、名称 `tp-local-redis-1`，不接管其他项目容器。

全部容器的restart均为no，Docker Desktop重启不会自行启动它们；显式执行项目启动器时才start。启动器不删除、不重建容器、镜像、模型缓存或数据库卷，不自动执行数据库迁移。首次安装或容器被删除时，先按原Compose及本地覆盖文件完成创建；缺失或同一服务出现多个来源时启动器报错，不猜测新数据卷或启动第二套数据库。

按现有身份复用容器，保留实际卷名、私有配置、离线模型覆盖和知识Worker覆盖。基础设施健康后只读检查数据库及迁移就绪，再启动Worker及Web/MCP；失败时不停止原Web/MCP，不宣称全部功能就绪。已经显式启动的依赖保留并报告，不自动回收数据库。模型预热最多等待900秒，期间打印等待项；不健康、退出或超时均失败。

Redis与其他项目共用，容器通过Docker update持久设置restart=no，启动器每次再核对设置。本仓库不修改其他项目Compose；如果其他项目重建Redis覆盖重启策略，需重新运行本启动器或dependencies.py --phase policy。其余本项目Compose的restart源配置同步为no。OCR和重排序保留on-demand profile，但完整启动器显式启动两者，不因profile略过。

OCR宿主端口19080、重排序19081，保留DDD的18080/18081。Python与Worker实际客户端配置必须与这些端口对应，健康检查不等同真实识别、RAG质量或真实支付验收。真实支付和外部模型仍使用已配置的服务，不在启动时发起付费请求。

启动器读取OCR已预热的就绪接口和版本身份，在忽略目录生成宿主端`.scratch/runtime/ocr-host.env`与Worker端`.scratch/paddleocr/client.env`，密钥仅存本机，不记录在日志。宿主端使用127.0.0.1，现有Worker使用host.docker.internal访问宿主端口，不重建网络。Django按已存在的Worker私有配置入口选择对应文件，也支持显式DJANGO_PADDLEOCR_ENV_FILE；已有环境变量优先。启动阶段重启已归属的知识Worker以加载配置，再检查进程运行。Collector、Jaeger和Prometheus除进程状态外必须通过HTTP就绪检查。

非Docker的30秒库存到期／采购车清理进程也由preview入口保障：按当前工作区路径与命令识别并复用唯一进程树；没有时使用同一Python和backend.py --watch-reservations加载相同配置，隐藏运行并记录PID。发现多个独立进程树时拒绝启动，不结束不明进程。此进程不随Docker Desktop自行启动。

账户偏好后台也由相同preview入口管理。`backend.py --profile-status`只返回启用布尔值；默认`SUPPORT_AUTO_PROFILE_ENABLED=false`，不会启动提取或模型调用。明确启用时，Web／MCP就绪后才通过同一Python、源码与配置隐藏启动`backend.py --profile-worker`，先核对单一default PostgreSQL和完整迁移，再等待固定就绪标记及存活检查；失败不报告完整启动成功。后台按30秒轮询、每批最多20项，购买快照核对不调用模型，聊天任务按有界模型策略提取。

偏好后台登记在`.scratch/runtime/profile-worker.json`，重启通过独占锁串行管理。只处理来源完全匹配的唯一进程树，并在终止每个PID前复核创建时间、父PID及命令；跨工作区、未知入口或多个独立根拒绝启动。`-Restart`重新加载该后台及当前开关；关闭后重启会停止已归属后台，保留数据库档案和人工删除屏障。数据库迁移仍必须单独授权执行，启动器不会代为迁移。
