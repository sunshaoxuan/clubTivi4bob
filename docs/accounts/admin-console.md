# 管理后台 /admin

`/admin` 是唯一的管理后台页面，包含三个部分，共用导航、样式和登录：

- **概览**（`#overview`）：用户数、管理员、当前有登录、近 7 天新注册、未验证、已禁用，以及线路审核的待核准 / 已核准 / 已入库 / 已上线 / 已拒绝；点数字进入对应的筛选列表。「定时维护」列出每个定时任务的上次运行时间、结果和近 24 小时合计，点任务名展开最近 20 次运行；「最近的目录变化」列出每次发布上线和下线的线路、频道。规则见 [route-maintenance.md](../operations/route-maintenance.md)。
- **账号管理**（`#accounts`）：按全部 / 管理员 / 当前有登录 / 未验证 / 已禁用筛选，搜索邮箱或名称，按注册时间、最近登录或邮箱排序，每页 50 位。每位用户显示登录方式、状态、有效登录数和最近登录。详情里列出有效登录（方式、时间、到期，不含凭证）和针对该用户的操作记录，可以撤销其全部登录（不能撤销自己的，自己用「退出」）。创建、编辑沿用 `POST/PATCH /api/v1/admin/users`；第三方登录账号的邮箱只读。页面下方是最近的管理操作记录（保留 180 天）。
- **线路审核**（`#route-leads`）：原 `/admin/route-leads` 页面。每组标题旁显示「已核准 N · 已入库 N · 已上线 N」，与每张卡片的状态取自同一字段（已入库包括已上线和入库后被停用的）；「刷新状态」和自动刷新会一起更新。

旧地址 `/admin/route-leads` 302 跳转到 `/admin#route-leads`。核准数据、入库和发布流程、`/api/v1/admin/route-leads*` 接口（含 `/approved`）都不变。

## 登录与权限

登录卡片提供 Google（Firebase 项目 `bobtv-8c79f`）及服务器配置的其他单点登录，另有邮箱验证码登录。管理员身份仍由服务器上的 `ADMINS` 邮箱名单决定。邮箱验证码登录只能进入账号管理；线路审核仍要求单点登录会话，此时页面提示并提供「退出并用单点登录重新登录」。

新增的只读或管理接口都在 `website/admin_console.py`，每次请求检查管理员身份：

| 接口 | 说明 |
|---|---|
| `GET /api/v1/admin/overview` | 概览数字 |
| `GET /api/v1/admin/accounts?q=&filter=&sort=&offset=` | 用户列表；filter：all/admin/active/unverified/disabled；sort：created/login/email |
| `GET /api/v1/admin/accounts/{id}` | 用户详情、有效登录、操作记录 |
| `POST /api/v1/admin/accounts/{id}/sessions/revoke` | 撤销该用户全部登录并记录操作 |
| `GET /api/v1/admin/audit?offset=` | 最近的管理操作 |

## 部署方式

ccnode 上的 `accounts.py` 来自提交 `19f358a2`（按邮箱名单认定管理员），main 上的 `accounts.py` 是尚未部署的重写版。两者都含同样的旧 `/admin` 页面路由。`tools/accounts/admin_console_accounts.py` 是唯一的变换：删掉这三个旧路由，并在线路审核旁挂上 `admin_console` 路由，其余字节不变（测试核对）。main 版已按此变换；线上版在部署时由 `19f358a2` 的原文件生成。

`tools/deploy_admin_console.py --key KEY --commit COMMIT [--dry-run]` 只部署已合并到 main 的提交：核对服务器上的旧文件哈希，备份旧文件和 `accounts.sqlite3`、`route_lead_review.sqlite3`（quick_check）到 `/var/lib/bobtv/deployment-backups/admin-console-<UTC>/`，原子替换并重启 `bobtv.service`。`--rollback BACKUP_DIR` 恢复旧文件、删除新增的 `admin_console.*` 并重启。旧的 `account_admin.html/js`、`route_lead_review.html` 留在服务器上不再提供，`account_admin.css` 仍以 `/admin/accounts.css` 提供给独立的账号页。
