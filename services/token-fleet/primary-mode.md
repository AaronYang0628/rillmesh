# 47 · Token 压缩开关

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

核验 `SHA256SUMS` 和 `minipc/check-alias`。只使用 `/etc/token-p47`、`/opt/token-p47/candidate`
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
