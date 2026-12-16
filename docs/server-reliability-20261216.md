# 服务器可靠性修复记录（2026-12-16）

## 定时器停摆

2026-10-27 重启后，7 个只写了 `OnBootSec` 的定时器在开机时刻之后才启动，首次触发时间已过，因此再未运行：`bobtv-catalog`、`bobtv-catalog-taxonomy`、`bobtv-diagnostic-maintenance`、`bobtv-pending-channel-ai`、`bobtv-public-sources`、`bobtv-task@classification`、`bobtv-task@discovery`。现场通过各自的 `10-restart-safe.conf` 改用 `OnActiveSec`。仓库内有对应文件的定时器已同步。`bobtv-pending-channel-ai` 和 `bobtv-public-sources` 的单元文件只存在于生产机。

每次目录发布会生成约 1 MB 的快照并保留至少 7 天，因此目录类任务的间隔为 10 至 30 分钟。`bobtv-pending-channel-ai` 每批约 200 秒，原来的 4 批会超过 600 秒上限，现场改为 2 批、上限 900 秒。

## EPG 数据库间歇性无法打开

EPG 库使用 WAL。最后一个连接关闭时 SQLite 会删除 `-wal` 和 `-shm`。EPG API 和字幕服务的沙箱对该目录只读，无法重建 `-shm`，于是报 `unable to open database file`，API 返回 503。`bobtv-epg-wal-keeper` 保持一个空闲连接，让这两个文件一直存在，两个服务的只读沙箱不变。安装位置为 `/usr/local/libexec/bobtv/epg_wal_keeper.py`。

## 字幕搜索内存上限

发现子进程的地址空间上限由 96 MiB 改为 160 MiB。实测 Scrooged（14 个版本）在 96 MiB 失败，在 128 MiB 成功，地址空间峰值 101 MiB，常驻内存约 75 MiB。单个服务同时只运行一个子进程，512 MiB 的服务上限不变，启动前的用量门槛相应由 352 MiB 变为 288 MiB。

## EPG 健康检查

覆盖查询需要约 5 秒 CPU，但单元限制为 10% CPU，并在 8 秒后自行中断，因此一直误报 `database_or_coverage_inspection_failed`。`CPUQuota` 改为 100%。

## 同名频道拆分

同名频道出现两张卡片后，新线路因“有歧义”得到单独的卡片，歧义随之扩大。`channel_coalesce.py` 在发布时合并卡片，不改写数据库中的归属，因此删除这一步即可回到原状。名称、国家、地区、内容类型和画质版本必须全部一致，且节目单标识不冲突。已有 EPG 映射、待审核锁定和人工分类的卡片会保留。地址明确写着另一个央视或教育台编号的线路不会并入，例如标为 CETV1 的 `cetv4.m3u8`。

服务器和客户端都只接受 10,000 个频道。超出时先推迟从未发布过的卡片，已发布的目录继续更新。

## 失效线路

`route_liveness.py` 每 30 分钟检查一批线路，记录在 `route_liveness` 表。只有 404、410 或域名不存在才算失效，超时、拒绝连接和 403 可能与地区有关，不计入。同一线路至少失败 3 次且持续 1 小时才停止发布；如果它是频道的最后一条线路，则需持续 24 小时。检查再次成功，或近 3 天有用户播放成功，线路会自动恢复。数据库记录不删除。

## 台北电台

官方 2026 年 12 月的文件名为“115年12月份臺北廣播電臺中文節目表”，比页面标题多一个“份”。校验改为比较年份和月份，仍拒绝其它月份的文件。

## 快照清理

`bobtv-prune` 每次最多删除 64 个过期快照，改为每 3 小时运行一次。保留期仍为 7 天。

## 安装包镜像

`releases/` 和 `updates/files/` 原来各存一份相同的安装包，约多占 30 GB。现在校验 SHA-256 后用硬链接共用一份，文件名和下载地址不变。两个目录都只整体替换文件，不会原地改写。
