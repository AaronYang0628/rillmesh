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

分机专用包仍在各自的 `/opt/token-*/candidate/`，独立安装的控制服务保留自身版本。初次交接时 47、e04、e05 的配对程序和 e05 路由器摘要与基线不同，已在下列独立维护窗口处理。

## 2026-12-23：五节点运行版本与独立管理入口

审核构建 `579ae9d`，隔离演练 `814813d6-f5bf-4bcf-b965-7f0413bf585c`。先撤出执行权重，每次只处理一台，按 e04、e05、47 顺序分别切换配对回源及边缘程序。e05 另暂停 DNS，间隔超过 600 秒回读，确认无在途时通过调度器优雅关闭释放复用连接，在 80/443 清空后更新 SNI 路由器。47 使用精确 Token SNI 的运行态透传，恢复后检查全部六个前端、邮件与双 Web 回程。没有替换 HAProxy 或调度器二进制。

12:30（北京时间）从 `/proc` 核对 19 个运行文件全部匹配，[CLI 手册](cli.md)记录分机备份后缀 `.before-579ae9d` 与逆序回退方式。DNS 各 20、TTL 600、自动关闭，L7 各 1，各入口 5/5 就绪，配对限额均为 24。验收窗口 5 分钟内调度拒绝、后端 503 和调度传输失败均为零。yh、rxt 各有一个两端同时记录转发错误的采样区间，不等于已确认的用户请求失败。

管理页面迁至 [rillmesh.72602.space](https://rillmesh.72602.space/)，`monitor/rillmesh` 独立 Ingress 与证书；`uptime-traffic` 仍使用 Kuma 的同源登录交接。运行版本和演练回执分别展示。域名切换需回退时，先恢复 `28a1130` 的面板 ConfigMap 并重启 **uptime-traffic**，验证原 `/traffic/` 入口后再撤独立 Ingress。不要删除共享入口、PVC 或证书 Secret。
