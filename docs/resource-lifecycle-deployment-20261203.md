# 后台资源生命周期部署回执

2026 年 12 月 3 日 JST，PR #19 和 #20 已合并。实际部署提交为 `29abe80763d4c93f425e8e9b992e2c4384dd90c8`。

## Actions 与现场验证

- 实际发布运行 https://github.com/sunshaoxuan/clubTivi4bob/actions/runs/46934335035 的测试、打包和激活均成功。
- 云端日志确认网站测试 1,603 项通过，另两项快照并发测试通过。字幕 unittest 在同一工作流中成功。本地独立复核部署与只读快照相关 10 项通过。
- 21 个部署文件的现场 SHA-256 与该提交全部一致。三个消费服务正常，定时器恢复为部署前状态，检查时自动重启数与 OOM 数均为 0。
- 发布暂存目录数量为 0，没有创建服务器历史备份。临时本机部署私钥已删除，专用 Actions 身份限制为固定命令和批准提交。
- EPG 实际读取代码入口返回 200，已激活快照校验通过，41 台、1,782 条节目，41 台均有当前和下一档。这项只读核验没有触发搜索或发布新节目。
- 自动清理器真实执行。停服并确认无字幕会话后清除 631 个旧 UUID 发现目录，共 592,671,026 字节。后续自动盘点 legacyWorkspaces 为 0。已验证字幕缓存保留。

## Mac 实际观察与残留

用户目录的 1.4.9+13 静音实播 Action Movies，能自动显示 Night Train 和下一档 Crimebusters。七种语言、重新查找简体字幕和语言回退文案在实际字幕菜单可见。

当前仍显示查找字幕，没有证明画面出字。自然请求日志出现多次 subtitle_provider_process_budget；现有 worker 把 MemoryError 和 DiscoveryDeferred 合并为退出码 75，无法据此认定具体限额。诊断补充已交回同一个云端会话。不得把本回执视作字幕显示或广告后恢复验收。

## 后续部署前态

同目录 production-source-hashes JSON 已更新为此次验证后的现场前态，供下一次独立发布逐项复核使用。初始 production-full-baseline patch 记录首次部署前的历史差异，不能再当成当前生产摘要。

## 真实发现子进程诊断

PR #21 经 Actions https://github.com/sunshaoxuan/clubTivi4bob/actions/runs/46935060684 实际部署提交 `011c5d8d9cc6003bb45daf8bd7bfe08d49365bca`，21 文件再次匹配。生产自然请求在 UTC 17:57:02 与 17:57:21 分别记录 `subtitle_provider_memory_error`，语言为 en。该标签由子进程捕获 MemoryError 后的固定退出码 76 生成；不能再把它归类为工作区冲突。主服务仍 ready，自动重启数 0，cgroup 用量约 120 MiB。

本机新增诊断 3 项通过。两个 Linux 地址空间限制测试在 macOS 上因 RLIMIT_AS 不支持而失败，Linux 云端 14 项定向和 219 项完整字幕测试通过；本机结果没有算成全部通过。

当前主仓摘要表已更新为诊断版实际现场前态。字幕仍未出字，待云端修复发现负载与地址空间限制不匹配的问题，仍维持 512 MiB 整体服务上限。

## 单 arena 候选的实际边界

PR #22 的单 arena 修复经 Actions https://github.com/sunshaoxuan/clubTivi4bob/actions/runs/46935423900 部署 `1f2aaf90d12a0132f8bb5b0f488e7114c120cb7f`，21 文件匹配。UTC 18:03:56 的自然请求仍记录 subtitle_provider_memory_error（en）。服务仍 ready，用量约 125 MiB。故离线八路样本通过尚未证明真实负载解决，继续完善并发 TLS 上下文持有及解析负载的对照或固定阶段诊断。保留 96 MiB 子进程与 512 MiB 总限额，未宣称字幕出字验收。摘要表已同步本次现场前态。

## TLS 复用与实际验收边界

PR #23 经 Actions https://github.com/sunshaoxuan/clubTivi4bob/actions/runs/46936358560 完成测试、打包及生产激活，提交 `2a09e4185f45995ba197eff9cfb6e278d0ea0eee`。21 文件现场摘要匹配。后台自然请求随后在 UTC 18:12:55 起为 en 和 zh-CN 检索分别返回 4 个候选，观察到的本窗口没有新的 MemoryError，自动重启及 cgroup OOM 计数均为 0。后续服务用量约 79 MiB，暂存发布目录为 0。

必须区分检索请求语种与资源实际语种。实际缓存 Crimebusters (1977) 为 4 个英文版本，zh-CN 及其他非英语状态仍为 identity_pending。此前 subtitle_resources_ready 的 language 字段是请求语种，不能据此宣称存在简体轨道，也不能把缓存命中当作真实冷搜索验收。

正式 EPG 读取入口再读为 200、41 台，Action Movies 当前 Crimebusters，下一档 The Darkest Hour。最后可读取的 Mac 1.4.9 画面仍显示 Night Train 并处于查找字幕，后续窗口操作返回 noWindowsAvailable，无法取得可靠同刻画面。存在前后样本节目上下文差异，尚不能确认具体客户端原因。字幕首次渲染、独立对白误差和广告恢复均未通过本轮验收。不得将资源返回成功或离线测试通过等同于字幕上屏。

云端定向测试 19 项、完整字幕测试 223 项通过。Mac 定向测试 19 项中 16 项通过、3 项按 Linux 平台契约跳过。云端环境已发布，正规环境清单确认 ready 且 runnable=true，仅绑定本仓 main，无额外密钥、全公网关闭。

本轮后台资源整改已实际部署；整体字幕验收仍保持未通过。下一最小步骤为恢复独立可靠的 Mac 窗口观察并同刻核对客户端节目上下文、服务器 programmeKey 及字幕锁定结果，不再重复已通过的整个测试集。摘要表同步为本次部署的实际前态。
