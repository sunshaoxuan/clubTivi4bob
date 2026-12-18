# BobTV 专用 Firebase Google 登录

目标项目固定为 `bobtv-8c79f`，正式 Web 入口为 `bobtv.briconbric.com/account`。公开 Web SDK 配置已有于代码，不需要服务账号私钥或 OAuth client secret。旧共享 Firebase 配置不再参与登录、CSP 或项目选择；不删除旧项目、旧配置或数据库绑定记录。

## 账号与管理员接续

普通入口 `/api/v1/account/google-web/*` 与兼容管理员入口 `/api/v1/account/firebase/*` 都只验证专用项目的 Google ID token。服务器验证 RS256/kid、issuer/audience、exp/iat/auth_time、subject、Google provider 和已验证邮箱。项目由服务器决定，拒绝旧共享项目 token。

同一新项目 UID 只有一个 BobTV 归属，身份键统一为 `(firebase:bobtv-8c79f, uid)`。普通与管理员入口分别有明确用途、独立绑定 ticket 类型和频率限制，管理员入口还要求已有 BobTV 管理权限。Google 邮箱、同名、相同原始 UID 都不会创建账号、自动关联或授予权限。旧 `firebase` 无项目绑定不用于登录推断；已知 `firebase-admin:bobtv-8c79f` 的记录在明确关联时仍检查既有归属，不能跨账号转移，数据保留。

管理员未迁移时先通过原 `/admin` 邮箱验证登录，再到 `/admin/account-link` 明确关联新 Google 身份。关联要求五分钟内的邮箱重新验证、当前用户/会话专属一次性 ticket、Google 近期验证、同源 Origin 及明确确认；确认框使用服务器给出的目标账号。管理员关联还核实 Google 已验证邮箱与当前已有管理员邮箱相同，避免关联错误。BEGIN IMMEDIATE 内重验会话、用户、权限、ticket、有效期和唯一归属。普通账号不能使用管理员关联入口；从普通入口登录也只取得其已有 BobTV 权限。

原邮箱、Apple/Microsoft、已经绑定的原生 Google OAuth、全部有效 BobTV 会话及账号数据保留。不需要旧共享 Firebase 能登录作为新链路的前提。原管理员权限规则未扩大，邮箱管理入口保持可用；需要 Google 身份的管理操作应在新入口明确绑定后进行。

前端邮箱验证成功显示「已注册成功，等待数据包同步」。不增加申请频道或数据包，不开放新的注册政策。

## 停用与安全回退

`firebase_google_web_enabled` 仅布尔 true 启用专用 Google 登录和关联，缺省关闭。两个 Firebase URL 是新机制的不同入口，关闭时都拒绝新 Google 登录/关联。原邮箱/原生 OAuth、已有 BobTV 会话、账号和绑定数据仍可用。旧共享项目不会被重新启用。

首选回退保留新代码，仅恢复该开关原值。禁止将按 Google 邮箱自动授予管理员的旧代码视为默认恢复目标。若需要代码恢复，正式发布角色须先核定现场旧字节、可用邮箱/管理员安全恢复行为、逐文件摘要/所有权/模式、原状态及受保护的恢复工件。Git 参考包不等于现场恢复包。

候选运行集合为七文件：accounts.py、account_web.html、account_web.js、account_admin_link.html、route_lead_review.py、route_lead_review.html、route_lead_review.js。网站启动 unit、app.py、数据库 schema、依赖、定时任务、EPG、字幕、线路及客户端不变。

## 可执行的离线交付准备

`tools/accounts/prepare_google_release.py` 提供 build / preflight 两个本机入口，仅生成工件与技术前检结果，没有网络、安装、SSH、systemctl 或授权能力。build 从固定 Git SHA 取精确七文件并给逐文件摘要；不会覆盖原交接目录。preflight 从指定的可信本地仓库复核具名提交的七文件真实字节，再绑定包/提交/现场摘要、存在性/元数据、配置原开关/元数据、网站原状态、已核加载范围及恢复包。缺项或漂移拒绝，不输出原异常、路径或凭据；gzip 截断、压缩损坏也返回相同的脱敏 blocked JSON。恢复计划保留原 active 或 inactive 状态及缺文件状态，不依据 timer enabled 猜测启动状态。

