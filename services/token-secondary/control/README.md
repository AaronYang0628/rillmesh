# 示例节点清单

`fleet.json` 是离线配置。`address` 使用 RFC 5737 文档地址，`recordId` 为合成标识。示例校验器仅接受 TEST-NET-2 和 TEST-NET-3，不应替换成真实地址后直接使用。

`fleet.py` 校验稳定 ID、身份、带宽与 DNS 状态并生成清单版本。`controller.py` 处理预检；写入适配器依赖独立权限和云端回读。面板请求不能替换节点清单或目标身份。
