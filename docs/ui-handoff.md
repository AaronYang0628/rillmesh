# RillMesh 管理面 · 视觉优化交接

> 可直接交给下一位 Agent：在 `scripts/token-traffic/` 优化现有四个视图的视觉层级、布局、间距和移动端可读性。**不加功能，不减功能，不改业务行为。** 用离线数据开发，交付改动、桌面和手机对比图、测试结果。不要发布到集群。

## 先用五节点预览

从 RillMesh 仓库根目录运行。使用 Node.js 22，无需安装前端依赖、登录 Kuma 或访问 ECS。

```bash
preview=$(mktemp -d)
for n in 3 5 10; do
  node scripts/token-traffic/fleet-demo.cjs "$n" > "$preview/$n.html"
done
echo "$preview/5.html"
```

用浏览器打开输出的 `5.html`，修改源文件后重新生成。它内联真实页面、样式和脚本，替换网络请求，刷新会重置模拟状态。先用 5 台看常用布局，再用 3 台和 10 台看内容伸缩。**不要编辑生成的 HTML**。`index.html`、`panel.js` 和 `simulation.js` 属于单独的 `/lab/` 模拟器，不是管理面首页。

## 文件和边界

| 位置（相对 `scripts/token-traffic/`） | 用途 |
|---|---|
| [observe.html](../scripts/token-traffic/observe.html) | 四个视图、导航、表单与确认框。保留现有 `id`、`data-*`、标签关联和脚本顺序。 |
| [console.css](../scripts/token-traffic/console.css) | 管理面样式，首选修改点。每个节点只用一种颜色表示状态：青色正常、红色告警、灰色暂停或无数据。 |
| [panel.css](../scripts/token-traffic/panel.css) | 只给 `/lab/` 模拟器使用。 |
| [dispatch.js](../scripts/token-traffic/dispatch.js)、[load.js](../scripts/token-traffic/load.js)、[release.js](../scripts/token-traffic/release.js) | 表格、图表、回执行由 JS 动态生成。先看最终 DOM；确需改 JS 时只调整渲染标记和样式类。 |
| [observe.js](../scripts/token-traffic/observe.js)、[members.js](../scripts/token-traffic/members.js) | 路由、刷新、DNS 草稿和节点管理。保留事件、权限、请求与确认时机。 |
| [fleet-demo.cjs](../scripts/token-traffic/fleet-demo.cjs) | 按原始 HTML 匹配样式链接、`defer` 脚本、`#live` 和 Kuma 链接；调整结构时检查离线预览是否仍完整。 |

沿用原生 HTML、CSS、JS 和已有资源。生产有同源 CSP，离线预览禁止联网。不要引入框架、构建链、外部字体、CDN、内联脚本或新依赖。不要改 `.cjs` 服务端、认证、`nav.js`、API、阈值、采样、CLI、部署清单或 Go 网关。不要为了视觉效果改动或编造数据。

## 四个页面怎样算改好

| 视图 | 优先让运维人员看清 | 必须保留的区别 |
|---|---|---|
| `#dispatch` 实时拓扑 | 流量从哪个入口进、由哪台处理、哪个节点要处理；拓扑图在 `dispatch.js` 的 `topologyPanel()` | 入口 ≠ 执行；DNS 权重 ≠ 请求占比。矩阵行是入口、列是执行节点。 |
| `#live` 节点监测 | 总览一台节点一行（`#node-table`），同一时间轴的小曲线；点节点进单机页看异常区间和并发 | 整机出站含私网；共享站点连接数不是模型并发。保留 `#failures`、别名、节点管理和并发确认。 |
| `#releases` 版本与演练 | 目标版本、差异组件、配对、回退复验与各自时间 | 演练通过不代表生产已升级；主机加载新配置不代表旧进程已退出。这里仅供查看。 |
| `#allocation-control` DNS 分流 | 当前值、草稿、预检、确认及云端回读 | 自动与手动、预览与生效要能一眼分清。保留主入口下限、禁用状态、二次确认与取消。 |

## 验收与交付

1. 在 `1366×650`、`1920×950` 和 `375px` 宽下切换四个视图及页内标签，检查长中文别名、十节点矩阵、趋势图、弹窗和刷新。桌面尺寸下页面本身不出现滚动条；长列表和宽表在自己的容器内滚动（滚动条悬停时才显示）。任何尺寸都不得整页横向溢出。
2. 让键盘焦点、选中、禁用、警告和危险操作清楚可辨，不能只靠颜色。保留 `[hidden]`、`aria-current`、`aria-pressed` 和 `role="status"`。缺失/过期数据不能显示为 0 或健康。
3. 只在离线预览操作草稿、别名、切换模式与取消确认。上线入口是 `https://rillmesh.72602.space/`；旧站 `/traffic/` 负责登录交接，不要用真实写操作验收外观。
4. 运行已有测试。浏览器用例需 Chromium，三节点演练需要 Go 1.25+ 和可用的 Go 模块缓存；登录交接用例另需 OpenSSL。检查 `skipped`，缺浏览器时不要声称已做移动端验证。

```bash
CHROMIUM="$(command -v chromium)" node --test scripts/token-traffic/*.test.cjs tests/handoff.test.cjs
git diff --check
git status --short
```

交付时列出改动文件、各视图前后对比、测试通过与跳过项。截图只用模拟数据。发现需要新增功能的问题，单独记录，不在这次改版中实现。
