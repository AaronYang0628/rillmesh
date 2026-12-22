# 47 · Token 默认压缩与自动透传

2026-12-22 已将压缩设为默认路径。只对
`token.72602.space` 的新 TLS 连接选择压缩后端。47 的 DNS 身份和主站
全站采集仍按 `passthrough` 记录，**实际开关以 HAProxy 运行态为准**。
HAProxy reload / 重启后继续使用健康的压缩后端；健康检查失败时自动透传，
恢复后自动回到压缩。Traffic 只读状态，DNS 比例不能用于判断实际线路。

* 47：`token-p47-edge.service`，`/usr/local/bin/token-p47-gateway`，私有配置和
  独立证书在 `/etc/token-p47/`。`/etc/token-primary/before-compression.cfg` 为
  首次部署前备份。恢复前核对其后的共享入口变更，不直接覆盖新配置。
* minipc：`token-p47-origin.service`、`token-p47-limit.socket`、`token-p47-metrics.service`、
  `token-p47-cert.timer`。用户服务 `token-p47-link@19861`、`token-p47-link@19865`。
  `/opt/token-p47/candidate/verify-private.sh` 核验二进制及两条 mTLS 链路；压缩中运行
  `python3 -IB /opt/token-p47/candidate/verify-ingress.py --receipt` 核验独立证书及业务路由。
  证书使用 `application` 中 `token-p47-*` 的 CertificateRequest 和现有
  `lets-encrypt` HTTP-01 签发；密钥仅留 47。续签与其他入口独立。
* 专属统计 `/run/uptime-traffic/p47-load.json` 和 `p47-incidents.json`。
  读取总请求数时注意包含 HAProxy 健康检查；`encoded`、`plain`、`wire` 仅统计
  满足压缩条件的请求。47 的 `/usr/bin`、`/proc`、`/sys` 对普通用户不可遍历，
  采集程序只预开固定只读文件，降至 nobody 后再读取和请求 loopback 指标。
  独立并发初始验收 24，核对 `totals.originLimit` 和 `history[-1].limit` 一致。
* 上线前使用 `CANDIDATE_LINK_INSTANCE=p47` 的隔离 fixture 验证六路并发、字节一致性、
  SSE 取消和不重放。**生产 origin 运行时不可运行 fixture**。上线实测开启、切回透传、
  再次开启，核对独立/原证书、存量 TLS 连接、其他 SNI 和 6 个 HAProxy frontend。
  邮件的 `mailu` server 无主动检查，`no check` 是原始状态；检查须比对变更前基线。

Traffic 在 `GET /traffic/dns.json` 中为所有已登录用户返回 `primary` 状态；
旧 `/traffic/primary-mode` 接口已移除，不再颁发切换票据。
主机服务只接受 UID 65532 的 `GET /mode` 请求，通过固定的 `ecs-99`、严格主机密钥校验和
固定程序读取 HAProxy master socket。不得将管理 socket、SSH 或配置文件交给 Pod。
单独安装 `primary_{edge,mode}.py` 到 `/opt/token-secondary-control/`（root:root 0644），
使用匹配的 `controller.py`、`fleet.py`，安装并启用 `token-primary-mode.socket`。
只读回验后再发面板。此操作本身不接入压缩、不修改 HAProxy。

* `native`：尚无压缩后端，走原透传。`passthrough`：后端处于 MAINT。
* `compressed`：本机压缩后端 UP；若请求调度也已启用，精确 Token SNI 优先走调度器。
  `fallback`：本机压缩后端 DOWN，
  新连接回到原 Web 后端，检查恢复后可重新使用压缩。检测窗口内的失败请求不能重放。
* 手动维护只通过已验证的运维会话执行。`primary_edge.py off` 无需验收文件；
  `on` 重新核对双回程、当前配置摘要和本机严格 TLS `/health`。两者只影响运行态。

## 47 请求级调度与回退

`primary_edge.schedule` 仅在已核对的压缩规则前增加 `token47_scheduler`，由
`web_https` 检查 Token SNI。调度器与原压缩网关均健康时，客户端 TLS 原样转至
`127.0.0.1:23443`。HAProxy 用独立连接检查 `23444/ready` 及 `23443` 的公信证书、
主机名与 TLS 握手，检查失败退回本机压缩，原 Web 主备路径仍承担最终透传。
`/traffic/dispatch.json` 用已核配置摘要和两个 HAProxy 后端的运行态判断调度状态。

