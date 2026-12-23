# RillMesh

RillMesh 用多台小带宽 ECS 分担 API 请求、压缩上传和流式回包。目标是在现有预算下稳定服务约 50 位用户。当前使用杭州阿里云的 5 台 ECS，每台约 5 位用户是运营观察，不能直接换算为并发上限或容量承诺。

## 请求怎么走

`token.72602.space` → DNS 选择公网入口 → 本机调度器按请求选择本机或私网执行节点 → 压缩网关 → 配对的 minipc 回源服务 → 业务 Ingress。响应仍经原入口返回，调度不能把多条公网带宽合并给单条连接。

`rillmesh.72602.space` 是独立管理入口。Node.js 后端复用 Kuma 登录，读取主机快照，通过受限 Unix socket 调用管理服务。旧 `/traffic/` 保留为登录和书签入口。页面不代理业务请求。

| 任务 | 从这里开始 |
|---|---|
| 仅优化现有页面外观，不加功能 | [给前端 Agent 的交接指南：离线预览、修改边界与验收](docs/ui-handoff.md) |
| 修改转发、压缩和并发限制 | [Go 网关](scripts/token-gateway/README.md) · [请求调度器](scripts/token-gateway/cmd/traffic-slb/README.md) |
| 开发管理页面、API 和模拟数据 | [Traffic](scripts/token-traffic/README.md) · [Deployment 与 Service](manifests/uptimekuma/traffic.yaml) · [独立 Ingress](manifests/uptimekuma/rillmesh-ingress.yaml) |
| 节点管理、部署、网络和回退 | [运维总览](services/token-fleet/README.md) · [分机流程](services/token-fleet/e05-public/README.md) · [待验收事项](services/token-fleet/TODO.md) |
| DNS、采集和历史节点模板 | [控制服务](services/token-secondary/control/README.md) · [DNS 快照](services/uptime-traffic/README.md) · [WRQ](services/token-wrq/README.md) |
| 隔离压缩实验（独立 Go 模块） | [token-test](scripts/token-test/README.md)，仅使用实验身份与合成请求 |

## 本地开发

在 `72602-minipc` 运行 `./rillmesh status` 查看集群快照，Agent 使用 `./rillmesh status --json`。见 [CLI 接口与发布设计](docs/cli.md)。

```bash
./rillmesh release status --host --json  # minipc 发布回执、加载路径及切换前的进程
./rillmesh release status --all --json   # 五台 ECS 与配对回源的运行文件摘要
```

查看[分发与回退演练](docs/cli.md#ecs-隔离分发与回退演练)。[集群概览](https://rillmesh.72602.space/#dispatch)对比入口和执行请求；[版本与演练](https://rillmesh.72602.space/#releases)分别展示全池演练回执和已核验的运行版本。

从本仓库根目录执行。使用 Go 1.25+、Node.js 22 和 Python 3。浏览器预览使用五节点模拟数据，无需账号或线上网关。

```bash
node scripts/token-traffic/fleet-demo.cjs 5 > /tmp/rillmesh-preview.html
node --test scripts/token-traffic/*.test.cjs
node --test tests/cli.test.cjs
python3 -IB -m unittest discover -s tests
(cd scripts/token-gateway && go test -mod=readonly ./...)
(cd scripts/token-test && go test -mod=readonly ./...)
python3 -IB -m unittest discover -s services/token-fleet
python3 -IB -m unittest discover -s services/token-secondary/control/tests
python3 -IB -m unittest discover -s services/token-secondary/metrics
python3 -IB -m unittest discover -s services/uptime-traffic/tests
```

## 代码与运行环境

RillMesh 是网关、面板、主机服务、部署模板及独立实验的唯一源码库。`token-secondary` 和 `token-wrq` 是历史服务前缀。共享 Kuma 主站、Ingress 与 PVC 仍由[集群手册](https://ops.docs.72602.space/installation/monitor/uptimekuma/)管理。

**提交不等于部署。** 原来从 `ops-private` 启动的主机单元已改用 `/opt/rillmesh/current`，存量进程保留到正常重启。ECS 支持只读版本检查和隔离分发演练。操作前读[归仓与运行路径](docs/source-handoff.md)。
