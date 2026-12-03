# NOST 倒计时误删回执

2026 年 12 月 4 日 00:39:48 JST，Mac 1.4.9+13 将 NOST 倒计时误判为静止流。日志记录 `static_stream_detected`（`sampleSeconds=60`）、删除一条路线及 `retired_active_route_stopped`。旧路径由画面相似触发四次人工 stall 计分和永久屏蔽。候选修复将画面近似降为有限诊断，真实进度停滞仍走原恢复路径。

PM 只读核对公共目录，NOST 为 `blocked=0`、`deleted=0`、`revision=1`。PM 按精确 URL、原时间戳和两个待同步事件 ID 撤销了本机误屏蔽与待发送的 retire/delete，并用保留的 `catalog_epg_routes` 元数据恢复同 ID 频道。此次处理未改动其他路线或服务器。

PM 在隔离工作树运行 `flutter pub get --offline`，退出码 0。随后运行 `flutter test test/static_frame_detector_test.dart test/playback_stall_detector_test.dart test/retired_route_guard_test.dart`，20 项通过，退出码 0。原始 Mac 倒计时画面尚未用修复版本验收。独立 Actions 工作流另纳入 `test/channel_inventory_sync_service_test.dart`，并在该测试命令中显式设置 `BOBTV_USER_SOURCES_ONLY=false`，以运行公共目录同步路径。

升级服务端后，旧客户端无原因的 retire/delete 和库存屏蔽上报将被拦截，旧版手工屏蔽仍在本地生效。新版明确手工屏蔽可同步到公共目录。旧客户端在升级前仍可能因低运动画面误屏蔽本机路线。候选修复未批量撤销既有屏蔽记录。
