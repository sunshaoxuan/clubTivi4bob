# 国外频道 EPG 缺失调查

## 目标与范围

用户反馈大量国外电视台缺少 EPG，尤其是美国频道，询问是否能从网站取得节目表。本批先验证美国代表频道的公开节目表及 BobTV 当前抓取、匹配、公开分发状态，给出有证据的缺失原因和补齐路径。

本批先进行只读调查及调查文档记录。用户随后明确要求“API有问题要修复，不能放任”，本批增加公共 API 403 的定位、必要修复及双节点验收。授权范围覆盖该 API 故障的最小代码或服务配置修复；不发布客户端、不修改频道节目数据、不扩大 EPG 抓取策略。上一批主分支推送授权不自动延伸为本批推送授权。

## 方法与步骤

1. 核对本地版本、现有 EPG 来源、频道身份规则和发布链路。
2. 查询美国电视台官方节目表及当前可用的节目数据服务，抽查具体频道、时区和地区版本。
3. 读取公开频道目录及 EPG 清单，区分来源缺失、身份匹配缺失、节目时间覆盖不足与分发状态。
4. 将已验证结论、待确认项和建议实施边界记录在本文件。

## 完成标准与验证

- 至少给出三个当前有节目表的美国频道实例，附直接来源。
- 基于当前配置及公开运行数据说明 BobTV 覆盖情况，无法确认的项明确记录。
- 区分全国网络、地方加盟台、东西岸版本及线性频道与影视轮播，避免错误套用节目表。
- 仅文档变化检查事实、链接、范围和 diff 格式；没有代码变化时不运行构建或全量测试。

## 调查结果

### 已验证的 EPG 覆盖

- 本地版本为 e53999f；通过 git fetch 查到最新主分支 a6e159469050c08102ec05e00e7aade56f36e9a2，代码结论以最新主分支为准。
- 2026-11-09 22:14 JST，经项目既有 cndrp 中继读取公开目录与 EPG manifest，并验证两份 gzip 快照 SHA-256 和字节数。公共目录 9,100 个频道，其中 countryCode=US 有 1,179 个，1,134 个带 epgId。国家标记包含拉美版本等情况，本数值不代表已逐一审核的美国本土电视台数量。
- 当前公共 EPG 快照含 2 个台北广播频道、399 条节目，美国频道为 0。AMC 美国东岸、Hallmark 东岸已有 epgId，但该快照没有对应节目。统计排除私人订阅 EPG。
- 正式证据：[public-coverage.json](verification/foreign-epg-20261109/public-coverage.json)。原始完整目录仅在内存处理，证据未保存线路 URL。
- 最新静态源注册 9 个，美国来源仍只有 TVmaze 剧集诊断。自动搜索支持官网节目页发现，新 HTML/JSON 格式会进入 format_adapter_review_required，需要解析适配。入库还有频道版本匹配及节目时间覆盖条件。

### 官网节目表抽查

