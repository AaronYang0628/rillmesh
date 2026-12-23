# 源码与运行路径

2026-12-23 归仓只改变源码归属。开发目录为 `~/Ops/rillmesh`。提交、推送和离线测试均不发布生产版本。

| 原来源 | 本仓库中的维护位置 |
|---|---|
| `docs@d232798` | `scripts/token-gateway/`、`scripts/token-traffic/`、`manifests/uptimekuma/traffic.yaml` |
| `docs` 工作区中未发布的隔离实验 | `scripts/token-test/`，独立模块，导入于 `33a469b` |
| `ops-private@c36c210` | `services/{token-fleet,token-secondary,token-wrq,uptime-traffic}/` |

`29a536e` 保留两套已提交源码合并时的原始树。`docs` 仍负责共享 Kuma 的登录、导航挂载、Ingress、Service 和 PVC。面板的 ConfigMap 只从 RillMesh 的 `scripts/token-traffic/` 渲染。Kuma 的 `nav.js` 依赖该 ConfigMap。

## 当前主机：只读核验

`72602-minipc` 上 `~/Ops/ops-private/services/` 下的四个旧目录原地保留给存量进程和回退。不要执行 `git clean -x`、覆盖、删除这些目录或将它们指向开发分支。部署目录中可能有本机 Python 环境和证书状态，禁止整目录打包。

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

## 已执行：minipc 主机单元路径交接

2026-12-23，`/opt/rillmesh/current` 指向 `releases/579ae9d73114ebbc553ba219dfc2254db8aa394c` 对应的 root 管理目录。请求号 `d428dee1-4f8a-4c45-8ffa-e2a4abf56e3f`。通过[发布 CLI](cli.md)查询回执，不要将 `current` 指向开发工作树。

切换了 feed 与 observe 两个模板、三份采集单元、预检绑定、两份续签单元、DNS 快照服务与 timer，共 10 个单元文件和一个启用链接。原文件和符号链接在 `/opt/rillmesh/backup/`，任务回执在 `/opt/rillmesh/jobs/`。独立 Certbot 5.12.1 环境按已核验的本地包重建，原账户、证书和密钥仍在所属主机。未触发签发或续签。

配置重载后，原有 14 个常驻进程的 PID 不变，按正常生命周期逐步采用新路径。DNS 快照已在新路径运行成功。每次接手检查 `release status --host`，不要为清空 `preHandoffProcesses` 重启推送。待旧进程退出、定时任务与预检验证完成并另行准备回退后，再评估旧目录清理。

分机专用包仍在各自的 `/opt/token-*/candidate/`，独立安装的控制服务保留自身版本。此次没有替换 ECS 程序、修改 DNS、执行权重或升级面板。五台调度器均与基线一致，所有节点的回源与边缘程序分别配对；47、e04、e05 的配对程序以及 e05 的路由器摘要与统一构建不同。需要升级时重新读取现网。
