# 控制台

在仓库根目录运行 `node scripts/token-traffic/fleet-demo.cjs 4 --mesh > rillmesh-demo.html`，用浏览器打开生成的文件。模拟器把样式和脚本内联，使用内存数据替代网络请求，刷新后重置。

| 视图 | 入口 | 关注点 |
| --- | --- | --- |
| 实时拓扑 | `dispatch.js` | 接收量、执行量、跨节点分配、排队与拒绝 |
| 节点监测 | `load.js` | 并发、出站带宽、采样时间和异常 |
| DNS 分配 | `observe.js` | 当前配置、草稿、预检和回读 |
| 版本对比 | `release.js` | 运行文件差异与隔离演练结果 |

`observer.cjs` 服务于管理请求，`auth.cjs` 校验来源和会话。面板不参与转发，也不持有云端凭据。`index.html` 是单独的模拟器，主界面由 `observe.html` 和 `console.css` 定义。
