# 找线路、EPG、字幕循环作业无产出的诊断（2026-12-15）

本次只读代码、仓库内的生产回执和配置，没有登录生产服务器。生产主机从开发环境不可达，线上的实际数字需要用下文的诊断脚本在服务器上确认。

## 结论

三块作业都在按时运行，但没有新的产出。原因不在定时器本身，而在每个作业的准入门槛：

| 作业 | 卡在哪里 | 依据 |
|---|---|---|
| EPG 自动搜索（`bobtv-epg-source-discovery`、`identity-search`） | 所有 AI 请求都发往固定的代理 `ccnode.briconbric.com:49531/v1/responses`。代理返回非鉴权类的 4xx，代码记为 `identity_search_proxy_protocol_unverified`，整个搜索暂停 6 小时；到期后重试同样失败，于是一直循环暂停。暂停期间直接提前返回，连不需要 AI 的官方目录路径也一起跳过。 | `website/epg_identity_search.py` 的 `transport()`；`website/epg_auto_search_worker.py` 的 `global_wait` 和 `run()` 的提前返回；`docs/epg-rotation-deployment-20261204.md` 记录 9,047 个频道延期、新的已证实查询 0 次、公开覆盖 41 台、新增 0 |
| EPG 自动准入 | 身份搜索 → 证据审核 → `epg_publisher_admit` 的每一步都要调用同一个 AI 代理，代理不通，整条自动准入链就停了。另一条路径 `epg_auto_admit` 要求来源有 CC0 许可且与播放流同源，实际上几乎没有来源满足。唯一不依赖 AI 的是 `epg_provider_auto`（按 Pluto/Rakuten 播放地址里的服务 ID 自动映射），但它只覆盖全部线路都来自 Pluto 或 Rakuten 的频道。其余新增全靠人工运行 `tools/epg/activate_*.py`。 | `epg_auto_admit.py`、`epg_publisher_admit.py`、`epg_provider_auto.py` 的 `selection()` |
| 找线路（`bobtv-route-recovery`） | `can_publish()` 要求频道有一份身份已核实、`publicationAllowed=true`，并且带授权文档和媒体主机白名单的档案。`channel_route_recovery_profiles.json` 全库只有 1 份档案（Astro AEC），而且 `publicationAllowed=false`，所以每个候选都被拒绝，任务结果只能是 `needs_review` 或 `no_candidates`。 | `website/channel_route_recovery.py` 的 `can_publish()` |
| 字幕 | `bobtv-live-subtitles`（端口 8922）写死只服务 Action Movies UK（Rakuten service 6065）。`bobtv-client-subtitles`（端口 8923）按 EPG 绑定的频道工作，但只有当前节目能解析出影片身份时才会去找字幕：Rakuten 有官方影片记录，其他来源只能靠 IMDb 唯一片名匹配。所以字幕产出上限就是 EPG 覆盖（约 41 台）。 | `tools/live_subtitles/service.py` 的 `pilot_channel()`；`programme_guide.py` 的 `current()` |
| 监控 | `bobtv-epg-runtime-health` 只检查定时器是否在跑、进程是否成功退出，不检查有没有产出，因此空转一直显示为健康。 | `website/epg_runtime_health.py` |

## 本次改动

1. `website/epg_identity_search.py`：AI 代理返回 HTTP 错误时，把纯状态码（不含响应正文）附在延期异常上。
2. `website/epg_auto_search_worker.py`：暂停检查点里记录 `upstreamHttpStatus`，并保留同一原因首次出现的时间 `pausedSinceUtc`，暂停回执里也带上这两项。这样能看出代理到底返回 400、404 还是 422，以及已经卡了多久。
3. `website/epg_runtime_health.py`：新增两项产出告警。
   - `auto_search_paused`：同一原因暂停超过 24 小时，或者需要人工处理。
   - `public_coverage_not_growing`：公开覆盖 7 天没有增长。

   同时在回执里输出各准入策略的映射数量和 provider-auto 任务状态。所有新增内容只读，不写数据库。
4. `tools/diagnose_background_loops.py`：只读诊断脚本，对 EPG、找线路、字幕三块各给出一句判断和支撑数据。

这些改动不会自己增加 EPG 覆盖。它们的作用是让卡点可见、可定位。真正恢复产出还需要下面两类操作。

## 需要运维或决策才能恢复产出的事项

1. **修复 AI 搜索代理（运维）**：先用诊断脚本拿到 `upstreamHttpStatus`，再核对 `/etc/bobtv/ai.json` 里的 `baseUrl` 和 `model`（代码要求是 `gpt-6-sol`），以及代理是否支持 Responses API 的 `web_search` 工具，包括 `filters.allowed_domains` 和 `include` 参数。代理恢复后，搜索会在下一个 6 小时窗口自动继续，不需要改代码。
2. **找线路的发布授权（决策）**：要让找线路产出，必须为具体频道填写带授权依据的档案。这是权利判断，代码不能替你决定。
3. **EPG 自动准入范围（决策）**：是否把 `epg_provider_auto` 放宽到“部分线路是 Pluto/Rakuten”的频道，以及是否接受更多来源类型的自动数据授权。这同样是政策决定。
4. **字幕覆盖面（决策）**：是否把 8922 实时服务从单一频道扩展出去。客户端服务（8923）会随 EPG 覆盖自动扩大。

## 部署与线上验证

生产主机从开发环境不可达，部署需要由 PM 在 GitHub 和生产主机上完成：

1. 把本分支合并到 `main`（项目规则要求从 remote main 发布）。
2. 在 GitHub Actions 手动运行 `BobTV resource lifecycle backend`，分支选 `main`，勾选 `activate`。
   - stage 步骤会打包 `epg_auto_search_worker.py`、`epg_identity_search.py`、`epg_rotation_observation.py` 三个文件。它们是一组，必须一起部署。
   - 主机审批计划需要加入这次提交的三个文件的前后态 SHA-256。
3. `epg_runtime_health.py` 不在 CI 部署白名单 `SITE` 里，生产哈希表里也没有它的记录。需要 PM 先读取线上文件的哈希，加入 `docs/resource-lifecycle-production-source-hashes-*.json`、`website/deploy/activate_approved_backend.py` 的 `SITE`，以及主机审批计划，或者按既有人工流程替换 `/opt/bobtv/site/epg_runtime_health.py`。
4. 诊断脚本不需要部署。复制到服务器后运行：
   `sudo -u bobtv /opt/bobtv/venv/bin/python diagnose_background_loops.py`

线上验证：

- 部署后等待下一次自动搜索批次（timer 每 2 分钟一次）。读取 `epg_checkpoints` 中的 `channel_auto_search_control`，或运行诊断脚本，确认出现 `upstreamHttpStatus` 和 `pausedSinceUtc`。
- 手动运行一次 `systemctl start bobtv-epg-runtime-health.service`，然后检查 `/var/lib/bobtv/epg/runtime-health.json`：应有 `productivity` 和 `coverageHighWater`；如果代理仍然不通，`issues` 里应有 `auto_search_paused`，并带上状态码。
- 代理修复后，诊断脚本的 EPG 判断应从 `blocked` 变为 `producing`，并且 `mappingsApprovedLast7Days` 大于 0；公开 manifest 的 `channelCount` 应开始增长。
