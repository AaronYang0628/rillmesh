<div align="center">

<img src="docs/images/banner.png" alt="RillMesh：小带宽机器，凑出一张网" width="100%">

<br>

**用几台小带宽的云服务器，给内网的 API 服务拼一个公网入口。**<br>
*Small cloud instances, one shared edge: weighted DNS, per-request dispatch, compressed upload — and a one-screen console to run it.*

<br>

![Go](https://img.shields.io/badge/Go-1.25%2B-00add8?logo=go&logoColor=white)
![Node.js](https://img.shields.io/badge/Node.js-22-339933?logo=nodedotjs&logoColor=white)
![Python](https://img.shields.io/badge/Python-3.11%2B-3776ab?logo=python&logoColor=white)
![架构](https://img.shields.io/badge/%E6%9E%B6%E6%9E%84-5%20%C3%97%20ECS%20%2B%20minipc-0d9488)
![预览](https://img.shields.io/badge/%E9%A2%84%E8%A7%88-%E5%AE%8C%E5%85%A8%E7%A6%BB%E7%BA%BF-10d3b0)

<br>

[✨ 它做什么](#-它做什么) · [🧭 请求怎么走](#-请求怎么走) · [📸 控制台导览](#-控制台导览) · [🧱 工程上的执念](#-工程上的执念) · [⚡ 离线预览](#-离线预览控制台) · [🗂 仓库地图](#-仓库地图) · [🧪 测试](#-测试) · [🔧 生产运维](#-生产运维) · [🔒 安全边界](#-安全与数据边界)

</div>

<br>

<p align="center">
  <img src="docs/images/topology-normal.png" alt="实时拓扑：47 把 20 个请求分流给 115，其余各回本机" width="96%">
</p>
<p align="center"><sub>
  控制台「实时拓扑」，模拟数据。流带粗细就是请求数，跨机分流单独画弧，所有请求最终回到内网的 minipc。编号详解见<a href="#-控制台导览">控制台导览</a>。
</sub></p>

内网的 minipc 跑着真正的业务，公网上是 5 台杭州阿里云 ECS，标称带宽 3 Mbps（`47` 临时开到 10 Mbps）。单靠任何一台都撑不住什么流量，RillMesh 把它们编成一张网：DNS 把用户散到各台，每台再按请求把忙不过来的活让给空闲的机器，较大的请求压缩后再传回内网。

目标很务实：**在现有预算下，让约 50 个用户用得稳定。** 每台约 5 位用户是运营观察，不是并发上限，也不是容量承诺。

## ✨ 它做什么

- 🧭 **分流分两层**：权威 DNS 按权重决定用户连哪台入口；入口上的调度器再为**每个请求**挑执行节点，可以把请求经私网让给另一台。
- 🗜 **压缩上传**：`32 KiB – 10 MiB` 的对话类 JSON（`/v1/chat/completions`、`/v1/responses`、`/v1/messages`）用 Zstd 压缩后走 SSH 隧道回内网，响应不压缩、沿原入口返回；超出上限的请求会被拒绝。
- 🖥 **一屏控制台**：流量拓扑、节点负载、DNS 分流、版本演练一屏看完，不用滚动；告警节点在图上直接变红，点节点就能暂停 DNS、调并发、查异常。
- 🎚 **DNS 权重可视化调整**：拖动滑块分配比例，先「检查方案」预检、再确认才生效；也可以一键全部切回 `47`。
- 🤖 **自动分流**：按持续负载小幅调整 DNS 比例，故障恢复后逐步接回流量；手动暂停的节点保持暂停。
- 🧪 **隔离演练**：新版本先分发到隔离目录核对文件 SHA-256，复验通过只说明文件就位——**演练成功不等于升级**。
- 📟 **只读 CLI**：`./rillmesh status --json` 一条命令拿到集群快照，Agent 可以直接消费，不用登录面板。

## 🧭 请求怎么走

```mermaid
flowchart LR
    U["用户"] -- "① DNS 按权重给出入口" --> E["入口 ECS"]
    E -- "② 调度器按请求挑执行节点<br/>可以经私网让给另一台" --> X["执行节点 ECS"]
    X -- "③ Zstd 压缩<br/>经各自的 SSH 隧道" --> M["minipc 回源网关"]
    M -- "④ 解压" --> B["业务 Ingress"]
    B -.-> M
    M -.-> X
    X -.-> E
    E -. "响应沿原入口返回，不压缩" .-> U
```

几点容易想错的地方：

- **DNS 只决定连哪台，不转发流量**；DNS 权重、应答比例、请求占比是三个不同的数。
- **跨机分流不能把带宽叠给同一条连接**。响应一定从用户连上的那台出去；跨机是让空闲机器分担压缩和回传。
- **请求正文发出去之后不会换一台重发**，避免同一请求被执行两次。只有执行节点在收正文前明确回复「已满」时，才改派一次。
- 调度器不可用时，新连接直接交给本机网关；`47` 上本机网关也不可用时，再退回原来的 Web 透传。**并发满了不算不可用**——但 `47` 有个例外：它的网关健康检查在持续满载时也会失败，HAProxy 会随之退到透传。

## 📸 控制台导览

> 每张图都是离线模拟数据，编号标注对应图下方说明。控制台复用 Uptime Kuma 登录，只有指定的管理员账号能改配置。

### 1. 实时拓扑：流量从哪来，到哪去

左到右是 DNS 分配、入口接收、跨机分流、执行处理和回源。**流带粗细就是请求次数**，虚线是 DNS 解析分配——它只分配入口，不经手流量。正常状态就是顶部首图的样子。

告警时整条链路变红，点任意节点打开操作面板：暂停 DNS、调整并发（8–24 之间，不能为 0）、查异常记录。**暂停 DNS 不是立即排空**——缓存约 10 分钟，已有连接和进行中的请求继续完成，页面上分别显示权重、在途请求和剩余连接。

<p align="center"><img src="docs/images/topology.png" alt="实时拓扑：120 满载告警" width="96%"></p>
<p align="center"><sub>
① 顶部一句话概括集群状态；② 「流量拓扑 / 调度矩阵 / 排队与异常」三个视角切换；③ 47→115 的跨机分流弧；④ minipc 回源，响应经原入口返回。右侧面板直接给出 120 的实时负载和操作按钮。
</sub></p>

### 2. 节点监测：谁最忙，一眼排序

一台节点一行：出入站 Mbps 对规划带宽、网关并发对上限、CPU、可用内存和一分钟请求数，全部带迷你趋势线。顶部直接给出最忙节点和**分流建议**（建议只是建议，不会自动生效）。

<p align="center"><img src="docs/images/nodes.png" alt="节点监测：115 最忙，给出分流建议" width="96%"></p>
<p align="center"><sub>
① 最忙节点和分流建议，建议不会自动生效；② 每行节点的出入站迷你趋势线，虚线是规划带宽；③ 异常计数按进程启动后累计，转发失败、拒绝、上游 5xx 分开列。
</sub></p>

### 3. DNS 分流：拖滑块，先预检再确认

左侧拖滑块分配权重，`47` 至少保留 1%；中间是当前比例与自动分流开关；右侧是权威 DNS 的实际应答核对——**应答比例不代表业务请求量**，两者分开画，防止误读。

<p align="center"><img src="docs/images/dns.png" alt="DNS 分流：滑块调权，先预检再确认" width="96%"></p>
<p align="center"><sub>
① 拖滑块分配权重，剩余部分归 47，确认前不会生效；② 自动分流按持续负载小幅调整，手动暂停的节点保持暂停。右栏是权威 DNS 的实际应答核对，应答比例不代表业务请求量。
</sub></p>

### 4. 版本与演练：文件对了，不代表升级了

按 SHA-256 比对每台节点的运行文件与目标版本，边缘网关和回源服务的配对单独核对。演练只切换隔离目录里的文件，**不动生产进程**；页面也明确区分「演练回执」和「运行版本核验」。

<p align="center"><img src="docs/images/releases.png" alt="版本与演练：3 台节点的运行版本与目标不同" width="96%"></p>

## 🧱 工程上的执念

- **宁可显示「未知」，也不显示假数据。** 某台的数据缺失或过期，页面上就是缺失和过期——不会画成 0、不会算作空闲、更不会当成健康。
- **提交不等于部署。** 合并代码、跑通测试都不构成发布授权；生产变更要在运维环境按手册单独执行，写操作超时先只读核对，绝不直接重放。
- **离线可测。** 控制台用模拟数据完整复刻，3、5、10 节点随意切，写操作只在页面内存里生效；测试套件全离线，不需要任何真实凭据。
- **密钥不出主机。** 云厂商密钥、证书私钥、授权回执留在所属主机；面板 Pod 本身没有云密钥，写操作由主机上的服务再次校验后才执行。
- **不多执行一次。** 调度服务不重放已提交的请求；故障转移只在收正文前改派，同一请求不会被两台机器各执行一遍。

## ⚡ 离线预览控制台

不需要账号，不连任何服务器，需要 Node.js 22+：

```bash
node scripts/token-traffic/fleet-demo.cjs 5 > /tmp/rillmesh.html
```

用浏览器打开 `/tmp/rillmesh.html`。`5` 可以换成 3 到 10；里面全是模拟数据，登记、调权、调并发只在页面内存里生效，刷新就复原。加 `--slb` 会用真实的调度器代码离线计算七种分流场景（需要 Go 1.25+）。

代码在远程机器上时，起一个只监听本机的静态服务，再用 `ssh -L` 转发到本地浏览器：

```bash
dir=$(mktemp -d)
node scripts/token-traffic/fleet-demo.cjs 5 > "$dir/index.html"
python3 -m http.server 8788 --bind 127.0.0.1 --directory "$dir"
# 本地：ssh -L 8788:127.0.0.1:8788 用户名@远程机器，打开 http://127.0.0.1:8788/
```

## 🗂 仓库地图

| 目录 | 内容 |
| --- | --- |
| [scripts/token-gateway](scripts/token-gateway/README.md) | Go：压缩网关、SNI 入口路由、[请求调度器](scripts/token-gateway/cmd/traffic-slb/README.md) |
| [scripts/token-traffic](scripts/token-traffic/README.md) | 控制台页面和它的 Node.js 后端；`index.html`（`/lab/`）是早期的两节点模拟器 |
| [services/token-fleet](services/token-fleet/README.md) | 在 minipc 上管理多台节点：推送调度状态、自动调权、装机、组网（[待办](services/token-fleet/TODO.md)） |
| [services/token-secondary](services/token-secondary/README.md) | `115` 的服务，加全部节点的清单和 DNS 控制服务（[只读预检](services/token-secondary/control/README.md)、[实际写入](services/token-secondary/control/rollout-adapter-README.md)） |
| [services/token-wrq](services/token-wrq/README.md) | `120` 的服务 |
| [services/uptime-traffic](services/uptime-traffic/README.md) | 定时读取阿里云 DNS 现状，控制台和调度都依赖它 |
| [scripts/token-test](scripts/token-test/README.md) | 独立的压缩对比实验，不在生产请求路径上 |
| `rillmesh`、`ops/` | 只读状态 CLI 与发布、演练工具 |
| [manifests/uptimekuma](manifests/uptimekuma/traffic.yaml) | 控制台在 Kubernetes 里的部署清单与[独立 Ingress](manifests/uptimekuma/rillmesh-ingress.yaml) |

节点固定编号 `47`、`115`、`120`、`e04`、`e05`，页面上可以起别名，但命令和配置一律用编号。`47` 比较特殊：与其他站点共用 HAProxy，是保底恢复入口，不能暂停，DNS 权重至少 1%。`token-secondary`、`token-wrq` 是早期起的名字，仍在生产使用；加第 6 台要改代码（如 `services/token-fleet/slb_stream.py`），不是在页面上登记就能接入调度。

## 🧪 测试

需要 Node.js 22+、Python 3.11+、Go 1.25+；`ops/release.py` 的暂存与切换步骤只在 Python 3.14 下运行（只读和演练子命令不强制）。全部离线：

```bash
node --test scripts/token-traffic/*.test.cjs tests/*.test.cjs

# 加上浏览器测试（需要 Chromium 与 OpenSSL；找不到 Chromium 时自动跳过）
CHROMIUM="$(command -v chromium)" node --test scripts/token-traffic/*.test.cjs tests/*.test.cjs

python3 -IB -m unittest discover -s tests
python3 -IB -m unittest discover -s services/token-fleet
python3 -IB -m unittest discover -s services/token-secondary/control/tests
python3 -IB -m unittest discover -s services/token-secondary/metrics
python3 -IB -m unittest discover -s services/uptime-traffic/tests

(cd scripts/token-gateway && go test -mod=readonly ./...)
(cd scripts/token-test && go test -mod=readonly ./...)
```

两点说明：`scripts/token-traffic/auth.test.cjs` 有一项会读运行时的 `/run/uptime-traffic/nodes.json`，开发机上没有这个文件时该项失败（期望 400，得到 503）；Go 测试第一次运行需要下载依赖。

## 🔧 生产运维

生产环境在另一套机器上。登录 minipc（`72602-minipc`），在仓库根目录先用**只读**命令看现状：

```bash
./rillmesh status --json                  # 全池 DNS 与调度状态快照
./rillmesh release status --host --json   # 本机发布情况
./rillmesh release status --all --json    # 全部 ECS；需 aaron、sudo -n 和到各台的 SSH，一台不通整条报错
```

动手之前记住：

- DNS 权重和调度权重分开配置，但不是互不影响：某台 DNS 权重设为 0，它的调度权重也会变成 0；DNS 状态超过 6 分钟没更新，**所有节点调度权重清零**，各入口退回本机处理。
- 控制台可以改 DNS 权重、开关自动分流和调整并发，**不能**改调度策略文件 `policy.json`。
- 不要把测试流量打到生产入口；写操作结果不明时，先用只读命令核对，不要直接再提交一次。
- `~/Ops/ops-private/services/` 下的旧目录还在给运行中的进程和回退用，不要删除、覆盖或链接到开发目录；`/opt/rillmesh/current` 只指向固定的发布版本。
- 不要为了清掉 `preHandoffProcesses` 或排查页面去重启 `traffic-slb-feed@` 推送；`ops/unify.py` 只用于已经执行过的那一次维护，不是升级命令。

详细步骤：[命令行与发布](docs/cli.md) · [运行路径与回退](docs/source-handoff.md) · [节点运维](services/token-fleet/README.md)。控制台地址是 <https://rillmesh.72602.space/>。只改页面外观的话先读 [UI 交接指南](docs/ui-handoff.md)；让 Agent 接手前读 [AGENTS.md](AGENTS.md)。

## 🔒 安全与数据边界

- **凭据**：云密钥、证书私钥、授权回执和运行快照留在所属主机，不进仓库、不进面板 Pod；写操作由主机上的 Unix socket 服务再次校验后执行。
- **身份**：控制台复用 Uptime Kuma 登录态换短时会话，只有指定的管理员账号能写，其余只读；页面不代理业务请求，关闭面板不会停掉网关。
- **数据**：采集快照只读；某台数据缺失或过期时界面如实显示「未知」，绝不补零或借用其他节点的数据。
- **注入面**：预览页 CSP 为 `default-src 'none'`，内联脚本和样式按 SHA-256 哈希逐块放行，网络请求一律禁止；线上版只加载同源文件，不依赖任何第三方资源。

<div align="center">

<br>

**如果它让半夜的告警好看了一点，那这些折腾就值了。**

</div>
