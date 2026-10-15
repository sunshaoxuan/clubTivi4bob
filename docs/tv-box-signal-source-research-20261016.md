# 电视盒子信号源公开性调查

## 主目标与用户要求

调查各家电视盒子的信号源是否已公开，并查找 GitHub 上已经提供的相关项目。调查日期为 2026-10-16，用户时区为 Asia/Tokyo。

## 范围与边界

- 以中国大陆常见零售盒子、运营商 IPTV 为主，补充国际盒子平台作为对照。
- 分开核查硬件、电视应用、直播播放列表、点播配置、节目单和受保护播放服务。
- 仅检查公开资料、官方说明及公开 GitHub 仓库；不提取凭据，不绕过登录、DRM、地域或运营商网络限制。
- 本任务为调查，不调整产品功能、配置、依赖、外部模型或运行环境。

## 方法与步骤

1. 最小化阅读 BobTV 文档和来源入口，确定与现有项目的关联。
2. 搜索官方平台资料和 GitHub 原始仓库，核对公开性、文件类型、访问条件及维护状态。
3. 将官方开放接口、社区整理地址和鉴权服务分层，避免将仓库公开等同于内容授权或实时可播。
4. 输出带证据的结论、仓库清单、适合 BobTV 的接入方向及尚未验证项。

## 可观察完成标准与必要验证

- 明确回答是否全部公开，并区分公开地址、公开接口、代码开源、内容使用授权。
- 主流平台分类有一手证据；GitHub 清单逐项确认仓库存在及实际提供内容。
- 记录调查时可见的维护状态；无法取得实时状态时明确标记。
- 明确是否实测播放、地域可用性、付费内容或鉴权可用性；本次默认不进行流播放实测。
- 文档执行准确性、引用、规则冲突和格式检查；通过后仅提交本次调查文档。

## 当前证据与进度

- 已确认项目定位为 IPTV 播放器，README.md 描述多来源、自动选流与节目单支持。
- 已发现 M3U、Xtream Codes 和 GitHub 来源发现相关入口；仅用于界定调查适用性。
- 工作区开始时干净，当前分支为 codex/bobtv-locales。
- 已完成官方资料、GitHub 仓库元数据、README 和播放列表样本的公开读取。
- 读取过程不访问列表中的媒体服务器，不使用账号，不执行外部仓库代码。

## 调查结论

已确认 GitHub 提供大量社区直播播放列表、节目单工具和播放器代码。本次没有找到覆盖所调查品牌完整内容库、允许任意第三方播放器直接调用的统一官方源清单。此项为本次公开检索的边界结论，不能扩展为所有型号、所有合作项目均无官方接口。

需要分别判断四件事：仓库和清单是否公开、媒体网络是否可达、播放是否需要授权、内容是否允许再分发或商用。仓库中的开源许可证主要描述代码或清单，不能据此确认其中全部节目的内容许可。

### 各类盒子与内容链路

| 类别 | 已找到的一手资料 | 本次能够支持的判断 |
| --- | --- | --- |
| 小米盒子 | 小米官方既有产品页描述接入银河 GITV，并引入腾讯视频、PPTV 等内容。[S1] | 属于内容平台合作与终端集成。该历史型号资料不能证明当前各型号合作方相同，也没有提供完整第三方 M3U 出口。 |
| 当贝盒子 | 当贝 DBOS 官方页列出爱奇艺、腾讯视频、优酷、芒果 TV 等聚合内容及应用商店。[S2] | 应按实际内容应用判断访问条件；未查到当贝官方公开的完整内容流清单。 |
| 天猫魔盒 | 优酷官方帮助页将天猫魔盒电视端权益纳入酷喵会员。[S3] | 可确认存在应用和会员服务，完整官方播放源的公开性未获证实。会员档位和价格不在本次调查范围。 |
| 腾讯极光系列 | 合作方公开披露中的极光 CPE 产品包含硬件、物联网流量和腾讯视频会员服务。[S4] | 该证据对应具体历史合作产品。当前全部极光型号的内容合作和接口开放情况仍需逐型号确认；未查到统一官方完整 M3U 出口。 |
| 电信 IPTV、移动魔百和、联通 IPTV | 北京电信将 IPTV 描述为专网服务；安徽移动条款说明互联网电视依附宽带产品并按订购提供内容；联通页面列出 IPTV 业务。[S5][S6][S7] | 业务与网络、账户及订购存在关联，各省实现不同。清单公开不能代替运营商网络接入和业务授权。 |
| Google TV、Apple 平台 | Google TV 官方提供免费直播入口；Android 的 Widevine 和 Apple 的 FairPlay 文档描述受保护播放与密钥流程。[S8][S9][S10] | 免费观看入口、开发文档和完整开放播放源是独立事项。受保护流仍受对应的授权流程约束。 |

