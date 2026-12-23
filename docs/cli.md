# Agent 运维接口

从 `72602-minipc` 上的 RillMesh 根目录调用。CLI 是给 Agent 和人共用的操作入口；Makefile 可封装构建，面板提供交互，二者不各自实现发布流程。

## 可用：读取快照

```bash
./rillmesh --help
./rillmesh status
./rillmesh status --json
```

`status` 只读 `/run/uptime-traffic/`，复用 Traffic 的清单、DNS 和调度快照校验。无需登录 Kuma、SSH、sudo 或云凭据。它不查询实时云 API，也不证明 TLS、业务路径或可执行文件版本已验收。

`--json` 的 stdout 仅输出一个 JSON 对象。先检查 `schemaVersion: 1` 和退出码，再读取结果。时间戳是 Unix 毫秒。`fleet` 是清单版本，不是软件版本。

| 退出码 | status | Agent 应如何处理 |
|---|---|---|
| 0 | `complete` | 快照完整；仍需判断各行模式、就绪和在途 |
| 1 | `error` | 无法核对清单，检查执行主机与采集器 |
| 2 | `error` | 参数错误，查看 `--help` |
| 3 | `partial` | 仅报告可用数据和 `issues`，停止依赖缺失信息的操作 |

`nodes[]` 每行是一个公网入口。`dnsPercent` 是该入口的 DNS 比例；`mode` 是入口线路；`workers[执行节点ID]` 是该入口看到的 L7 权重、就绪和在途数。`null` 是未知，不能当作零。排查某执行节点在途时要看所有入口对应的列，不能只看同名入口。直连和已有长连接还需独立核对。

## 发布接口：先核对现网

在 `72602-minipc` 以 `aaron` 运行，发布工具使用系统 Python 3.14。下列命令只读：

```bash
./rillmesh release status --host --json
./rillmesh release status --node e04 --json
./rillmesh release status --all --json
revision=579ae9d73114ebbc553ba219dfc2254db8aa394c
./rillmesh release plan --all --revision "$revision" --json
```

验收后可执行 `./rillmesh release audit --all --revision "$revision" --json`。与只读 `plan` 相比，
此命令还会原子更新 minipc 的 `/run/uptime-traffic/rillmesh-versions.json`，供面板显示运行版本。
不更新演练结果。旧演练中记录的是升级前的 PID 与摘要，正式升级后不要用原 UUID 重新执行 `verify`。

- `--host` 读取本机 systemd 和发布回执。`configured` 仅表示配置切换已提交，`loaded` 是引用新路径的服务实例（不含 timer）。`preHandoffProcesses` 仍是切换前的进程。`failed`、`drift` 非空，或阶段为 `review`、`applying`、`restoring` 时退出 3，应核实现场。配置无漂移也不能证明业务正常。
- `--node`、`--all` 的 `status` 和 `plan` 只读。复用已安装的固定 SSH 身份核验，检查调度器 `/ready`、读取运行进程 `/proc/<pid>/exe` 摘要并复核 PID。读取本地回源摘要需要 `sudo -n`。任一节点核验失败即停止。47 不比较专属路由器。
- `paired` 表示该节点的回源和边缘程序一致；`different` 只表示和审核基线的构建产物有字节差异。基线为上述版本，Linux amd64、Go 1.26.8、`CGO_ENABLED=0 go build -mod=readonly -trimpath -buildvcs=false`，分别构建 `.`、`./cmd/ingress` 和 `./cmd/traffic-slb`。`comparisonId` 不能用于写入。ECS 变更仍须另行授权并遵守[排空与回退手册](../services/token-fleet/e05-public/README.md)。

## ECS 隔离分发与回退演练

2026-12-23 已完成上述 `579ae9d` 基线的首次全池演练，五台共 19 份运行文件（五组边缘和回源、五个调度器、四个专用路由器）。查询既有结果：

```bash
./rillmesh release status --all --request-id 814813d6-f5bf-4bcf-b965-7f0413bf585c --json
```

新演练须先核对目标、清单、负载及磁盘余量。使用 `--all` 或全程同一个 `--node <ID>`；`comparisonId` 必须来自同一范围的最新 `plan` 且所有 `paired` 为真。先记录 UUID，切勿把它当版本号。下列命令仅用于已获授权的新演练：

```bash
requestId=$(python3 -c 'import uuid; print(uuid.uuid4())')
echo "$requestId"
./rillmesh release rehearse --all --plan "$comparisonId" --request-id "$requestId" --json
./rillmesh release verify --all --request-id "$requestId" --json
```