- [AMC](https://www.amc.com/schedule)：当日搜索抓取有 11 月 9 日、ET 时区与电影时段；直接文本抓取为动态框架，数据请求尚未验证。
- [Hallmark Channel](https://www.hallmarkchannel.com/schedule)及[Hallmark Family](https://www.hallmarkfamily.com/schedule)：直接取得节目名称、时段与日期导航。Family 官网确认原名 Hallmark Drama。
- [MeTV](https://www.metv.com/schedule)：主 Agent 取得 Chicago / WWME 页面，研究 Agent 取得 Phoenix / KMEE 页面，证实节目页会按地区变化。
- [TVmaze API](https://www.tvmaze.com/api)定义按国家、日期查询的剧集日程，不能以其条目数量推导全天播出覆盖。
- 调查确认存在可研究的官网来源，持续抓取、适配及公共发布尚未实施。

## API 故障修复批次

### 用户纠正与当前证据

用户要求发现 API 故障后继续修复。主站两个公开 manifest 的 Python 默认请求均返回 Cloudflare 403，正文 error code: 1010。既有 cndrp 中继相同公开 API 返回 200。须进一步确定真实客户端 User-Agent、Cloudflare 拦截条件与生产应用响应。

### 方法、边界和验收

1. 用真实客户端请求头及普通服务端请求做有界复现，保存状态码和安全响应元数据。
2. 检查当前入口、部署配置及可用管理渠道，基于根因选最小修复。配置变更先保存现状和回滚方式。
3. 正式验证覆盖主站及中继的目录/EPG manifest、不可变快照哈希、ETag 行为、错误路径和相关访问边界。仅对实际变更执行对应测试或配置检查。
4. 公共 API 修复与 EPG 覆盖扩充分别验收。没有部署或运行证据时不得宣称线上已修复。

### 定位与最小修复

- 对默认 Python UA 与 BobTV UA 做单变量对照：默认 UA 持续 403/1010，BobTV/1.1.18+113 正常 200。Cloudflare 官方 [1010 说明](https://developers.cloudflare.com/support/troubleshooting/http-status-codes/cloudflare-1xxx-errors/error-1010/)建议客户端使用明确的应用标识。
- 客户端、EPG 校验及发布链路已有应用 UA。本次检测请求已修正。四组真实 API 读取通过：主站和中继的目录/EPG manifest 200、ETag 304、快照 200 且哈希/长度/频道数量正确、未知快照 404，双节点版本和哈希一致。证据：[api-verification.json](verification/foreign-epg-20261109/api-verification.json)。
- 独立审查发现 website/network_probe_agent.py 的共享请求头遗漏 UA，领取任务和提交结果都可能触发相同拦截。新增本批成员为这一处小型明确修复、对应 HTTP 契约回归和既有区域探针文档更新。由主 Agent 直接实施。
- 代码基于最新主分支建立 codex/public-api-probe-ua 分支；保留此前国家导航提交与旧任务临时文件。
- 验证计划：先让真实请求头回归用例在旧实现失败，再补 UA；合并区域相关与新测试为快速验证，冻结候选后执行一次 website/tests 全量。没有 Flutter/UI 改动，客户端全量及视觉验收不适用。
- 生产核对只读取两节点文件哈希、是否设置 UA、是否有探针配置及服务。首次 SSH 被本地 OpenSSH 拒绝，原因是已有 OneDrive 私钥 ACL 过宽；后续使用权限收紧的任务专属副本，保留原私钥不变。不得输出密钥或 bearer token。

### 实施与验证进度

- 修复内容仅为区域探针共享请求头增加 `BobTV-Network-Probe/1.0`，领取任务和提交结果使用同一标识。既有 bearer 认证、禁止重定向、媒体验证和发布规则保留。
- Windows 原生 pytest 首次在收集阶段缺少 Linux `fcntl` 模块，未执行测试。改用既有 Docker Linux 引擎和 Python 3.12 容器，安装项目声明依赖。旧实现的回归用例得到 1 failed / 5 passed，失败为期望复现的 403；修复后新测试与既有区域测试合计 22 passed，1 条现有 FastAPI 测试依赖弃用告警。
- Linux 全量 website/tests 在最终代码冻结后启动一次。依赖、命令和文件哈希分别保存于 python-dependencies.txt 和 candidate.json；后续仅文档/证据写入，不变更正在验证的代码。
- 生产只读核验成功：ccnode 已安装的探针文件哈希与 Git 基线一致，确实缺少 UA；该机没有 probe-agent.json 或 probe 单元。cndrp 没有该脚本、配置或 probe 单元。见 probe-preflight.json。
- 新探针 UA 对真实主站公开 EPG API 得到 200，对未认证 probe-targets 得到 401，证明识别请求后仍要求认证。未向生产提交模拟探测结果。见 probe-transport.json。
- 独立只读代码复核通过，无阻断项。待全量通过后只同步 ccnode 上已经安装的这一份文件，保存备份、检查旧/新哈希并保留属主权限；运行内存编译和隔离 GET/POST fixture，不启用探针或重启服务。

### 正式验证的环境失败与最小重跑

首次 Linux 全量结果为 1,407 passed / 4 failed / 1 warning。4 项全部来自 test_tablet_updates.py，刚写出的包含模拟 PE/ELF 内容的 ZIP 在 Windows 共享挂载目录再次打开时得到 PermissionError，未进入安装包架构断言。原始完整日志保留于 website-tests.txt。API 相关测试已经通过。

失效输入为 pytest 临时文件环境：`/work/.task-tmp/api-probe-20261109/pytest-full` 实际为 Windows 共享挂载。最小复测仅 test_tablet_updates.py，改用验证容器专属 `/tmp/bobtv-api-probe-20261109`，保持代码和依赖不变。若定向通过，按项目精确候选全量要求在相同原生 Linux 临时文件环境再执行一次完整 website/tests，保留首轮证据和新日志。容器内任务目录随本次验证容器删除。

### 最终验证及交付

- Linux 原生临时目录的安装包定向复测 6 passed。该目录第一次调用时父目录未创建，fixture 设置阶段报 FileNotFoundError；创建任务父目录后复测通过，无产品代码修改。
- 第二轮完整网站测试：**1,411 passed，1 warning，193.99 秒**。代码及依赖文件哈希与冻结候选一致。首轮和最终日志、依赖版本、汇总分别见 website-tests.txt、website-tests-linux-tmp.txt、python-dependencies.txt、test-results.json。
- 已将修复同步到 ccnode `/opt/bobtv/site/network_probe_agent.py`。旧哈希 `48a77e7a47812ef977f6ee262d2d222f7461aa927e1dc536306469b256cf41b8`，新哈希 `17f5f396cb83106a8619288cc37782ff6b54d04d32e8a106de971bc685918897`，与本次受测文件完全一致。原子替换保留属主和权限，安装前后内存编译及隔离 GET/POST fixture 均通过。
- 备份为 `/opt/bobtv/backups/probe-user-agent-20261109-oahgq2np`，含原文件与 receipt.json。需要回滚时恢复该备份文件并核对旧哈希；本次没有服务重启。探针仍未配置或启用，未执行真实区域媒体测量，未提交模拟生产结果。
- 2026-11-09 22:35 JST 部署后主站和 cndrp 的目录、EPG manifest 均为 200，同类版本和哈希一致。目录按既有任务更新至新版本，EPG 仍为原有两个广播频道。见 deployment.json 和 post-deployment.json。
- 文档、语法、证据 JSON 与 diff 格式完成检查；没有客户端或 UI 修改，不创建安装包或正式 Release。

### 最终验收矩阵

| 项目 | 结果 | 证据与边界 |
| --- | --- | --- |
| 美国官网节目表存在性 | PASS | AMC、Hallmark Channel、Hallmark Family 官方页面；AMC 的直接文本获取仅动态框架 |
| 当前公共 EPG 覆盖核验 | PASS | 公共快照校验，美国 0 个；私人订阅不在本批统计内 |
| 主站 403 根因区分 | PASS | 默认 urllib 签名 403/1010，真实 BobTV 与明确工具 UA 200 |
| 区域探针同类遗漏修复 | PASS | 共享 UA、新旧回归、22 项聚焦测试、1,411 项正式全量 |
| 单文件生产同步 | PASS | 旧/新哈希、可恢复备份、编译及隔离请求检查 |
| 双节点部署后可用性 | PASS | 四个 manifest 200，同类版本和哈希一致 |
| 扩充美国节目数据 | 未实施 | 需另批官网解析、频道版本绑定及实际数据接入，当前研究结论不等于覆盖已增加 |
| 真实区域探针持续运行 | 不适用 | 两节点无探针配置或 probe 单元；本次保持该状态 |
| 临时产物清理 | 未完成 | 自动审批拒绝清理命令，只返回 blocked by policy；不换路径或工具绕过 |

### 清理限制

自动审批拒绝删除本次 `.task-tmp/api-probe-20261109/ssh-key.pem` 及移除 `bobtv-api-check-20261109` 验证容器的组合命令，未执行该命令。密钥副本设置为仅当前用户 FullControl、禁止权限继承，原 OneDrive 私钥未变更。任务临时目录保留在本工作树内，未纳入提交；后续只停止验证容器，保留残留供用户清理。旧国家导航任务临时目录未操作。

API 修复与验收已完成。美国 EPG 覆盖扩充仍未实施；临时产物清理受策略阻断。
