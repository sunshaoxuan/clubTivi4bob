# Firebase Google 登录：Web 候选

范围为官网 `/account`，固定项目 `bobtv-8c79f`、公开 Web SDK 配置及既有 BobTV 账号/会话。无需服务账号私钥、OAuth client secret 或 Firebase 管理写权限。SDK 复用仓库已有固定版本，通过浏览器 Google 弹窗登录；临时 Firebase 状态使用 NONE 并在完成/取消/失败后 signOut。BobTV 只保留原 HttpOnly 会话，不将 Google ID token 写入浏览器存储或数据库。

## 身份与绑定规则

服务器验证 RS256、公钥 kid、精确 issuer/audience、exp/iat/auth_time、1–128 字符 subject、Google sign_in_provider 与 email_verified。公钥仅取固定 Google 公共证书地址，缓存遵守 max-age，上限六小时，未知 kid 刷新有六十秒下限、响应有大小限制。Firebase 撤销/禁用的实时查验不在本方案中；签名 token 有效期内，BobTV 自身的禁用/撤权仍每次生效。

身份键为 `(firebase:bobtv-8c79f, uid)`，沿用现有 identities 主键。绑定要求当前 BobTV 邮箱会话五分钟内重新验证、本人在页面明确确认、同源 Origin、绑定当前用户与会话的五分钟一次性 ticket。ticket 使用既有 oauth 表，不增加列或新数据库迁移；响应携带服务端确认的目标账号，确认框只使用该目标，防止另一标签页切换共享 Cookie 后误显示旧账号。BEGIN IMMEDIATE 内重新检查会话、用户、ticket、冲突和 token 有效期。单个 UID 不能绑定其他用户，同一用户不能用第二个 Google UID 覆盖原关联。

Google 邮箱和名称不会创建、合并、改名或赋予 BobTV 权限。未绑定用户返回 firebase_link_required，继续原邮箱注册/验证，再明确关联。用户前端邮箱验证成功文案为「已注册成功，等待数据包同步」。本改动不增加频道或数据包申请，不创造新的批准/授权状态。

原 Google OAuth 的已绑定身份继续可登录；未绑定身份停止按同邮箱自动合并。Apple/Microsoft 原流程不改。公共身份不复用旧 `provider=firebase`，跨项目相同 UID 相互独立。旧管理员已绑定 UID 仅在原配置项目通过签名校验、原用户仍是有效管理员且已验证 Google 邮箱与原用户相同的情况下继续登录，不创建用户或迁移绑定。管理员新增绑定需要在 `/admin/account-link` 验证现有管理员邮箱并明确确认，保存为 `firebase-admin:<原配置项目>`；普通用户无权关联。

## 配置、生产影响与回退

`firebase_google_web_enabled` 只有布尔 true 才开启，缺省关闭。固定公开 Web 设置在代码中，无服务端秘密。管理员原 `firebase_api_key`、`firebase_auth_domain`、`firebase_project_id`、`firebase_app_id` 不参与公共配置。原生产配置文件 `/etc/bobtv/accounts.json` 的密钥、邮件配置、所有者、权限、origin 和其他字段均不需要改变。

拟申请的唯一配置差异：在原原生管理员审批下加入 `"firebase_google_web_enabled": true`。这属于生产认证配置变更，本候选没有自行执行。启用前需要确认原邮箱与管理员登录可用，并完成独立安全复核。

管理员仍使用 `/api/v1/account/firebase/*`，完全独立于公共开关；公共页面改用 `/api/v1/account/google-web/*`。两个入口各选服务器配置项目、独立关联 ticket 类型与身份命名空间，不能由请求参数切换项目。原管理员会话、旧绑定以及 native 已绑定登录继续有效。未绑定管理员返回 admin_identity_link_required，使用现有已验证邮箱完成明确关联，不按 Google 邮箱创建权限。

