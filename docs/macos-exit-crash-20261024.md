# Mac 退出崩溃调查，2026-10-24

## 目标与输入

用户提供 BobTV 1.1.10（103）的 macOS 崩溃报告，要求判断错误。报告时间为 2026-10-24 01:17:59 +0900，平台为 Intel MacBookPro16,2，macOS 26.7.2。原始附件保留在用户附件目录，正式记录只摘录必要技术证据。

## 方法与边界

1. 提取触发线程、退出主线程及相关原生库栈，区分崩溃位置和触发原因。
2. 核对实际发布版本、当前分支的退出及资源生命周期代码，查询对应官方上游实现和问题记录。
3. 主 Agent 决定根因和修复范围；并行 Agent 只读核对具体分支。保留已有分类任务、工作区改动和发布状态。
4. 修复方向须对应已证实的问题。首次退出来源未知时先取得退出审计与启动日志，不用依赖升级代替根因核验；复杂生命周期实现先取得规则要求的外部建议。诊断结果与未经 Mac 实机验证的推断分别记录。
5. 不修改生产目录、远端网络、全局依赖或模型配置。没有 Mac 运行环境时明确实机复现、构建及回归边界。

## 完成标准

说明直接崩溃点、触发路径、已排除和仍待确认的原因；代码引用与用户版本对应。修复如发生则记录验证和提交；不能以其他平台测试证明 Mac 崩溃已修复。

## 当前证据

用户明确补充：刚打开应用，尚未操作。报告启动时间 01:17:37.2822，异常时间 01:17:59.7946，间隔约 22.5 秒。

报告主线程处于 NSApplication terminate、FlutterEngine shutDownEngine、Dart::Cleanup 和 WaitForIsolateShutdown。触发线程 12 为 DartWorker，调用链为 NativeDelegate.close → DatabaseImplementation.dispose → FinalizableDatabase.dispose → sqlite3_close_v2 → functionDestroy → DLRT_GetFfiCallbackMetadata → dart::Assert::Fail → abort，异常 SIGABRT。

该栈确认 SQLite 关闭时的原生回调触发 Dart 运行时中止；报告缺少完整断言文本，无法只用行号确定对应的每一项检查。栈中相邻的 MPV 符号不足以证明播放器初始化是直接原因。

## 发布版本与代码核验

GitHub 实时发布条目和取回的 `v1.1.10` 标签对应 `0258730a7a7f1f9cc643dbe4b961fe2b28af0b5c`，pubspec 为 `1.1.10+103`。当前工作区 `d446557` 与这个发布标签差异较大，诊断已切换为标签源码，禁止沿用旧工作区中缺少退出协调器的结论。

标签中确认的缺口：

- `lib/app/desktop_app_lifecycle.dart:67` 的 `_prepare` 等待播放器、投屏、录制、Web Remote 和播放器资源释放，未关闭或等待 `databaseProvider`。
- `lib/features/providers/provider_manager.dart:367` 仅通过 Riverpod 的同步 `onDispose` 回调调用异步 `database.close()`，没有把完成时机纳入平台退出许可。
- `lib/data/datasources/local/database.dart:2183` 使用 `NativeDatabase.createInBackground`。因此平台得到退出许可时，后台数据库仍可能存活；该缺口与本次引擎关闭期间 SQLite 析构回调堆栈一致。

首次退出来源仍未知。完整标签搜索确认，Mac 更新安装退出入口位于 `DesktopUpdateService.installReady()`，由 UI 按钮调用；启动更新检查及独立 worker 等待播放器退出，没有找到到时主动终止播放器的分支。更新进度窗口的 20 秒倒计时仅关闭其独立进程；退出资源清理的 20 秒超时会取消退出，时间接近不能作为本次触发证据。

## 官方上游交叉验证

- [Dart 官方 SQLite 析构回调问题](https://github.com/dart-lang/sdk/issues/61887)说明 isolate shutdown 与 SQLite xDestroy 重新进入 Dart 的同类风险。该 issue 的 NativeFinalizer 场景与本报告的显式 NativeDelegate.close 有区别，不能直接认定是同一个触发条件。
- [Dart GetFfiCallbackMetadata 实现](https://github.com/dart-lang/sdk/blob/04bcd1036cdc799ac6564988f159ee454d42c822/runtime/vm/runtime_entry.cc#L5009)包含 shutdown 状态、回调有效性和 isolate 上下文检查。[VM Cleanup](https://github.com/dart-lang/sdk/blob/04bcd1036cdc799ac6564988f159ee454d42c822/runtime/vm/dart.cc#L481)会在等待 isolate 退出之前进入关闭状态。与本报告两个线程的状态一致，但该源码版本尚未绑定到事故包的具体 Flutter 引擎。
- 发布标签锁定 drift 2.28.2、sqlite3 2.9.4；对应本机包源码中 `_xDestroy` 使用 `NativeCallable.isolateLocal` 并在 SQLite 关闭时被调用。未修改依赖。

## 复核与下一项证据

两个只读 Agent 分别核对发布标签退出调用链及官方上游实现。主 Agent 独立确认标签身份、数据库关闭缺口、用户动作纠正及报告线程栈。未改产品代码，未重建或发布 Mac 安装包，未在 Mac 实机复现，不能宣称修复完成。

需要用户 Mac 上 `~/Library/Application Support/com.briconbric.bobtv/logs/native-window-events.jsonl` 的本次事件，先确认 native close / application termination 的来源。随后必要时再核对同目录 `clubtivi-20261024*.log` 中 `desktop_exit_requested` 及清理阶段事件。按一次一步取得证据。

| 验收项 | 结果 |
| --- | --- |
| 用户版本、异常线程、SQLite 关闭调用链 | PASS |
| 发布源码退出清理缺口及官方上游交叉核对 | PASS |
| 首次退出请求来源 | 未完成，缺 Mac 本次退出审计日志 |
| 修复、Mac 重现及安装包回归 | 未执行 |
| 文档链接、阶段边界与范围检查 | PASS，引用固定发布标签或具体上游版本 |
