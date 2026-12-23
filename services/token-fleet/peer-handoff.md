# Traffic 跨账号网络授权 · 见面操作单

47 **所属账号**统一管理授权。115 与 120 的网络要直接互通；47 主机不做中转，也不需要改压缩。对等连接不传递路由。

## 简化办理（推荐）

已有专用 RAM 用户时不用再创建。拿到运维方预填的 `traffic-节点名.html` 后，只将对应的一份交给该账号持有人。用浏览器打开，点「复制配置」和「打开阿里云」，本人登录后粘贴到 ROS 编辑器。选定授权范围、核对资源并确认后，回传「输出」中的 `NetworkReceipt` 即可。两端可分开办。模板不会执行对等连接或切流。

运维方在私有目录用下面的命令生成，每台节点的清单项包含 `VpcId`、`SwitchId`、`InstanceId`、`GroupIds`（字符串数组）。仅使用已核对的资源 ID。生成器不访问网络；ROS 在成员账号内查询交换机实际绑定的路由表，若未固定唯一安全组则查询指定实例的第一个安全组，仅用于只读授权。授权范围同下表。不要将生成物、节点清单或真实 ARN 提交到仓库。

```sh
python3 -IB peer_card.py "$INVENTORY" 115 Request "$PRIVATE/traffic-115.html" --operator "$OPERATOR_ARN"
python3 -IB peer_card.py "$INVENTORY" 120 Accept "$PRIVATE/traffic-120.html" --operator "$OPERATOR_ARN"
```

下方为没有预填页时的手工操作流程。使用预填页后直接跳到「回到 47 账号」。

## 出门前：47 账号持有人