即便技术前检通过也始终输出 `production_approved:false`。审批回执编号需由正式网站发布角色独立确认真实性与权限，不因输入一个编号获得批准。工具不修改或绕过现行发布校验器/白名单，不安装常驻权限，不替代正式维护流程。原 resource-lifecycle 通道不接纳账号组，旧 deploy_accounts.py 还会写其他配置/任务，均不原样执行。

本轮未连接生产。最后必需的批准对象为：由现有正式网站发布角色确认的本次限包维护渠道、精确候选七文件和现场恢复证据、唯一公共开关差异、仅网站原活动状态的维护与恢复。若该角色或受保护恢复机制不可核，保持未部署，不能自行加权限或改门禁。

## 验收范围

隔离应用测试直接请求真实 FastAPI 路由，使用临时 SQLite、合成 RSA token/SDK、邮箱发送替身，覆盖明确迁移、普通/管理员边界、同 UID 单归属、旧项目拒绝、旧共享配置缺失/不同值不阻塞、停用时邮箱与会话保留、并发绑定和原生已绑定登录。交付工具测试执行实际 CLI，并用合成现场证据核拒绝和中断恢复计划。它们不等同真实 Google 登录或生产上线。

真实验收使用独立 Safari 和 Chromium 会话，由已授权测试账号依次验证：原邮箱及现有管理员权限；公共 Google 未绑定拒绝自动合并；邮箱重新验证后明确绑定；重复登录/退出；普通用户管理接口拒绝；管理员接续新项目；公共功能停用时原邮箱/其他已绑定登录及现有会话保留。只记录结果、时间、版本和错误类别，不记录密码、Token 或个人账户内容。不打开个人浏览器配置，不索取密钥或 Token。

无真实测试账号或适配正式发布渠道时，先完成独立测试与 PR，不把此条件阻碍重新解释为旧 Firebase 必须恢复。未操作 Firebase Console；`unauthorized-domain` 按实际新项目结果判断，不套用旧项目错误。

官方依据：

- https://firebase.google.com/docs/auth/web/google-signin
- https://firebase.google.com/docs/auth/admin/verify-id-tokens
- https://firebase.google.com/docs/auth/web/auth-state-persistence

## 线路核准页切换到专用项目（2026-12-18）

生产机 ccnode 的网站仍是提交 `19f358a2`/`ccf92380` 的版本（`/admin/route-leads` 用 Firebase Google 登录，管理员按 `ADMINS` 邮箱白名单），上面的专用项目重写尚未部署。该版本的网页端 Firebase 配置、页面 CSP 中的 authDomain 和服务器校验 ID token 时用的项目 ID 都读 `/etc/bobtv/accounts.json` 的四个字段，原值指向共享项目 `r-hospital-c8069`，`bobtv.briconbric.com` 不在它的授权网域里，于是报 `auth/unauthorized-domain`。

`tools/accounts/configure_firebase.py --key KEY [--dry-run]` 只把这四个字段换成 `bobtv-8c79f`：先核对线上 accounts.py 的白名单仍为 sunshaoxuan@gmail.com、sunsx@outlook.com 且按配置读项目 ID，再把原文件和现场四个网页文件的摘要备份到 `/var/lib/bobtv/deployment-backups/firebase-bobtv-8c79f-<UTC时间>/`，原子替换并保留属主和权限。代码、白名单、服务和其他配置都不变，每次请求都重读配置，不需要重启。回退：把备份的 `accounts.json` 复制回 `/etc/bobtv/accounts.json`（root:bobtv 0640）。

切换后新项目的 Google UID 与旧项目不同；该版本按邮箱找到已有管理员账号，新增一条 `firebase` 身份记录，旧记录保留。