禁用回退：将公共开关恢复 false 或移除，只关闭公共 Google 登录/关联，原管理员 Firebase、邮箱登录及已发会话继续有效。无需数据库迁移或删除绑定。禁止回退到旧式按邮箱自动授予管理权限的代码。

本兼容补丁运行差异为 accounts.py、account_web.js、account_admin_link.html、route_lead_review.py、route_lead_review.html、route_lead_review.js。管理员与公共页面 CSP 各使用自身 authDomain。不会发布客户端、改 EPG/字幕/线路或执行提供方搜索。

当前 resource-lifecycle 激活器 SITE 集合不包含这些账号文件，工作流也没有 auth-only scope，因此不能用其 all/epg_followup 代发，更不能临时扩大白名单。需要原网站发布角色提供现有范围相符的正式通道，并逐文件核现场 before/after、回滚包和仅网站进程恢复；没有该通道就停止生产操作。历史资源 JS 部署脚本只处理三个资源脚本。另读 `tools/deploy_accounts.py`：其固定清单缺少本次公共页面和 route-review 文件，且安装会写认证配置、维护 timer、依赖及隐私页面，因此不能作为本次窄范围补丁的原样发布入口。本轮仅核源代码，没有执行脚本、连接生产或改发布范围。

## 验证

Python 定向覆盖真实 RSA 签名、首次拒绝与明确绑定、重复登录/绑定、同邮箱无关联、Google 邮箱不提权、两用户并发争同 UID、Cookie/Origin、过期/错项目/错 provider/签名、禁用/关闭、旧登录、证书缓存和异常脱敏。Node 测试执行实际 account_web.js 的表单、确认/取消、并发按钮及退出逻辑。完整网站套件覆盖既有服务接口。

旧主线有一条 production-origin 测试导入 ipytv，但 website 测试环境未声明依赖。新增 test-requirements.txt 固定 m3u-ipytv==1.0.2，两个既有 CI 的安装步骤只改用测试清单，生产 requirements.txt 不改，stage/activate/权限/触发均不变；补充 Node 页面测试步骤。

本地浏览器使用独立无个人数据的 Chromium、回环应用、临时数据库、本地生成 RSA token 和 Firebase SDK 替身，实际操作 `/account` 完成邮箱验证、明确关联、退出及再次登录。测试中 signInProvider 为替身，不能算真实 Google 登录、Google Console 配置或正式域名验收。没有使用真实账号、Token 或生产验证码。

上线门禁：最新 head 的 CI 和独立安全复核通过，正式发布通道/逐文件回滚批准齐全，另行批准上述认证开关；部署后用授权测试账号在 Safari 和 Chromium 的正式 HTTPS 页面分别验证原管理员已绑定 Google、原邮箱、真实公共 Google 首次明确关联/重复登录/退出、普通账号不能访问管理接口、关闭开关后旧登录继续可用。没有这些证据不写上线完成。

## 平台边界与控制台

macOS/Windows 可沿系统浏览器打开 `/account` 完成 Web 会话。Web Cookie 不能直接当原生客户端 Bearer，不能把 iframe/WebView 内的 Google 登录算成桌面适配。本轮不更改或发布桌面包；未来若要原生接续，需复用现有单次 ticket/proof 通道并单独验收。

没有操作 Google/Firebase 控制台。若正式浏览器实际返回 auth/unauthorized-domain，才核 Firebase Console → Authentication → Settings → Authorized domains 中是否有 `bobtv.briconbric.com`。Provider 应为 Sign-in method 中已启用的 Google；authDomain 保持 `bobtv-8c79f.firebaseapp.com`。本候选不要求修改 OAuth client secret、Google scopes 或 Spark 配额，不把本地替身测试当作控制台已配置的证据。

官方依据，核查日期 2026-12-17：

- [Firebase Web Google 登录](https://firebase.google.com/docs/auth/web/google-signin)
- [Firebase 服务端 ID token 校验](https://firebase.google.com/docs/auth/admin/verify-id-tokens)
- [授权域名规则](https://firebase.google.com/docs/auth/faq-and-troubleshooting)