小米、天猫和极光的部分证据为仍可访问的历史资料，已在表中明确限定适用范围。本次未把旧产品介绍当作 2026 年全部型号的规格说明。

### 已核实的 GitHub 项目

以下仓库在本次读取时均可访问，GitHub API 返回 archived=false、disabled=false。最近提交为默认分支的最新提交，时间统一使用 UTC；仓库提交时间不代表每条媒体地址更新时间。

| 仓库 | 实际提供内容与限制 | 最近提交 UTC |
| --- | --- | --- |
| iptv-org/iptv | 全球公开直播地址集合与 M3U 分类入口；FAQ 说明频道数据库并不等于现有可播源，也不计划提供 VOD。[G1] | 2026-10-15 09:45:58 |
| Free-TV/IPTV | 免费电视频道 M3U，README 给出 playlist.m3u8 入口，涉及多国频道和部分免费流媒体平台。[G2] | 2026-10-14 23:15:44 |
| vbskycn/iptv | M3U/TXT，IPv4/IPv6 清单；README 明确来源为第三方，并声明可用性、稳定性及合法性不获保证。[G3] | 2026-10-15 16:32:25 |
| CCSH/IPTV | 直播列表、台标、EPG、采集同步工具；含 live.m3u、live_lite.m3u 和 TXT。README 声明研究和非商业用途，MIT 代码许可证不能单独解决其用途和内容许可问题。[G4] | 2026-10-15 15:16:08 |
| YueChan/Live | 存在 IPTV.m3u 等实际文件；本次抽查的 IPTV.m3u 全部为 RTP 组播地址，需匹配网络环境。[G5] | 2026-10-13 11:53:00 |
| fanmingming/live | 当前 README 主要介绍台标、EPG 和工具，tv/m3u 目录仍有 ipv6.m3u 等列表；不能根据首页定位推断列表已全部移除，也不能照搬旧教程的可用性结论。[G6] | 2026-10-15 12:38:36 |
| iptv-org/database、iptv-org/epg | 分别提供频道元数据和节目单抓取工具；EPG 描述节目安排，不能替代直播音视频。[G7][G8] | database: 2026-10-15 03:57:04; epg: 2026-10-08 03:33:28 |
| FongMi/TV | Android 播放器、外部配置和 CatVod Spider 扩展接口；README 明确应用自身不内建内容来源。[G9] | 2026-10-11 16:05:07 |

### 播放列表实际读取结果

验证性质为真实 HTTP GET 和文本结构检查，未播放媒体，也未请求 DRM 许可证。条目数按 #EXTINF 统计，包含重复线路和潜在无效条目，不能当作唯一频道数或实际可播数。

| 项目与读取路径 | HTTP | #EXTINF 条目 | 观察到的协议或限制 |
| --- | --- | --- | --- |
| iptv-org: GitHub Pages 的 iptv/index.m3u | 200 | 11340 | HTTP、HTTPS 为主，含 MMSH、RTMP、SRT。 |
| Free-TV: master/playlist.m3u8 | 200 | 2023 | 2017 行可识别为 HTTP/HTTPS/RTSP/RTMP/UDP 地址；未将其余条目判定为可播。 |
| vbskycn: master/tv/iptv4.m3u | 200 | 537 | 537 行可识别 HTTP/HTTPS 等地址，未验证媒体服务器。 |
| CCSH: main/live_lite.m3u | 200 | 1644 | 1541 HTTP、87 HTTPS、1 RTMP，另有 15 个非注释值没有识别出 URI scheme。 |
| YueChan: main/IPTV.m3u | 200 | 96 | 96 条均为 RTP，主机均属于 239.0.0.0/8 组播范围。 |
| fanmingming: main/tv/m3u/ipv6.m3u | 200 | 82 | 55 条使用 IPv6 字面量地址；部分 URL 带鉴权查询参数，未保存和复用这些参数。 |

另外确认 BobTV 已引用的 CCSH main/live_lite.txt 返回 HTTP 200。它采用 TXT 结构，不能用 #EXTINF 数量衡量其内容。

IPv6 访问依赖用户网络和远端路由。YueChan 样本中的 239/8 属于组织范围组播，IANA 对此有明确登记；TP-Link 的 IPTV 文档说明运营商可能使用 IGMP、桥接或专用端口。[S11][S12] 因此该样本适合在相应 IPTV 网络中核验，不能当成任意公网可用地址。

