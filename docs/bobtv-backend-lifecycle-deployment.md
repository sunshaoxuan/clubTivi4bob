# BobTV 后端资源生命周期交付

GitHub Actions 固定并测试提交 SHA。手动运行时先从 `main` 选择提交生成交付包，默认只暂存产物。激活需要显式勾选 `activate`，并通过 GitHub Environment `bobtv-production` 的审查。工作流使用 GitHub 托管 runner。

## 注册复核

合并基线 `77b9d19` 的工作流已通过 `actionlint` 1.7.11 静态检查，7 段 shell 脚本通过 `bash -n`。PM 已独立确认 10 项针对性测试通过。本次注释变更用于让合并产生一次明确的工作流文件变更事件。注册和手动触发仍需在 GitHub 上验收，404 的原因尚未确认。

## 生产入口

按 PM 核对后的实际路径安装。示例使用独立部署账户 `bobtv-release`。账户需读取审批清单中的现场源码，写入接收锁和自己的暂存目录，并调用经审批的本地激活程序。接受 SSH 的账户不应有通用 root 或 sudo 权限。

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
  --site /opt/bobtv/site \
  --subtitles /opt/bobtv/live-subtitles/current-client \
  --lock /var/lib/bobtv-release/activation.lock \
  --activator /usr/local/libexec/bobtv/activate-approved-backend
```

安装接收端和 wrapper 的命令示例：

```bash
sudo install -d -o root -g root -m 0755 /usr/local/libexec/bobtv
sudo install -o root -g root -m 0644 website/deploy/receive_resource_lifecycle.py /usr/local/libexec/bobtv/
sudo install -o root -g root -m 0755 website/deploy/activate_approved_backend.py /usr/local/libexec/bobtv/
sudo install -o root -g root -m 0755 receive-resource-lifecycle /usr/local/libexec/bobtv/
sudo install -d -o bobtv-release -g bobtv-release -m 0700 /var/lib/bobtv-release
sudo install -d -o root -g root -m 0700 /var/lib/bobtv-backend
sudo sshd -t
```

### 逐文件批准与激活

将以下 launcher 安装为 root 所有、权限 0755 的 `/usr/local/libexec/bobtv/activate-approved-backend`：

```sh
#!/bin/sh
exec /usr/bin/sudo -n /usr/local/libexec/bobtv/activate_approved_backend.py "$@"
```

用 `visudo` 安装仅允许这个 Python 文件及固定参数格式的 sudoers 规则。以下规则要求 sudo 1.9.10 或更新版本，并假定接收端以默认 `/tmp` 创建暂存目录：

```text
bobtv-release ALL=(root) NOPASSWD: /usr/local/libexec/bobtv/activate_approved_backend.py ^[a-f0-9]{40} /tmp/bobtv-release-[A-Za-z0-9_]{8}/backend[.]tar[.]gz$
```

使用 Python 3.12.3。保留生产现有的 Scrapling 和 ipytv 依赖，并核对生产现有的 EPG 目录查询、轮次观测、市场保护及来源注册表模块。归档不重新安装未修改的生产模块。将审批计划写入 root 所有、权限 0600 的 `/etc/bobtv/backend-release.json`。以下为结构示例，必须填写本次选定文件的全部现场和目标摘要。将 `jobs` 填成生产实际安装且会加载这些模块的后台定时任务，包含备份和清理。需要核对目录时使用 `systemctl cat` 及 `readlink -f`。逐文件通过 `sha256sum` 计算现场值，并从已审查的固定 SHA 通过 `git show "$sha:$file" | sha256sum` 计算目标值。新文件只有在明确允许不存在时才将 `before` 设为 `[null]`。

```json
{
  "site": "/opt/bobtv/site",
  "subtitles": "/opt/bobtv/live-subtitles/current-client",
  "jobs": ["bobtv-data-backup", "bobtv-prune", "bobtv-catalog", "bobtv-epg-publisher"],
  "releases": {
    "<40位提交SHA>": {
      "website/epg_store.py": {"before": ["<现场SHA256>"], "after": "<提交中的SHA256>"},
      "tools/live_subtitles/discovery_worker.py": {"before": [null], "after": "<提交中的SHA256>"}
    }
  }
}
```

接收端校验归档与提交，随后激活器按主机审批计划复核每份待写文件。首发时将包内 `PRODUCTION-BASELINE.json` 的全部条目与 PM 核验的现场源码逐项对照。接收端检查每个现存文件的 SHA-256，以及每个 `null` 条目确实不存在，随后激活器复验整个审批计划。任何未批准的现场差异都拒绝部署。生产路径中的 `app.py` 等未列入此次部署的文件不在归档清单和写入范围内。

激活器先停止定时器，再停止其工作进程和服务，复核现场后逐文件原子替换，确认先前活跃的服务可启动，再恢复原活动定时器。失败时在内存中保留的原文件用于逆序恢复，磁盘不保留部署备份。验证包括本次写入的数据和每个被启动服务的 systemd 状态。PM 仍需确认 API、真实节目和字幕行为。

系统断电或激活器被强制杀死后，管理员可从已经核验的 GitHub 固定 SHA 重建包。准备该 SHA 的审批项，为每个文件列出允许恢复的实际前态摘要，从干净的检出用 `git archive --format=tar.gz --output=/tmp/bobtv-recovery.tar.gz "$sha" -- <已批准文件...>` 生成包，然后执行：

```bash
sudo /usr/local/libexec/bobtv/activate_approved_backend.py "$sha" /tmp/bobtv-recovery.tar.gz --recover
sudo systemctl status bobtv.service bobtv-epg-api.service bobtv-client-subtitles.service
rm -- /tmp/bobtv-recovery.tar.gz
```

`--recover` 恢复预期运行的服务和启用的定时器。只有管理员本地使用此模式。用 `journalctl`、本机健康请求和 PM 现有验收流程核对恢复结果。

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

先运行只暂存的 workflow dispatch 并核对提交和 Actions 测试结果。安装后用专用账户验证普通 SSH 命令被拒。PM 确认生产实际文件与 `PRODUCTION-BASELINE.json` 一致后，才通过 Environment 审查触发激活。任何现场哈希差异都要求重新核对审批计划。

## 旧字幕工作目录

维护日志提供 `legacyWorkspaces`、`entriesScanned` 和 `legacyScanLimited`。旧版 UUID 目录没有所有者租约，在线巡检只计数。需要移除它们时，PM 先停止全部仍可能使用旧布局的字幕服务，确认没有运行中的旧工作者或打开的文件，并审查匹配的实际目录。据此清理后再启动已升级服务。新布局中的四个槽由工作者和清理程序使用同一文件锁。
