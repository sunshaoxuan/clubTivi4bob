# 线路、频道和节目单的定期维护

ccnode 上由 systemd 定时器运行，结果显示在 `/admin` 概览的「定时维护」。

## 任务

| 任务 | 周期 | 作用 |
|---|---|---|
| `bobtv-public-sources` | 每小时（每个来源 6 小时更新一次） | 读取已登记的公开播放列表 |
| `bobtv-route-supply` | 2 小时 | 搜索 GitHub 公开播放列表，给线路不足 3 条的频道补线路，并提出新频道 |
| `bobtv-route-leads` | 2 分钟 | 把管理员批准的线路入库，撤回的停用 |
| `bobtv-route-liveness` | 30 分钟一批，每批 1200 条 | 检测线路有没有信号 |
| `bobtv-catalog` | 30 分钟 | 复核 240 条，从未验证过的优先，然后发布目录 |
| `bobtv-epg-schedules` | 约 1 分钟 | 更新官方来源的节目单 |
| `bobtv-epg-guide-index` | 每天 | 找新的公开节目单来源，更新台名对照 |
| `bobtv-epg-public-guides` | 5 分钟读到期的来源，每个来源 3 至 24 小时更新一次 | 用公开节目单覆盖没有官方来源的频道 |
| `bobtv-epg-publisher` | 约 1 分钟检查，最多 30 分钟发布一次 | 发布客户端下载的节目单 |
| `bobtv-epg-provider-discovery` / `-source-discovery` | 1 至 2 分钟 | 给更多频道匹配节目单 |
| `bobtv-epg-runtime-health` | 10 分钟 | 节目单健康检查 |

`bobtv-route-supply` 和 `bobtv-epg-public-guides` 是新增的定时器，其余原来就有。原有的服务通过 `60-maintenance-log.conf` 改由 `maintenance_log.py run 任务 -- 原命令` 启动；命令、输出和退出码不变，记录失败也不影响任务本身。记录在 `/var/lib/bobtv/maintenance/runs.sqlite3`，保留 30 天。「最近的目录变化」和 24 小时增减由发布动作本身记录，不论哪个任务或页面触发；`bobtv-route-recovery` 自行补回的个别线路不计入。「失败」包含对已停用线路的复测。

## 上线还是审核

每次测试 160 个地址，其中 40 个名额留给新频道。候选地址必须先测到画面数据。能播放后：

- 地址属于电视台或公开分发平台（`add_route_leads.origin_allowed`），且频道和国家对得上：直接入库，下一次发布上线。
- 裸 IP、带令牌、来源不在名单内，或只有名字对得上（国家不确定）：进入 `/admin#route-leads` 等管理员批准。新频道带「新频道」标记。
- 地址里带账号密码：丢弃。

已登记播放列表里**新出现**的裸 IP 或带令牌地址也走审核；此前已入库的不受影响。每次最多送审 40 条，待核准且能播放的达到 200 条时暂停送审。

## 重新采样

审核页每张卡片显示采样时间。点「重新采样」后，`bobtv-route-sample.path` 立即启动 `bobtv-route-sample.service`，抓约 15 秒带声音的预览和最多 6 张图（最宽 1280），点截图放大查看。同时处理 2 条，其余排队。没抓到画面时保留原图并注明，同时复测能否播放。采样不改变审核状态。网站进程只登记请求；抓流的服务不能访问服务器本机和内网地址。

## 淘汰

线路按连续失败淘汰，记录保留，一次检测成功即恢复：

| 结果 | 条件 |
|---|---|
| 404/410、域名不存在 | 连续 3 次，跨 1 小时 |
| 能连接但没有画面数据 | 连续 4 次，跨 24 小时 |
| 连不上、超时、5xx | 连续 6 次，跨 3 天 |