1. 当前运维环境使用的是 47 所属账号。在该账号的 [RAM 控制台](https://ram.console.aliyun.com/) 查找专用身份 `traffic-vpc-ops`。若已存在，核对用途，记录完整 ARN，跳过创建步骤。不要使用主账号、现有 DNS 写入身份或整个账号的 `:root`。
2. 仅在确认不存在时，由 47 所属账号的管理员在 [资源编排 ROS](https://ros.console.aliyun.com/) 使用 `peer-center.ros.yaml` 创建资源栈。核对预览仅含一个 RAM 用户。成功后复制输出的 `OperatorArn`，与 RAM 控制台核对。此步骤没有登录密码、AccessKey 或任何云资源操作权限。
3. 当面给对方核对这个 ARN 和同目录的 `peer-member.ros.yaml`。模板不含凭据。先确认对方同意授权范围，账号持有人自己登录和操作。其他账号不运行 `peer-center.ros.yaml`。

## 见面时：115、120 各自的账号持有人

1. 地域选**杭州**，从 ECS 实例详情找到本机 VPC、主网卡交换机和安全组。在 VPC 控制台查询**该交换机实际关联的路由表**。记录四个 ID（`vpc-…`、`vsw-…`、`vtb-…`、`sg-…`）。
2. 在 [资源编排 ROS](https://ros.console.aliyun.com/) 创建资源栈，选「使用已有模板」并输入 `peer-member.ros.yaml`，填写运维身份 ARN 和上面四项。核对 47 的账号和身份名。不要在 47 账号运行成员模板。
3. 按本人同意的范围选择 `AccessMode`，先在控制台校验模板，核对资源预览和权限，再由本人提交。

   | 选项 | 权限 |
   |---|---|
   | `Inspect`（默认） | 查询指定 VPC、交换机、路由表、安全组和本账号对等连接。没有写权限。 |
   | `Request`（115 发起端） | 在查询基础上，允许在本账号发起对等连接，并在指定路由表内增删自定义路由。 |
   | `Accept`（120 接收端） | 在查询基础上，允许在本账号接受对等连接，并在指定路由表内增删自定义路由。 |

   阿里云的发起和接受操作不能按单个 VPC 限制；路由写权限覆盖所选表内的自定义路由，不限某一条。若账号还承载其他业务或不愿授予这些权限，选 `Inspect`，由持有人在控制台自行完成网络变更。模板不授权修改安全组、删除对等连接、管理 ECS、RAM、账单或 DNS。
4. 成功后只需交给运维方：节点名、输出的 `MemberRoleArn`、所选模式和上述四个资源 ID。通过私下渠道交接。无需转发账号密码、验证码、Cookie、AccessKey 或 STS 令牌。
5. 记录资源栈名称。需要停止写权限时，把模式更新成 `Inspect`；撤销委派时，删除此专用栈并核对角色和策略已移除。已签发的临时会话可能仍需等待过期。撤销角色不删除已经建立的网络连接。

## 回到 47 账号

只给 `traffic-vpc-ops` 绑定允许扮演这两个具体成员角色的策略。以下值必须换成上一步真实输出；后续新增账号时逐个追加，不用通配符。

```json
{
  "Version": "1",
  "Statement": [{
    "Effect": "Allow",
    "Action": ["sts:AssumeRole"],
    "Resource": ["<115 的 MemberRoleArn>", "<120 的 MemberRoleArn>"]
  }]
}
```

角色互信与程序登录是两件事。先在 47 所属账号为专用身份配置经授权的认证方式，再通过 72602 运维环境验证两端只读访问、现有对等连接、实际路由表和冲突。两端 VPC 都是 `172.16.0.0/12`，不要把整个 `/12` 指到对端。两个交换机网段分别是 `172.19.224.0/20`、`172.29.160.0/20`；先核对各自其他交换机和系统路由，再预检只到对端主机的目标路由。若需要调整安全组，由各账号持有人单独处理。创建连接、接受、配置路由和切换生产是独立步骤，模板均不执行。

## 47 端认证和只读核验

`GrantResult = TrafficPeerAssumeRoles` 仅是中心栈的输出。实际验证在 `72602-minipc` 上由 `aaron` 运行，使用 `peer_check.py` 和现有官方 Tea OpenAPI SDK。运行目录 `~/.local/state/traffic-vpc-ops/` 权限 `0700`，其中 `check` 为已审核脚本的 `0700` 安装副本。`members.json` 权限 `0600`，`operator` 固定为专用用户 ARN，`members` 按节点 ID 索引两端已核对的回执，并分别加上实测的 `privateIp`。真实回执与凭据均不入库。

首次由本人在交互终端输入 **47 的 `traffic-vpc-ops`** 专用程序凭据，不要把密钥放入命令、聊天或日志。脚本先核对 `GetCallerIdentity`，匹配后才用 `systemd-creds --user` 在本机加密保存为 `operator.cred`（`0600`）。已有凭据不会被覆盖；不使用 DNS、其他 RAM 用户或成员账号的密钥。

```bash
~/.local/state/traffic-vpc-ops/check --setup
```

后续执行 `~/.local/state/traffic-vpc-ops/check --check`。每端使用独立的 15 分钟只读 STS 会话，核对角色、VPC、交换机、所绑路由表、安全组、对端主机路由和匹配的对等连接数量。该结果不证明写权限或网络可达性。转入变更前另查完整路由表、现有连接状态与规则，执行预检。撤销专用本机访问时先在 47 禁用相应专用 AccessKey，再清理本机 `operator.cred`；不要修改共享凭据。

若出现「47 专用身份已核实」后再报「角色回读不匹配」，不必重新创建密钥。先核对安装副本的版本和 STS 返回格式。[AssumeRole](https://help.aliyun.com/zh/ram/developer-reference/api-sts-2015-04-01-assumerole) 中的 `role/角色名/会话名` 与 `assumed-role/角色名/会话名` 是两种会话标识形式。核验时必须匹配完整账号、角色名和会话名，同时核对临时身份类型及两次返回的会话 ID。不能用只含角色名的静态 ARN 代替会话标识。

`DescribeRouteEntryList` 有时省略 `TotalCount`。按 `NextToken` 读完结果后对实际条目计数；若返回了总数，必须与条目数相符。缺少总数和条目列表、重复令牌、重复条目、路由表或目标地址不符时，不能认定「没有路由」。对等连接也要核对两个 VPC 端点。

## 杭州 115 → 120 创建预检

在核对两张完整路由表、确认没有其他路径冲突后，由维护代理从 `72602-minipc` 执行：

```bash
/home/aaron/.local/venvs/alidns/bin/python -IB /home/aaron/Ops/ops-private/services/token-fleet/peer_dryrun.py --dry-run
```

该命令先复用两端只读检查。若已存在目标主机路由或匹配的对等连接，停止并核实原有资源。仅对 115 再申请一次限于发起操作的短会话，核对其临时身份。发送前核对实际 HTTPS 表单中唯一的 `DryRun=true`，没有真实创建模式。只有阿里云明确返回 `DryRunOperation` 才算通过，不能据此认定接收端、路由或业务流量已就绪。遇到身份不匹配或不确定的结果，先核实状态，不重复提交。

## 按节点对扩展

旧 `members.json` 和 `hangzhou-115-120.json` 仅用于原连接。扩展时在同一私有目录另建
`mesh-members.json`（0600），保留原 operator、115 和 120 的完整回执，增加独立核验的
e04、e05 回执及其私网地址。逐项核对 VPC、交换机、路由表、安全组、账号和方向，按原始
字节计算清单 SHA-256。不要把回执、真实 ARN 或凭据放入仓库。

`peer_expand.py` 用 `mesh-members.json` 仅允许 115 发起到 e04、e05 的两条连接。每次只操作一对，
先用 `--connect 115 e04 "$APPROVED_SHA256"` 创建并核实，再按同样参数使用
`--routes`、`--verify`。使用上述 SDK 解释器。每次变更前审查完整路由表和可用的
下一跳；操作只针对对端私网 IP 的 `/32`。`--rollback` 只撤销该对回执中可明确验证
的路由，不能删除连接。回执为 `hangzhou-<发起端>-<接受端>.json`，沿用同一把锁。
在重新执行任何未确认的请求前，先回读云端。其他方向需独立核准对应发起、接收和路由权限。

`mesh_grants.py` 在 47 的运维主机离线生成两个 ROS 模板，只供各账号持有人核准。
用 `python3 -IB mesh_grants.py "$PRIVATE_NETWORK_JSON" "$NEW_PRIVATE_DIR"`。
47 模板在本账号为现有专用用户创建本地角色及扮演权限，允许发起和接收、读取网络信息及
管理选定路由表的自定义路由。120 和 yh 分别使用另一份模板，各自只给现有成员角色
补充发起权限，不删除原接收和路由权限。对等操作覆盖本账号，不限单一 VPC；不用给
rxt 或 115 增加授权。模板不创建对等连接或路由；操作完成后可按需删除额外授权栈。
角色授权不能代替对每一对真实端点、完整路由表、网络互通和主机身份的独立核验。

核验中心授权后，另建 `mesh-grants-5/mesh-47.json`（0600），保留原 `operator`
及四个成员项，增加 `members["47"]`（节点 `47`，`Both`，本账号角色、完整资源回执
和实测私网地址，与 `mesh-grants-5/receipt-47.json` 一致）。此清单 `extraRequest` 为空列表，
仅供 115→47，47→120/e04/e05。每个发起账号单独核准后，从 `mesh-47.json` 复制原始成员及
操作员，仅改顶层 `extraRequest`，在 `mesh-grants-5/` 下排他新建 0600 文件并固定摘要：
`mesh-request-e04.json` 仅列 `["e04"]`，用于 yh→rxt；`mesh-request-120.json` 仅列
`["120"]`，用于 120→yh/rxt。后一账号获批时不要重新生成前者。
同一对的回读和回退必须保留首次提交时的清单及摘要。不得重用原 115/120 的回执。

## 已授权的 115 ↔ 120 互联

由 `72602-minipc` 上的维护代理操作。核对两端所有者、交换机所绑的表和 `members.json` 与本次批准清单一致，`APPROVED_SHA256` 必须来自事先核对过的清单。以下步骤分别执行，上一阶段两端回读不一致时停止。

```bash
cd /home/aaron/Ops/ops-private/services/token-fleet
py=/home/aaron/.local/venvs/alidns/bin/python
"$py" -IB peer_connect.py --connect "$APPROVED_SHA256"
"$py" -IB peer_routes.py --routes "$APPROVED_SHA256"
python3 -IB verify_peer.py
```

`peer_connect.py` 分别预检、发起和接收，核对同地域、两端归属、连接方向和 `Activated / Normal`。`peer_routes.py` 先对两端执行主机路由预检，再依次写入和回读。115 端仅指向 `172.29.168.162/32`，120 端仅指向 `172.19.239.145/32`，下一跳为本次连接。`verify_peer.py` 由两端各自绑定本机私有地址，严格验证对方的 TLS 主机名、独立证书和 `/health`，不发送登录、模型或业务请求。443 是连通性检查目标，不能作为 L7 对端回送地址。

全表读取中，阿里云的隐式系统路由可能返回空字符串 `RouteEntryId`。仅当本表 `System` 路由为 `Available` 且非目标主机路由时，才允许用表与规范化网段去重。这个临时标识不用于写入或回滚；目标自定义路由仍须核对真实 ID。

`~/.local/state/traffic-vpc-ops/hangzhou-115-120.json` 保存受限操作回执，不入库。只读复核用 `peer_connect.py --verify` 和 `peer_routes.py --verify`（仍传同一摘要）。失败后先核验云端；不要清空回执或重发结果未知的请求。需要撤回时先排空依赖该链路的业务，再执行：

```bash
"$py" -IB peer_routes.py --rollback "$APPROVED_SHA256"
```

仅删除回执中的路由，必须同时匹配标识、表、目标、名称和唯一下一跳。删除后核对两个目标均已消失。此权限不包含删除对等连接；如需彻底解除连接，由任一账号持有人在控制台核对后删除。以上流程不调整安全组、DNS 权重或网关监听器。

参考：[RAM 跨账号授权](https://help.aliyun.com/zh/ram/use-cases/use-a-ram-role-to-grant-permissions-across-alibaba-cloud-accounts) · [VPC 对等连接与网段重叠](https://help.aliyun.com/zh/vpc/vpc-peer-to-peer-connection) · [对等连接 RAM 权限](https://help.aliyun.com/zh/vpc/developer-reference/api-vpcpeer-2022-01-01-ram)
