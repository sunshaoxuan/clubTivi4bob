# EPG 三模块正式部署回执，2026-12-04

## 版本与打包

PR #26 已合并，正式运行源码提交为 `3453bb81332c5638f93cc7b964ebd8b945381d66`。
正式 Actions：https://github.com/sunshaoxuan/clubTivi4bob/actions/runs/47221631642 。test、stage、activate 均成功。

2026-12-04 07:41:06 JST 读取的生产三模块逐字匹配 `a530fdf215a7944c1d77e7afb764593fa8f9f565`，已将这个 GitHub 提交作为精确代码回退点。
正式归档仅包含 `epg_auto_search_worker.py`、`epg_identity_search.py`、`epg_rotation_observation.py`，均来自同一合并提交。
归档 SHA-256：`a9b3cb00c9f4af0cb01fb5bb1cdaddda6bf11784ef1557b0523716c05ef4b4ec`。
正式归档的文件集合、前态和后态摘要全部验证通过，解包导入及相关兼容性 CI 已通过。

主机 receiver/activator 两个 Python 入口已更新，保留原 shell 入口、所有权及凭据边界。
审批白名单仅增加这三文件的精确前后摘要，以及针对已验证旧提交的反向摘要。
未创建生产备份或历史副本。独立回退使用已批准的 GitHub 旧源码，不恢复或删除研究库、观测库和 checkpoint。
部署后的三份实际文件摘要再次匹配合并提交；仓库生产摘要清单已同步。

## 生产续记

部署沿现有正式激活流程暂停并恢复原先活跃的服务及计时器，未人工启动全库扫描，未修改周期、准入、退避或配额。
07:53:37 JST 验证应用及字幕服务 active，source discovery timer active。
原轮次 `477f17539f784b6486cf3dacf023e0d0` 及冻结集合摘要
`929366f181b49edec3c00707ede4821aaf9be955b398616eab9fb4a024df388e` 保留，冻结成员 9,090。
部署时累计 1,071 批，后续自然批次续记至 1,073 批。
跨目录版本的证据只在 job 与 claim 的身份摘要都匹配冻结成员时接受，未重置轮次。

| 自然批次起点 JST | 观测完成 JST | 批次观测跨度 | 实际状态 |
| --- | --- | --- | --- |
| 2026-12-04T07:54:19+09:00 | 2026-12-04T07:54:45+09:00 | 26 秒 | waiting_shared_admission |
| 2026-12-04T07:55:37+09:00 | 2026-12-04T07:56:01+09:00 | 24 秒 | waiting_shared_admission |

以上为真实批次观测跨度，workerFinishedAtUtc 均无值，不能充作查询耗时或全库耗时。
最后取样 UTC：`2026-12-03T22:58:19.074305+00:00`。
两批均处于共享准入等待，新认领及已证实查询均为 0。
安全错误分类为 `identity_search_proxy_protocol_unverified`，已有退避到 2026-12-04 13:09:27 JST。
该分类本身不能证明具体上游 HTTP 状态或协议根因；本次不绕过准入及退避。

## 实际覆盖与计时边界

部署前和最后样本均由现有快照校验入口实际验证：公开覆盖 41 台，按稳定 ID 比较新增 0、移除 0。
最后快照摘要 `0e2240b4ac0343f6785fa65d6549d06b8aee51731bd58dc6a80d0c53ffb5f004`。
当前 searchCompletion 为 incomplete：历史未知尝试 2,466、已验证跳过 36、延期 9,047、未覆盖 9,054。
这些字段有不同语义，不作为互斥分区相加。旧 state=accounted 与旧结束时间仅表示历史结账。
coverageComplete=false，timingComplete=false，尚无可报告的有效全库搜索耗时。
已证实的新查询、有效响应均为 0，未把历史 processed 数补成 HTTP 证据。

下一验收窗口为现有退避到期之后的自然批次，继续用同一冻结轮次核实际发送、响应、来源完成及公开 ID 差异。
到期资格不保证立即入选或上游恢复。只有全部成员有可核有效去向并满足计时条件，才报告全轮耗时；本次不调整调度。