频道的最后一条线路至少等 24 小时；若原因是连不上，等 7 天。401/403/451 多为地区限制，从不计入。近期有用户播放成功的线路不淘汰。后两类同时超过 20% 时视为服务器自身网络故障，当次不淘汰这两类。检测只从美国一处发出。

## 节目单

**来源**：`epg_public_guides.py` 里固定列出十几份，其余由 `epg_guide_index.py` 每天从 open-epg 和 epgshare 的列表页、iptv-org 的频道与节目单对照表里找，新出现的国家文件自动启用，结果存在 `epg/guide-index.json`。某个列表读不到时沿用前一天的。新的国家文件名要先在 `COUNTRIES` 里有对应国家才会用。open-epg 要求每天最多取一次，不要缩短。

**匹配**：依次看线路里的平台频道号、目录 `epgId` 在 iptv-org 对照表里的节目单编号、完整台名、别名。比较台名时忽略 HD/FHD、括号里的地区和分辨率、重音、标点和繁简体；不做模糊匹配。两个电台同名、目录的 `epgId` 指向别的台、或属于另一个时差版时不对应。只在别的流媒体平台上有同名频道时也不用，除非两个平台的节目单一致。美国地方台和澳大利亚的合并文件不用：同名频道在各地节目不同。官方来源和人工核准的对应始终优先，此任务不改动它们。要停用某个来源，把 `epg_data_grants` 里对应行的 `revoked` 设为 1。

**比对**：每个来源说的内容都存在 `epg_guide_candidates`，逐台比较后选多数来源一致的一份。势均力敌又差得太远的不显示（`disputed`），正在用的那份除外。

**时间核对**：某来源与其他来源节目相同而整体错开整点或半点、且错的台比对的多，就整份不用（`wrongHours`）。已知会标错时区的来源（epg.pw、open-epg）单独出现时不用（`unconfirmed`），除非它至少三台与别家一致，或 `ANCHORS` 里该国固定时间的新闻节目对得上。epg.pw 的所有国家文件都把北京时间标成 UTC，程序按 +0800 读取。

**客户端会整份拒收**：只要有一个频道没有未来的节目，客户端就不用整份节目单。所以发布时只收至少还有 4 小时余量的频道；健康检查在已发布的节目单一小时内会失效时报 `published_guide_about_to_be_refused`。

**覆盖不会被冲掉**：

- 来源下载失败、漏掉某台或快到期时，保留最后一份有效节目单，剩余不足 5 小时才换用另一来源。
- 频道后来加入别家线路时，官方节目单只绑定官方线路，不再整台失效；官方线路地址变化时优先重新绑定。
- 发布期间暂停其他节目单写入。被其他任务占用时 1 分钟后重试，不再逐次加倍等待。
- 新节目单的频道数比现行的少两成以上时暂不发布（`coverage_drop_held`），最多 3 小时，期间继续提供现行版本。

`/admin` 概览的「节目单覆盖」按天和国家列出有节目单的频道数、占目录的比例和比一周前的变化，由每次发布时记录。「有节目单的频道」是客户端下载到的数量，附 24 小时最低和最高值；比最高值少一成以上时标红。健康检查在覆盖低于两周内最高值一成、持续一天时报 `public_coverage_below_peak`。

## 部署与回滚

```
python tools/deploy_route_maintenance.py --key KEY --commit COMMIT --dry-run
python tools/deploy_route_maintenance.py --key KEY --commit COMMIT
python tools/deploy_route_maintenance.py --key KEY --rollback BACKUP_DIR
```

`--previous` 是服务器当前的提交，每次部署后更新工具里的 `PREVIOUS`。只部署已合并到 main 的提交，先核对服务器旧文件哈希，再备份旧文件、`channel_inventory.sqlite3`、`route_lead_review.sqlite3` 和 `epg.sqlite3` 到 `/var/lib/bobtv/deployment-backups/route-maintenance-<UTC>/`。安装中途失败会自动恢复。回滚恢复程序和定时器，不恢复数据库；数据库备份供手工使用。
