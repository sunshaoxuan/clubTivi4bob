# EPG 自然轮次观测回执

本次以远程 main `a530fdf` 为基线。1.4.10 的正式源码 `97beb3b` 和已发布的应用均不在本次改动范围内。

## 历史账目的边界

PM 提供的历史样本冻结 9,090 个 ID，旧版 `uniqueAttempted` 为 2,466，有 9,049 个延期，最后记录的共享原因是 `identity_search_proxy_protocol_unverified`，状态为 `accounted`。旧版 observer 按 `processedChannels` 项累计 attempts，全局暂停还会把未访问成员标成延期。所有成员具有结账结果且有可验证快照时，observer 写入 `finished`。这证明的是统计结账。生产当时的 HTTP 响应、有效查询数和有效全轮耗时均未核实。源码中的通用 HTTP 错误分支会产生该原因标签，离线 502 夹具可复现该分支。

## 新的读取语义

兼容保留旧 `state`、`uniqueAttempted` 和已结账的 `elapsedSeconds`。`elapsedSecondsScope=accounting` 明确其口径。新增 `searchCompletion`，按冻结 ID 区分认领、已收到 HTTP 响应的查询、有效响应、失败、未知、明确未发送、延期和已验证跳过。记录 HTTP 发送入口与响应返回的时间，仅当收到 HTTP 响应才承认该次发送入口有证据。连接失败或旧记录信息不足时为未知。查询证据只含固定状态、时间和冻结身份摘要。公开覆盖及净新增仍由独立的快照校验决定。

有效身份查询和已知失败都不会单独宣称完成来源查询。只有收到可接受的来源查询结果或在同一冻结身份上验证基线及当前均已公开，才算该成员已覆盖。全局暂停单独记录，保留成员已存在的延期原因及重试时刻。同一批重放去重，跨批可累计实际响应次数而唯一成员只计一次。

## 后续正规计时

PM 后续在授权条件下固定同一目录版本、冻结 ID/身份摘要及起点。保留逐次已证实查询的请求入口、响应和有效完成时刻，按同一轮次和批次去重。每个成员都有可核实的有效来源结果或有效跳过时，`coverageComplete` 为真。还须至少有一次有效来源查询且无未知尝试，`timingComplete` 才为真，并输出 `wallClockStartedAtUtc`、`wallClockFinishedAtUtc`、`wallClockElapsedSeconds` 及对应的 `querySpan` 字段。两段都止于最后必要的有效完成时刻。墙钟从冻结起点计时，查询跨度从首个有证据的 HTTP 发送起点计时。离线夹具中两段分别为 100 至 164（64 秒）和 122 至 164（42 秒）。仍有延期且未覆盖的成员时省略两段计时。保留独立的公开快照覆盖和新增数。本次未在生产执行这些步骤。

## 离线验证

基线运行 `test_global_admission_deferral_is_explicit_and_does_not_count_as_attempt` 通过，证明旧行为在零尝试下仍返回 `accounted`。候选使用合成 HTTP、临时 SQLite、假时钟和合成快照。定向命令退出码 0，12 项通过，136 项未选择。

```sh
PYTHONDONTWRITEBYTECODE=1 python -m pytest -q -p no:cacheprovider \
  website/tests/test_epg_rotation_observation.py website/tests/test_epg_auto_search.py \
  -k 'observation or observer or records_claim'
```

## 离线候选归档

从仓库根目录使用 Python 3.12 和网站测试依赖运行以下命令，输出目录须为新目录。

```sh
python tools/epg/package_observation_candidate.py "$(git rev-parse HEAD)" /workspace/epg-observation-candidate
(cd /workspace/epg-observation-candidate && sha256sum -c SHA256SUMS)
```

归档采用现有后端的 Git tar.gz 格式。打包工具校验 worker、identity search 和 rotation observer 三个文件均来自同一提交，解包后实际导入三个模块。仓库内的其他依赖来自同一提交的独立 Git 检出。归档、来源提交和逐文件 SHA-256 清单保留在输出目录中。

这条离线路径只核验候选。正式归档使用下方描述的工作流及主机审批。

## 正式候选与主机准备

PM 于 2026-12-03 22:41:06 UTC 只读核对三份生产源码，三份均逐字匹配 `a530fdf215a7944c1d77e7afb764593fa8f9f565`。前态摘要采用这次核验的 SHA-256。正式打包在任一组内文件入选时，从同一 Git 提交归档三份，并省去与记录前态一致的历史文件。主机仍按即将激活的提交和逐文件 before/after SHA-256 审批。

生产发布由 PM 操作。先核验主机 receiver 和 activator 已同步本 PR 的代码，保持现有 root 所有权与入口限制。审批配置须以正式 stage 的 `source-commit` 为键，允许且仅允许归档清单中的文件。使用每个文件的已核 before 与该提交的 after；若合并产生新 SHA，以正式 stage 的提交及其测试结果为准。

激活会暂停配置中的计时器和 worker，验收消费者后恢复原先运行的计时器。保留现有观测库、source research 库和 checkpoint；不重置轮次、不手动启动全库。PM 在自然批次边界核对轮次 ID、checkpoint 和新增覆盖。激活失败时使用现有内存恢复；独立回退须用批准的 GitHub 源码和精确哈希。

目录版本变更时继续使用原冻结轮次和身份摘要。跨版本批次只有在当前研究 job 与本批 claim 的身份摘要都匹配冻结成员时才记入查询证据。批次 receipt 保留实际目录版本。缺少证据的历史尝试仍为未知，并阻止输出有效全轮时长。