在 `72602-minipc` 用 `expansion_public.py 47 "$NEW_DIRECTORY"` 生成独立的
`front.conf` 和续签检查单元；不要安装专属入口的 `direct.conf`。本机 `traffic-slb`
通过 systemd 只读凭据加载 `token-p47` 的公信证书。仅对 47 做切换时不调整 DNS；
先临时撤出 47 的执行权重并核实无跨机在途，再重启尚未接管公网的调度器。
平滑重载前校验完整配置、所有六个前端、其他 SNI、两条 Web 回程和私有双回源。
回读 Token 新连接、分配计数、直连回退、其他前端基线后再恢复执行权重。

需要仅撤回请求调度时，通过已验证的 47 master socket 发送
`@1 disable server token47_scheduler/front`，核对 `MAINT`、本机压缩 `UP` 及公网响应。
恢复调度前检查证书、`/ready` 及各执行节点，再发送 `@1 enable server token47_scheduler/front`。
运行态控制不跨配置重载；持久回退请核对后恢复 `/etc/token-primary/before-scheduler-eba68a32429d/`
内的配置及对应验收摘要，先 `haproxy -c` 再平滑重载。勿覆盖后续其他站点的改动。

## 47 接入门槛

在私有工作目录生成独立的 `token-p47` 部署包。使用核实的 47 主机名、固定 ED25519
指纹和当前 ingress-controller ClusterIP。生成器不连接远端，不产生公钥、私钥或 DNS 清单。

```sh
python3 -IB prepare_primary.py --hostname "$PRIMARY_HOST" --fingerprint "$PRIMARY_PIN" \
  --ingress "$INGRESS_CLUSTER_IP" "$NEW_DIRECTORY"
```

核验 `SHA256SUMS` 和 `minipc/check-alias`。47 上 `/opt` 仅 root 可进入，使用
`/usr/local/bin/token-p47-gateway`（root:root 0755），不放宽 `/opt` 的权限。
使用 `/etc/token-p47`、minipc 上的 `/opt/token-p47/candidate`
和单独的 `token-p47` 身份。回源端 19861、19865，指标 19862 和 47 本机 19844，
控制 socket `limit-p47.sock`。保留现有 `token-primary-metrics` 全站采样；压缩专属采样
和配对限额需单独验收。`verify-ingress.py` 验证切入后的公网证书，不能替代切入前的
本机定向验收。开关的验收记录位于独立的 `/etc/token-primary`，部署包不生成该文件。

1. 从 `72602-minipc` 验证别名和主机身份。单独部署 loopback `127.0.0.1:19843`
   的 Token 网关、独立证书及续期、私有回源、配对上限和监测。不在 47 启动独占 80/443
   的 direct 服务。验收证书、两条回源、登录、OAuth、Helper、API、SSE、WebSocket、
   取消、字节一致性、不重放和并发上限；核对其他站点和邮件的现有基线。
2. `primary_edge.candidate(original_text)` 离线生成候选 HAProxy 配置。人工审阅差异、
   备份原配置，确认没有其他覆盖或状态文件，执行 `haproxy -c`，经授权平滑 reload。
   首次准备使用 `disabled`，保留原 WireGuard 主路径和 SSH 备用。
   验证 `MAINT`、原两条路径、精确 SNI、非 Token 站点及其他前端。不能仅凭 HAProxy
   配置语法通过就签发验收记录。
3. 完成上述验收后，运维才能在 47 独立写入 `/etc/token-primary/accepted.sha256`
   （已获确认的 HAProxy 配置 SHA-256 十六进制文本，目录和文件 root 所有、禁止组和
   其他用户写入）。配置变更后重新核验。切换时核对日志、连接及失败计数；使用独立证书
   指纹区分透传与压缩。DNS 变更不是验证步骤。
4. 首次验收完成后用 `primary_edge.promote` 仅移除该已核后端的 `disabled`。
   备份配置及摘要，检查语法后平滑重载。核对六个前端、两条回程、非 Token SNI、
   独立叶证书及健康，再更新验收摘要。首次默认压缩前的恢复副本在
   `/etc/token-primary/before-standard-1e6b87505405/`；恢复前确认无后续配置变更。
5. 紧急回退：在已验证的 47 维护会话通过
   `/run/haproxy-master.sock` 发 `@1 disable server token47_compression/edge`，
   用 `@1 show stat` 回读 MAINT；核对 Token 公网证书、健康、其他入口和两条回程。
   保留网关直到旧流结束。此操作不跨 reload；需持久透传时，恢复对应的禁用配置
   和验收摘要，检查语法、平滑 reload 后重新核对运行态。

本机测试：`HAPROXY=/path/to/haproxy python3 -IB -m unittest discover -s . -p test_primary.py`。
只在临时目录使用合成 TLS、独立 master socket 和随机 loopback 端口。
