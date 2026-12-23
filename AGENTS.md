# RillMesh 接手说明

- **只做页面视觉优化时**，先读 [UI 交接指南](docs/ui-handoff.md)，用 `fleet-demo.cjs` 离线预览。范围是布局、样式与可读性，保留全部交互和数据语义；无需调用运维 CLI 或连接生产。
- 运维优先使用[CLI](docs/cli.md)。在 `72602-minipc` 从仓库根目录执行 `./rillmesh status --json` 和 `./rillmesh release status --host --json`，核对退出码、`schemaVersion`、`drift` 和 `preHandoffProcesses`。数据缺失时不得推断节点空闲。`release status --all` 只读查询运行摘要。主机接管已执行，不要重复发布、重启推送或将主机回执当作 ECS 升级完成。
- 先读根目录 README 和对应组件的操作手册。`scripts/` 是网关和面板源码，`services/` 是主机服务及部署工具，`manifests/` 是面板工作负载。
- 所有实现只在本仓库维护。先读[归仓记录](docs/source-handoff.md)：原安装目录保留给存量进程及回退，禁止清理、覆盖或链接到开发工作树。`/opt/rillmesh/current` 仅指向固定发布目录。
- 当前范围是杭州同一厂商、单账号单机、最多 10 台。稳定 ID 为 `47`、`115`、`120`、`e04`、`e05`，显示别名不能替代 ID。47 共用 HAProxy，115 保留独立实验 SNI。
- 开发默认使用离线测试。生产变更须在 72602 运维环境按对应服务手册单独执行；不要把仓库导入、构建或测试当成发布授权。不要对生产入口运行隔离验收。
- DNS 入口分配、L7 执行权重和管理页面是独立操作。调度服务不得重放已提交的请求。不要为诊断面板中断生产负载推送。
- 密钥、证书私钥、授权回执、用户数据和运行快照留在所属主机。不要将原仓库的未提交文件、主机备份或凭据带入本仓库。
- ECS 先 `release plan`，获准后才 `release rehearse` 分发到隔离目录；同一 UUID 用 `release verify` 复验。只查询用 `release status --all --request-id <UUID> --json`。演练成功不等于生产升级授权；不要把 staging 目录链接到服务。`review` 先查回执，不重发。
- 面板入口为 `https://rillmesh.72602.space/`。独立 Ingress 在 `manifests/uptimekuma/rillmesh-ingress.yaml`；保留 Kuma `/traffic/` 登录交接和 `nav.js`。`release audit --all --revision <审核基线> --json` 可刷新运行版本快照，不得用历史演练记录代替生产摘要。`ops/unify.py` 属于单次已批准窗口，不是通用升级命令。
