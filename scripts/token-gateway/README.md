# HTTP 网关

网关成对工作：边缘端按请求条件压缩上传，回源端校验压缩帧、限制解压大小并转发。返回流沿原连接传输。两端各自执行并发控制。

- `cmd/ingress`：根据 SNI 和就绪状态为新连接选择入口。
- [cmd/traffic-slb](cmd/traffic-slb/)：为每个 HTTP 请求分配执行节点。
- `cmd/traffic-feed`：接收有界、单向的调度状态。
- `compression.go`：资源检查、压缩级别选择、同请求对照统计。
- `health_link.go`：边缘配置不同的 `-peer` 和 `-backup` 时，最近 10 秒内常规回程的限额同步成功，轻量、无请求体的 `GET /health` 才使用第二条回程的独立 mTLS 连接池。两条回程必须通向同一配对回源端。同步过期时重新检查常规回程。第二条回程发生传输错误后，后续检查在 30 秒内走常规路径；不重放失败请求。健康请求仍受原并发限制。

边缘回环诊断接口 `GET /link-status` 提供进程启动以来的路径计数：`healthRequests` 统计符合条件的健康请求，`isolated` 统计实际选用独立连接池的次数。`healthFailures` 和 `businessFailures` 分别是健康路径与其他路径的代理错误；对应的 `healthCanceled`、`businessCanceled` 是其中的取消子集。按路径分类无法识别调用者，不能将计数直接等同于用户请求失败。原 `/metrics` 保持兼容。

## 本地验证

```sh
go test -mod=readonly ./...
go vet -mod=readonly ./...
go run -mod=readonly ./cmd/traffic-slb -simulate
```

默认测试使用临时身份和本机监听器。涉及外部链路的测试需要显式启用及独立测试环境。
