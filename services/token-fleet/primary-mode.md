# 47 · Token 压缩开关

2026-12-21 已部署并通过 Traffic 的同一控制 socket 开启。只对
`token.72602.space` 的新 TLS 连接选择压缩后端。47 的 DNS 身份和主站
全站采集仍按 `passthrough` 记录，**实际开关以 HAProxy 运行态为准**。
HAProxy reload / 重启后默认透传；确认配置、证书、配对限额和回程均正常，
刷新 Traffic 状态后按需重新开启。不要依靠 DNS 比例判断是否已开启。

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

API: `GET /traffic/primary-mode` / `POST`，沿用管理员校验和同源保护。
主机服务只接受 UID 65532 的 `/mode` 请求，通过固定的 `ecs-99`、严格主机密钥校验和
固定程序读取 HAProxy master socket。不得将管理 socket、SSH 或配置文件交给 Pod。
单独安装 `primary_{edge,mode}.py` 到 `/opt/token-secondary-control/`（root:root 0644），
使用匹配的 `controller.py`、`fleet.py`，安装并启用 `token-primary-mode.socket`。
只读回验后再发面板。此操作本身不接入压缩、不修改 HAProxy。

* `native`：尚无压缩后端，走原透传。`passthrough`：后端处于 MAINT。
* `compressed`：后端 UP，精确 Token SNI 才走本机压缩。`fallback`：后端 DOWN，
  新连接回到原 Web 后端，检查恢复后可重新使用压缩。检测窗口内的失败请求不能重放。
* `{"mode":"passthrough"}` 不依赖 DNS、负载、验收文件或开启票据，撤销已有票据，
  将固定服务器置为 MAINT，再读运行态。HTTP 成功不等于已有 HTTP/2 连接已结束。
* `{"mode":"compressed","ticket":"…"}` 要求 90 秒内的一次性票据，重新核对两条
  Web 路径、精确配置、验收文件、本机严格 TLS 和 `/health`。进程重启使票据失效。
  页面只传操作名及票据；无任意主机、地址、端口、文件、命令或站点参数。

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
   默认 `disabled`，每次 reload 都回透传。保留原 WireGuard 主路径和 SSH 备用。
   验证 `MAINT`、原两条路径、精确 SNI、非 Token 站点及其他前端。不能仅凭 HAProxy
   配置语法通过就签发验收记录。
3. 完成上述验收后，运维才能在 47 独立写入 `/etc/token-primary/accepted.sha256`
   （已获确认的 HAProxy 配置 SHA-256 十六进制文本，目录和文件 root 所有、禁止组和
   其他用户写入）。配置变更后重新核验。切换时核对日志、连接及失败计数；使用独立证书
   指纹区分透传与压缩。DNS 变更不是验证步骤。
4. 紧急回退：页面「切回透传」。管理页不可用时，在已验证的 47 维护会话通过
   `/run/haproxy-master.sock` 发 `@1 disable server token47_compression/edge`，
   用 `@1 show stat` 回读 MAINT；核对 Token 公网证书、健康、其他入口和两条回程。
   保留网关直到旧流结束。必要时撤下验收文件、恢复已验证的原配置并平滑 reload。
   回滚管理页之前先确认透传，再恢复 ConfigMap 并停止控制 socket 和服务。

本机测试：`HAPROXY=/path/to/haproxy python3 -IB -m unittest discover -s . -p test_primary.py`。
只在临时目录使用合成 TLS、独立 master socket 和随机 loopback 端口。
