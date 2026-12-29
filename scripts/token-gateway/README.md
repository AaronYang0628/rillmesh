# HTTP 网关

网关成对工作：边缘端按请求条件压缩上传，回源端校验压缩帧、限制解压大小并转发。返回流沿原连接传输。两端各自执行并发控制。

- `cmd/ingress`：根据 SNI 和就绪状态为新连接选择入口。
- [cmd/traffic-slb](cmd/traffic-slb/)：为每个 HTTP 请求分配执行节点。
- `cmd/traffic-feed`：接收有界、单向的调度状态。
- `compression.go`：资源检查、压缩级别选择、同请求对照统计。

## 本地验证

```sh
go test -mod=readonly ./...
go vet -mod=readonly ./...
go run -mod=readonly ./cmd/traffic-slb -simulate
```

默认测试使用临时身份和本机监听器。涉及外部链路的测试需要显式启用及独立测试环境。