初次读取 iptv-org 列表时，PowerShell 因 audio/x-mpegurl 将响应体返回为 byte[]，直接转字符串产生了错误的零条目结果。重新按 UTF-8 解码后确认 11340 条。最终表采用修正结果，初次零条目结论作废。

### 对 BobTV 的适用性

- README.md 已描述 M3U 多来源与自动线路选择；lib/data/datasources/parsers/m3u_parser.dart 提供 M3U 解析入口。
- lib/data/services/github_source_monitor.dart 已有 vbskycn/iptv 和 iptv-org/iptv 来源映射；lib/data/services/github_cctv5plus_recovery.dart 已引用 CCSH/IPTV。
- 调查建议：后续若要接入，优先在现有来源机制中按频道和真实网络核验 HTTP/HTTPS 清单，记录上游出处、授权条件、地址更新时间和实际播放结果。
- 将运营商组播、IPv6 网络条件、官方付费内容分开评估，避免用一个导入成功状态代表全部可播放。
- 外部 TVBox JSON、JAR、Python 或 JavaScript 扩展需要专门兼容性与安全评估。本次没有下载、安装或运行任何此类扩展，也没有承诺 BobTV 可直接兼容这些配置。
- 本次不修改产品或新增来源，不进行重新架构、爬虫扩展或生产发布。

## 证据入口

所有引用均为产品或服务官方资料、网络技术原始文档、GitHub 原始仓库或发行人披露，未采用政治评论或立场性媒体作为结论依据。

[S1]: https://www.mi.com/mibox3s
[S2]: https://www.dangbei.com/dbos/
[S3]: https://csc.youku.com/feedback-web/help/index.html?loreid=5111&style=1
[S4]: https://reportdocs.static.szse.cn/UpFiles/rasinfodisc1/202201/RAS_202201_00017C78FA211B3FA7D5C37944C3203F.pdf
[S5]: https://bj.189.cn/iframe/business/IPTVinit.action
[S6]: https://ah.10086.cn/m/pages/pad/shopbroadband/pub-page/xyOrder.html
[S7]: https://m.10010.com/subjectpage/61300000349973.html
[S8]: https://support.google.com/googletv/answer/11167990?hl=en-GB
[S9]: https://developer.android.com/media/platform/mediaplayer/drm
[S10]: https://developer.apple.com/streaming/fps/
[S11]: https://www.iana.org/assignments/multicast-addresses
[S12]: https://www.tp-link.com/us/configuration-guides/configuring_network/
[G1]: https://github.com/iptv-org/iptv
[G2]: https://github.com/Free-TV/IPTV
[G3]: https://github.com/vbskycn/iptv
[G4]: https://github.com/CCSH/IPTV
[G5]: https://github.com/YueChan/Live/blob/main/IPTV.m3u
[G6]: https://github.com/fanmingming/live
[G7]: https://github.com/iptv-org/database
[G8]: https://github.com/iptv-org/epg
[G9]: https://github.com/FongMi/TV

GitHub 状态及提交日期通过公开 api.github.com/repos/{owner}/{repo} 与对应 commits?per_page=1 接口核对。清单从项目 README 指向的 GitHub Raw 或 GitHub Pages 入口读取，响应内容仅在内存检查。

## 最终验收

- 主目标：PASS，已区分盒子内容平台和社区公开清单，给出有边界的公开性结论。
- 官方及 GitHub 原始证据：PASS，核对官方资料、9 个仓库状态、6 份 M3U 样本和 1 份既有 TXT 路径。
- 样本结构检查：PASS，文件均真实返回 HTTP 200；已单列组播、IPv6、非 URI 值等限制。此项不代表媒体有效。
- 播放、稳定性、地域、用户实际运营商网络及内容授权：未验证，不在本次默认范围，未宣称可播或授权齐全。
- 逐型号穷尽核对：未执行；小米、天猫和极光部分证据有历史适用范围，已明确标注。
- 代码、配置和 UI：未修改，无对应运行或浏览器验收要求。
- 临时产物：未落盘保存清单、鉴权参数、外部仓库或测试缓存。
- 文档静态检查：PASS，严格 UTF-8 解码、21 个引用定义及链接语法、3 张表格列数、必要章节、敏感信息模式和 Git 空白检查均通过。
- 准确性与规则复核：PASS，按原始来源限定历史型号证据，区分清单结构和实际播放，未采用立场性媒体，未扩展产品修改范围。
- 版本管理：本次变更仅包含调查文档，提交到当前分支，不推送远端。
