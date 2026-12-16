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
