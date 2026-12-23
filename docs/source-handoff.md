# 源码与运行路径

2026-12-23 归仓只改变源码归属。开发目录为 `~/Ops/rillmesh`。提交、推送和离线测试均不发布生产版本。

| 原来源 | 本仓库中的维护位置 |
|---|---|
| `docs@d232798` | `scripts/token-gateway/`、`scripts/token-traffic/`、`manifests/uptimekuma/traffic.yaml` |
| `docs` 工作区中未发布的隔离实验 | `scripts/token-test/`，独立模块，导入于 `33a469b` |
| `ops-private@c36c210` | `services/{token-fleet,token-secondary,token-wrq,uptime-traffic}/` |

`29a536e` 保留两套已提交源码合并时的原始树。`docs` 仍负责共享 Kuma 的登录、导航挂载、Ingress、Service 和 PVC。面板的 ConfigMap 只从 RillMesh 的 `scripts/token-traffic/` 渲染。Kuma 的 `nav.js` 依赖该 ConfigMap。

## 当前主机：只读核验

`72602-minipc` 上 `~/Ops/ops-private/services/` 下的四个旧目录原地保留为运行副本。负载推送、调度观测、DNS 快照、证书续签、采集和预检仍依赖它们。不要执行 `git clean -x`、覆盖、删除这些目录或将它们指向开发分支。部署目录中可能有本机 Python 环境和证书状态，禁止整目录打包。

从本仓库完整克隆核对最初交接的文件，仅读取当时 Git 树列出的路径，不遍历本机状态。若有差异先核对发布记录，不能自动覆盖：

```bash
./rillmesh status --json
python3 -IB - <<'PY'
import hashlib, pathlib, subprocess
base = pathlib.Path.home() / 'Ops/ops-private'
tree = subprocess.check_output(['git', 'ls-tree', '-r', '29a536e', '--', 'services'], text=True)
bad = []
for row in tree.splitlines():
    meta, name = row.split('\t')
    mode, kind, digest = meta.split()
    path = base / name
    if kind != 'blob' or path.is_symlink() or not path.is_file():
        bad.append(name)
        continue
    raw = path.read_bytes()
    if (hashlib.sha1(b'blob %d\0' % len(raw) + raw).hexdigest() != digest
            or bool(path.stat().st_mode & 0o111) != (mode == '100755')):
        bad.append(name)
print('files:', len(tree.splitlines()), 'mismatches:', bad)
raise SystemExit(bool(bad))
PY
```

## 未来安装：尚未执行

新模板将原先引用源码仓库的主机路径固定在 `/opt/rillmesh/current/services/`。该目录应是已审核、只读的独立发布内容，保留 `services/` 相对目录。禁止直接指向 `~/Ops/rillmesh`。分机生成的专用包仍安装在各自的 `/opt/token-*/candidate/`，已安装的控制服务也有独立版本。不要用当前源码推断运行版本。

切换前要单独确认维护范围，先验证 Python 依赖、ACME `venv` 与持久化状态、控制目录只读绑定、定时器链接和回退副本。更新 unit 文件及引用路径需要独立发布；不要仅凭源码归仓重载 systemd。逐项验证 DNS 快照和五路 feed 的新鲜度、面板观测、两端限额与证书检查。未完成验收前保留旧路径。
