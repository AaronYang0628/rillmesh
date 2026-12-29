<p align="center">
  <img src="docs/images/rillmesh.svg" width="100%" alt="RillMesh · 分布式 HTTP 网关与请求调度">
</p>

<p align="center">
  <a href="#离线体验">离线体验</a> ·
  <a href="#请求如何分配">请求如何分配</a> ·
  <a href="#故障处理">故障处理</a> ·
  <a href="#代码导览">代码导览</a> ·
  <a href="#本地测试">本地测试</a>
</p>

**RillMesh 是一个分布式 HTTP 网关，可以把同一条连接上的不同请求分配给不同节点。** 加权 DNS 选择连接入口，入口再根据节点健康、并发余量和出站带宽选择执行节点。

例如，客户端与入口 A 建立了一条 HTTP/2 连接。当 A 繁忙而 B 仍有余量时，A 可以把下一个请求交给 B 处理。客户端继续使用原连接，正在传输的响应也不用迁移。

## 离线体验

安装 Node.js 22 或更高版本后，在仓库根目录运行：

```sh
node scripts/token-traffic/fleet-demo.cjs 4 --mesh > rillmesh-demo.html
```

用浏览器打开 `rillmesh-demo.html`。页面包含完整的模拟数据，无需账号或后端服务。选中一个入口，查看请求由哪些节点处理；再切到「调度矩阵」，按行看入口、按列看执行节点。

![四节点离线演示：左侧是各入口接收的请求，中间显示本机处理与跨节点转发，右侧是各节点的实际执行量](docs/images/console-demo.png)

图中使用 A–D 作为示例名称。入口 A 收到 150 个请求，其中 18 个在本机处理、132 个转出。同时 A 接手了其他入口的 214 个请求，所以它实际执行了 **18 + 214 = 232** 个请求。入口接收量与节点执行量可以相差很大。

演示支持 3–10 个模拟节点。去掉 `--mesh` 可查看以本机处理为主的场景，换成 `--busy` 可观察带宽告警。调整权重和并发限制只影响当前页面，刷新即可重置。演示规模不代表可直接部署的集群规模。

## 请求如何分配

```mermaid
flowchart LR
    C[客户端] -->|HTTPS| F[入口调度器]
    F -->|本机执行| L[本机网关]
    F -->|私网 mTLS| P[对端网关]
    L --> O[配对回源网关]
    P --> R[配对回源网关]
    O --> S[上游服务]
    R --> S
```

1. **选择入口。** 客户端根据 DNS 应答建立连接。解析缓存和连接复用都会影响流量分布，因此 DNS 权重不等于实际请求占比。
2. **选择执行节点。** 调度器排除已暂停、探测失败、负载数据过期或并发已满的节点。它比较并发占用率和出站带宽利用率，取两者中较高的值衡量压力，再在压力相近的节点间按权重分配。
3. **压缩上传。** 对符合路径、类型和大小条件的 JSON 请求，执行节点使用 Zstandard 压缩请求体，配对的回源网关校验并解压。自适应模式可在资源紧张时退回默认压缩级别。
4. **返回响应。** 响应沿原路径返回，支持 SSE 和 WebSocket。跨节点分配能分担处理和回源工作，但单条连接的下行带宽仍受原入口限制。

## 故障处理

| 情况 | 行为 |
| --- | --- |
| DNS 管理接口暂时读不到状态 | 保留上次有效快照及原始时间戳，依次等待 10、20、30 秒重试。 |
| 有效快照超过 6 分钟未更新 | 各入口只考虑上次已启用的本机节点，继续检查调度权重、实时负载和健康状态。 |
| 快照缺失或节点清单冲突 | 调度器撤出无法确认的候选节点。新连接可通过入口路由器绕过未就绪的调度器。 |
| 复用旧连接时调度器已不可用 | 当前请求返回 `503` 和 `Retry-After: 1`。HTTP/1.1 提示关闭连接，HTTP/2 发送 `GOAWAY`，允许其他在途流完成。 |
| 节点健康但并发已满 | 请求短暂排队；超过等待上限则拒绝，不因满载主动要求重连。 |

**请求正文一旦开始转发，调度器就不会把它发到另一台节点重试。** 只有支持准入握手的上传请求，在发送正文前收到执行节点明确的满载拒绝时，才允许改派一次。

## 代码导览

本仓库提供可独立测试的示例配置。域名使用 `.invalid`，节点公网地址使用 RFC 5737 文档保留网段。节点编号是调度协议中的稳定标识，不代表可连接的主机。示例清单、证书校验参数和服务单元不能直接用于真实部署。

| 组件 | 入口 | 主要职责 |
| --- | --- | --- |
| 网关 | [Go](scripts/token-gateway/) | TLS 入口、请求压缩、回源校验和并发控制 |
| 调度器 | [traffic-slb](scripts/token-gateway/cmd/traffic-slb/) | 候选筛选、负载比较、排队与连接降级 |
| 控制台 | [Node.js 与浏览器端](scripts/token-traffic/) | 流量拓扑、节点负载、DNS 分配和版本比对 |
| 状态推送 | [Python](services/token-fleet/) | 将节点清单、负载和策略转换为各入口的调度状态 |
| DNS 采集 | [快照采集器](services/uptime-traffic/) | 读取并校验 DNS 记录，原子发布观测结果 |
| 命令行 | [只读 CLI](rillmesh) | 校验本地 DNS 和调度快照，区分可用、过期与缺失状态 |

控制台不在请求转发路径上。节点状态缺失时，控制台显示未知值，调度器也不会把缺失的负载数据当作空闲容量。

`./rillmesh status --json` 需要配套的本地采集快照。评估调度算法可以直接运行离线模拟，无需部署网关：

```sh
cd scripts/token-gateway
go run -mod=readonly ./cmd/traffic-slb -simulate
```

## 本地测试

从仓库根目录运行对应组件的测试。网关需要 Go 1.25+，控制台需要 Node.js 22+，采集和调度脚本需要 Python 3.11+。

```sh
(cd scripts/token-gateway && go test -mod=readonly ./...)
python3 -IB -m unittest discover -s services/uptime-traffic/tests
python3 -IB -m unittest discover -s services/token-fleet
python3 -IB -m unittest discover -s services/token-secondary/control/tests
python3 -IB -m unittest discover -s services/token-secondary/metrics
python3 -IB -m unittest discover -s tests
node --test scripts/token-traffic/*.test.cjs tests/*.test.cjs
python3 -IB tools/check_public.py
```

首次运行 Go 命令可能需要下载依赖。若已安装 Chromium，可额外运行控制台的浏览器测试：

```sh
CHROMIUM="$(command -v chromium)" node --test scripts/token-traffic/fleet-browser.test.cjs
```

## 提交前检查

每次新克隆后，在仓库根目录启用本地 Git 钩子：

```sh
git config --local core.hooksPath .githooks
```

如果已有自定义钩子，请在原 `pre-commit` 中调用 `python3 -IB tools/check_public.py --staged` 并传递失败状态。检查扫描本次将提交的完整暂存区，部分暂存时以 Git 中的内容为准。命中后修正文件并重新 `git add`。不带 `--staged` 的命令检查工作区，包括未忽略的新文件。新增截图仍需人工复核。
