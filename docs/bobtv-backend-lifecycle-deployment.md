# BobTV 后端资源生命周期交付

GitHub Actions 固定并测试提交 SHA。手动运行时先从 `main` 选择提交生成交付包，默认只暂存产物。激活需要显式勾选 `activate`，并通过 GitHub Environment `bobtv-production` 的审查。工作流使用 GitHub 托管 runner。

## 生产入口

按 PM 核对后的实际路径安装。示例使用独立部署账户 `bobtv-release`。账户只需读取两份现场基线文件，写入部署锁和自己的暂存目录，并调用经审批的本地激活程序。接受 SSH 的账户不应有通用 root 或 sudo 权限。

安装接收端为 root 所有的 `/usr/local/libexec/bobtv/receive_resource_lifecycle.py`。将以下 wrapper 安装为 root 所有且仅管理员可写的 `/usr/local/libexec/bobtv/receive-resource-lifecycle`。核实进程实际使用的路径后再填写示例路径。锁文件父目录应由管理员创建并限制访问。

```bash
#!/bin/bash
set -euo pipefail
if [[ ${SSH_ORIGINAL_COMMAND-} =~ ^bobtv-resource-lifecycle-activate\ ([0-9a-f]{40})$ ]]; then
  commit="${BASH_REMATCH[1]}"
else
  exit 64
fi
exec /usr/bin/python3 /usr/local/libexec/bobtv/receive_resource_lifecycle.py "$commit" \
  --epg-store /opt/bobtv/site/epg_store.py \
  --programme-guide /opt/bobtv/live-subtitles/current-client/programme_guide.py \
  --lock /var/lib/bobtv-release/activation.lock \
  --activator /usr/local/libexec/bobtv/activate-approved-backend
```

安装接收端和 wrapper 的命令示例：

```bash
sudo install -d -o root -g root -m 0755 /usr/local/libexec/bobtv
sudo install -o root -g root -m 0644 website/deploy/receive_resource_lifecycle.py /usr/local/libexec/bobtv/
sudo install -o root -g root -m 0755 receive-resource-lifecycle /usr/local/libexec/bobtv/
sudo install -d -o bobtv-release -g bobtv-release -m 0700 /var/lib/bobtv-release
sudo sshd -t
```

`activate-approved-backend SHA ARCHIVE` 由 PM 提供并验证。它应只应用已审核的后端变更，保留现场配置和状态，验证最终活动版本并返回真实退出码。启用前，PM 应在隔离环境分别演练成功、激活失败与恢复。激活程序应清理自己的临时数据。接收端另行校验包、提交和两份运行文件的 SHA-256 并自动清理接收暂存。回退通过审核并重部署 GitHub 上的固定源提交。生产不保留部署备份。

## 专用 SSH 公钥及 GitHub 设置

由 PM 在受控终端生成只用于这条工作流的 Ed25519 密钥对。生产部署账户的 `authorized_keys` 只登记对应公钥，使用如下受限条目。占位符以实际公钥替换。

```text
restrict,command="/usr/local/libexec/bobtv/receive-resource-lifecycle" ssh-ed25519 <专用公钥的Base64字段>
```

`restrict` 禁用终端、转发和用户启动脚本。forced command 只接受工作流的固定命令与 40 位 SHA。普通 shell、SFTP、SCP 和其他命令应被拒绝。用独立可信渠道核对部署主机指纹，将对应 SSH 主机公钥通过环境密钥绑定提供给 runner。工作流应用严格主机校验。

| GitHub Environment `bobtv-production` | 用途 |
|---|---|
| Variable `BOBTV_DEPLOY_HOST` | 专用部署主机 |
| Variable `BOBTV_DEPLOY_USER` | 专用部署账户 |
| Secret `BOBTV_DEPLOY_SSH_KEY` | 专用机器身份的私钥 |
| Secret `BOBTV_DEPLOY_KNOWN_HOSTS` | 已独立核验的主机公钥条目 |

先运行只暂存的 workflow dispatch 并核对提交和 Actions 测试结果。安装后用专用账户验证普通 SSH 命令被拒。PM 确认生产实际文件与 `PRODUCTION-BASELINE.sha256` 一致后，才通过 Environment 审查触发激活。任何现场哈希差异都要求重新核对，切勿绕过接收端。

## 旧字幕工作目录

维护日志提供 `legacyWorkspaces`、`entriesScanned` 和 `legacyScanLimited`。旧版 UUID 目录没有所有者租约，在线巡检只计数。需要移除它们时，PM 先停止全部仍可能使用旧布局的字幕服务，确认没有运行中的旧工作者或打开的文件，并审查匹配的实际目录。据此清理后再启动已升级服务。新布局中的四个槽由工作者和清理程序使用同一文件锁。
