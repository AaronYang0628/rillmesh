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

## 规划：版本发布（尚未实现）

只提供一个发布流程，由 minipc 调用受限的主机操作，Agent 不拼接远程 shell。命令使用稳定节点 ID，拒绝任意 IP、SSH 参数和可变的 `latest`。所有步骤支持 `--json`，不依赖终端交互。

1. `release plan --revision <完整提交> --node e04`：只读比对目标及现网版本，给出变更组件、配对回源、排空条件、权重影响与回退版本。全池须显式指定 `--all`。输出绑定清单、制品摘要和基线的 `planId`。
2. `release apply --plan <planId> --request-id <唯一值>`：仅在有对应运维授权时执行。核对基线和计划有效性；同一请求返回原任务，冲突或计划过期即停止。持久化 `jobId`，锁定发布，逐台执行。变更 DNS 需要计划中列出并单独授权。
3. `release status --job <jobId>`：返回每台的进度、版本摘要、验收结果和下一步。Agent 断线后先查询；提交结果不明时按原 `request-id` 查找任务，禁止生成新请求盲重发。
4. `release rollback --job <jobId> --node e04`：仅恢复该任务记录的已核对旧版本。先排空，恢复后检查运行进程摘要和业务路径。状态不明时暂停，保留现场。

独立入口先灰度，115 保留实验 SNI 隔离，47 的共享 HAProxy 最后处理。沿用[分机排空与回退手册](../services/token-fleet/e05-public/README.md)。保留审计所需的请求号、目标、摘要和结果；输出不含令牌、私钥、请求正文或原始主机日志。