1. `rehearse` 重新核对计划，从固定 Git 提交离线编译，逐一核验 SHA-256。minipc 用 `~/.local/state/rillmesh/drills/<UUID>/<ID>/`；各 ECS 用 `/opt/rillmesh-stage/<UUID>/`。每个目录独立保存 `previous`（从运行进程复制）和 `candidate`。不传送任何凭据或配置。每次新任务会占用额外磁盘，保留本次目录供复验。
2. 演练只在该目录中原子切换 `drill-current`：旧 → 新 → 旧。每一步核验文件，最后检查生产 PID、运行摘要及 `/ready`。不执行候选程序，不改服务、DNS 或 L7。`rehearsed` 表示文件回退成功，不证明候选程序能处理请求。
3. `verify` 用新 SSH 会话复核两套制品、回退链接、运行摘要和原 PID，全部成功才标 `verified`。复验会更新记录。`status --request-id` 只读本机回执。未知结果先查回执；同号演练不会重复分发。`review`、未完成阶段或摘要不符先定位当前节点，勿自动重试或清理。仅全池任务发布脱敏摘要到 `/run/uptime-traffic/rillmesh-release.json`，机器重启后可能无该文件。

### 579ae9d 版本统一与回退

本次按差异处理 e04（压缩网关和配对回源）→ e05（同前，另含入口路由器）→ 47（配对程序，共享 HAProxy 最后处理）。115、120 与五台调度器摘要已匹配，不需要为版本号重启。差异不代表功能故障。

`ops/unify.py` 只对应此次批准的变更：固定五节点清单、原版本、目标版本、演练回执、e05 暂停快照与 HAProxy 配置摘要。不得在新窗口重放。它没有云端写入口。`drain` 只撤出 L7 执行节点，覆盖全部入口回读后等在途归零；`replace` 在逐项校验后复制候选文件到生产二进制同一文件系统，先备份再原子替换，并核对运行进程。`restore` 先确认配对摘要、公网与私网、DNS 回读再恢复执行权重。

- e04 与 47 不替换公网监听器。e04 的调度器继续处理已接入的连接；47 使用 master socket 临时将 Token 新连接切到原有 Web 回程，核对六个前端、四个邮件后端、双 Web 回程和配置摘要后恢复。不要重载共享 HAProxy。
- e05 须额外单独暂停 DNS；核对 TTL 600 秒前后的新鲜快照、其他节点余量、双端在途为零、80/443 无连接，再更换路由器。已接收的连接不强制关闭。恢复前先以正确 Host 与 SNI 验证 `/health`、登录、Helper、API 鉴权及调度计数。
- 回退文件在每台主机对应可执行文件旁，后缀 `.before-579ae9d`。回退前保持排空，检查磁盘和 `/proc/<MainPID>/exe` 的实际摘要，逐个复核备份与 `OLD`、`ROUTER` 匹配，按路由器 → 边缘 → 回源的逆序恢复已替换的部分。只在已确认安全的路径上恢复新连接；若操作结果不明，先查现场，不重复提交。策略备份 `/etc/traffic-slb/policy.pre-579ae9d` 只适用于本次原始清单与权重，禁止覆盖后续变更。

每次只操作一台。确认剩余容量及双回源、对应维护与流量授权，撤出执行权重，按[分机手册](../services/token-fleet/e05-public/README.md)排空入口和长流，先回源再边缘，必要时再更换路由器。47 走[共享入口手册](../services/token-fleet/primary-mode.md)。每台检查 TLS、健康、定向分配、压缩与 SSE、拒绝和回退，恢复后观察完整窗口再继续。异常停在当前节点，按相反顺序恢复生产备份；演练目录不是服务安装路径。

## 主机接管命令（已执行，仅供恢复参考）

`ops/release.py` 仅允许固定版本从旧基线迁往独立发布目录。`plan` 要求旧配置仍在位，接管后使用 `status`。不接受任意分支、目录、SSH 参数或其他节点的写操作。修改类命令内部使用 `sudo -n`，只从审核过的代码运行。

```bash
./rillmesh release plan --host --revision "$revision" --json
./rillmesh release stage --host --plan "$planId" --json
./rillmesh release apply --host --plan "$planId" --request-id "$requestId" --json
./rillmesh release status --host --request-id "$requestId" --json
```

`planId` 取自计划。执行前生成并记下唯一 UUID `requestId`。`stage` 校验 Git 归档、重建独立 Certbot 环境并离线校验单元；`apply` 在锁下备份、逐文件原子替换和 `daemon-reload`，不重启服务。失败时尝试恢复原文件及链接。结果不明先按原请求号查询；同一请求不会二次执行。已发现外部改动时不覆盖。

仅在授权回退且已确认原路径、依赖和切换后启动的进程状态后，使用 `./rillmesh release rollback --host --request-id "$requestId" --json`。回退也只切换配置，不重启进程。核对 `rolled_back`、定时器、双端限额及新鲜快照。见[实际交接范围](source-handoff.md)。
