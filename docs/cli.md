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

- `--host` 读取本机 systemd 和发布回执。`configured` 仅表示配置切换已提交，`loaded` 是引用新路径的服务实例（不含 timer）。`preHandoffProcesses` 仍是切换前的进程。`failed`、`drift` 非空，或阶段为 `review`、`applying`、`restoring` 时退出 3，应核实现场。配置无漂移也不能证明业务正常。
- `--node`、`--all` 只允许 `status`、`plan`。复用已安装的固定 SSH 身份核验，检查调度器 `/ready`、读取运行进程 `/proc/<pid>/exe` 摘要并复核 PID。读取本地回源摘要需要 `sudo -n`。任一节点核验失败即停止。47 不比较专属路由器。
- `paired` 表示该节点的回源和边缘程序一致；`different` 只表示和审核基线的构建产物有字节差异。基线为上述版本，Linux amd64、Go 1.26.8、`CGO_ENABLED=0 go build -mod=readonly -trimpath -buildvcs=false`，分别构建 `.`、`./cmd/ingress` 和 `./cmd/traffic-slb`。`comparisonId` 不能用于写入。ECS 变更仍须另行授权并遵守[排空与回退手册](../services/token-fleet/e05-public/README.md)。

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
