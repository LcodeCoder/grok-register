"""Chaptered in-app guide for the grokLcode workbench."""

from __future__ import annotations

CHAPTERS: list[dict] = [
    {
        "id": "welcome",
        "title": "欢迎",
        "tab": None,
        "summary": "先看懂整条链路，再动手。",
        "body": """法律责任（必读）

  胡乱使用要自己负法律责任，不是「免责声明」四个字就能推掉。
  违反 xAI / 邮箱商条款、倒卖账号、欺诈或任何违法违规，后果由你承担。
  作者不背书、不代你担责。完整条文见仓库 LEGAL.md。
  不同意请关掉软件并删除全部导出文件。

grokLcode 是本机桌面注册控制台。一次配置，稳定跑完，日志一眼分出步骤 / 成功 / 失败。

整条链路

  邮箱后端  →  注册 accounts.x.ai  →  写出 SSO
       →  （可选）grok2api 入池
       →  device-auth 铸造 OIDC
       →  落盘 cpa_auths/xai-<邮箱>.json

两类凭证不要混

  SSO     给 grok.com / grok2api Web 池。写在账本第三段。
  OIDC    给免费 Grok 4.5（Grok Build / cli-chat-proxy）。必须再铸一次，
          不能拿 SSO JWT 直接打 4.5。

建议第一次这样走

  1. 本指南看到「开始注册」那一章
  2. 数量=1，并发=1，代理填好
  3. 点开始，去「日志」看是否出现邮箱、验证码、SSO
  4. 成功后再去「账号」做模型 / 测试 / 续期

右下角「去这一页」会把主窗口切到对应页，教程可以开着对照填。""",
    },
    {
        "id": "mail",
        "title": "邮箱后端",
        "tab": "config",
        "summary": "四种服务商，只填当前这一种。",
        "body": """在「配置」页最上面选邮箱服务商。下面的字段会跟着切换，不用的不用填。

DuckMail

  · 需要 DuckMail API Key
  · 适合快速开号；Key 填错时日志会在创建邮箱一步失败

YYDS

  · 填 YYDS API Key 或 JWT
  · 字段和 DuckMail 共用同一个输入框，选中 YYDS 后标签会变成 Key / JWT

Cloudflare 临时邮箱（cloudflare_temp_email）

  先去你的临时邮箱服务查 settings：
    /open_api/settings   /api/settings   /health_check
  对照填写：
    Cloudflare API Base   = settings 里的 api_base，如 https://xxxx.pages.dev
    默认域名              = domains / defaultDomains，可逗号轮换 a.com,b.com
    CF 路径               = 必须和后端真实路由一致，逗号四段
        新：/api/domains,/api/new_address,/api/token,/api/mails
        旧：/domains,/accounts,/token,/messages
    鉴权
        needAuth=false  → 模式选 none，Key 可空
        needAuth=true   → 按后端选 bearer / x-api-key / query-key，并填 Key

CloudMail（maillab / cloud-mail）

  · CloudMail URL：Worker 地址，如 https://mail.xxx.workers.dev
  · 管理员邮箱 + 管理员密码：用来换公开 token 查信
  · 默认域名：必须填，如 yourdomain.com
  · 管理面板请关掉注册 Turnstile，或确保 /api/register 可用
  · 收信走 /api/public/emailList，token 会自动刷新

默认域名

  单域名或逗号分隔多域名。多域名时按轮询取，避免打满同一个域。""",
    },
    {
        "id": "proxy",
        "title": "代理与 Clash",
        "tab": "config",
        "summary": "xAI 通常需要代理；Clash 可在本页切换节点。",
        "body": """注册代理

  · 「运行」区的代理，给注册 Chromium 和邮箱 HTTP 用
  · 例：http://127.0.0.1:7890
  · 留空 = 直连。直连打不开 accounts.x.ai 时，日志会卡在打开注册页

CPA 代理

  · 「CPA · OIDC 导出」里可单独填
  · 留空则沿用上面的注册代理
  · 填 direct / none / off 表示铸造时强制直连

Clash 节点

  1. 填 Clash API（常见 http://127.0.0.1:9097）和密钥
  2. 点「刷新节点」，选策略组和节点
  3. 「切换节点」立即生效，并写回 config.json
  4. 「测延迟」看当前组延迟

随机切换

  · 勾选后必须填关键字，如 香港 / 日本 / JP
  · 只在匹配关键字的节点里随机
  · 没填关键字就点开始，会被拦住

建议：先手动切到一个能打开 x.ai 的节点，再开注册。""",
    },
    {
        "id": "cpa",
        "title": "CPA · OIDC",
        "tab": "config",
        "summary": "免费 Grok 4.5 只认这份凭证。",
        "body": """为什么还要铸 OIDC

  SSO ≠ OIDC。免费 Grok 4.5 必须走 accounts.x.ai device-auth，
  写成 CPA 的 type=xai 文件。只拿账本里的 sso JWT 打 4.5 会失败。

注册成功后 mint OIDC

  · 默认打开。成功号会弹出有头 Chromium 走确认
  · 纯无头容易被 Cloudflare 拦，保持「无头」关闭

导出目录

  · 默认 ./cpa_auths
  · 成功文件名：xai-<邮箱>.json

Base URL

  · 必须是 https://cli-chat-proxy.grok.com/v1
  · 不要填 api.x.ai

超时

  · 铸造整段上限，默认 300 秒，最少 30

复制到热加载目录

  · 可选。打开后额外拷一份到 CLIProxyAPI 的 auth-dir

上传到 CPA management

  · 远程 POST /v0/management/auth-files
  · 先填 Management 地址和 API Key，再点「测试连通」
  · 「测试连通」会分别测 auth.x.ai 和 CPA 管理端

铸造时浏览器会自动点：继续 → 邮箱登录 → 真实点击「允许」。""",
    },
    {
        "id": "run",
        "title": "开始注册",
        "tab": "config",
        "summary": "先 1×1 跑通，再加并发。",
        "body": """底部操作条（不用滚到页尾）

  · 「开始注册」：保存当前配置到 config.json，然后开跑
  · 「停止」：通知工作线程收尾，当前这一步结束后停

必填自检（点开始前）

  1. 邮箱服务商对应字段已填
  2. 数量 ≥ 1
  3. 并发 1–10，第一次用 1
  4. 若开了 Clash 随机切换，关键字不能空

推荐第一次

  数量 = 1    并发 = 1    代理已通    NSFW 可勾

跑起来之后

  · 顶栏状态变成「运行中」
  · 立刻切到「日志」看步骤
  · 成功号实时追加 accounts_YYYYMMDD_HHMMSS.txt
  · 同时会写入 / 合并进账号列表（accounts_cli.txt + accounts_*.txt）

注册后开启 NSFW

  勾选后，成功账号会再调一次接口打开对应设置。失败不会回滚账号。

grok2api 入池（可选）

  · 本地自动入池：把 SSO 写入本地 token 池
  · 池名：ssoBasic 或 ssoSuper
  · 远端自动入池：再调远端管理接口
  · 池子挂了不会阻断注册，日志里会有 Debug 行""",
    },
    {
        "id": "accounts",
        "title": "账号页",
        "tab": "accounts",
        "summary": "模型、测试、续期、补传、删除。",
        "body": """列表从账本聚合：accounts_cli.txt + 所有 accounts_*.txt。同一邮箱以最新一笔为准。

点开一行

  · 左键点邮箱：看密码和 SSO（默认掩码，可显示 / 复制）
  · 右键点邮箱：复制邮箱

状态圆点

  ● 可用    实测 hello 通过
  ● 未测    本地有 xai 文件，还没测
  ● 过期    JWT 已过期，点「续期」
  ● 失效    实测失败
  ● 未铸    还没有 OIDC 文件，「模型 / 测试 / 补传」是灰的
  ● error   探测异常

五个按钮（每个账号一行末尾）

  模型    拉本账号 cli-chat-proxy 模型 + CPA 网关目录
  测试    用该号发一条 hello，更新状态
  续期    刷新 token；不行就 SSO 协议再铸；再不行就开浏览器
  补传    把本地 xai-*.json 推到 CPA management
  删除    从本地账本和 CPA 文件移除（先确认）。不动 emails_used.txt，
          也不删远端 CPA 管理端上的文件

顶栏

  刷新        重读账本
  续期过期    批量处理已过期的 xai 文件
  全部模型    网关目录 + 每个已铸账号的模型

搜索

  · 输入即过滤（约 160ms）
  · Esc 清空
  · 无结果时会提示，可一键清空条件""",
    },
    {
        "id": "log",
        "title": "日志",
        "tab": "log",
        "summary": "时间 · 线程 · 级别 · 正文。",
        "body": """每一行四段

  12:04:11    时间
  T2          工作线程（没有前缀就是主流程）
  STEP/OK/ERR/WARN/CPA/INFO    级别色块
  正文        已去掉 [+][-][!][*][cpa] 前缀

怎么扫

  STEP   打开注册页 / 创建邮箱 / 验证码 / 填资料 / 等 SSO
  OK     注册成功、铸造完成
  ERR    失败、异常、错误
  WARN   停止、跳过、超时、未收到验证码
  CPA    铸造、探测、补传
  INFO   其余

第一次跑通，日志里应依次出现

  已创建邮箱: xxx@你的域名
  本轮邮件数量 / 提取到验证码
  资料已填
  等到 sso
  注册成功
  [cpa] 已写 cpa_auths/xai-....json

停在底部会自动跟随新行；往上翻之后不再抢滚动条。
「复制全部」把当前日志进剪贴板，方便贴给协作者。""",
    },
    {
        "id": "trouble",
        "title": "排错",
        "tab": "log",
        "summary": "卡在哪一步，就查哪一块。",
        "body": """打不开注册页

  · 代理没开，或 Clash 节点不能访问 x.ai
  · 先在浏览器用同一代理打开 https://accounts.x.ai

创建邮箱失败

  · DuckMail / YYDS：Key 错或额度没了
  · Cloudflare：API Base、路径四段、鉴权模式不一致
  · CloudMail：URL / 管理员账密 / 默认域名；注册接口是否被 Turnstile 挡住

一直等验证码

  · 域名 MX / 路由没指到你的邮箱后端
  · CF 的 messages 路径填错
  · CloudMail 公开 token 没拿到（看日志里 public/genToken）
  · 工具会换新邮箱重试 3 次

SSO 等不到

  · 页面被 Cloudflare / Turnstile 拦
  · 保持有头浏览器，不要开无头
  · 确认 turnstilePatch 扩展目录还在项目里

铸 OIDC 失败

  · 代理换节点再点「续期」
  · password 缺失的号无法走浏览器登录
  · 超时调到 300 以上
  · 日志里会写是 refresh / 协议 / 浏览器哪一段失败

hello / 模型失败

  · 先看状态是不是过期，过期先续期
  · Base URL 必须是 cli-chat-proxy.grok.com/v1
  · CPA management 填错只影响补传，不影响本地测试

删除了还能再注册同一邮箱？

  · 不会。emails_used.txt 还在，避免拿已用过的邮箱再打 xAI""",
    },
    {
        "id": "keys",
        "title": "快捷键",
        "tab": None,
        "summary": "手不离键盘。",
        "body": """全局

  F1          打开或前置本教程
  Ctrl+1      配置
  Ctrl+2      账号
  Ctrl+3      日志
  Esc         关掉最上层弹窗；在账号搜索框则清空关键字

账号页

  输入即搜索
  回车        立即按当前关键字过滤
  点邮箱      查看密码 / SSO
  右键邮箱    复制邮箱

主题

  顶栏「浅色 / 深色」即时切换。任务跑着时不能切，避免拆掉正在写日志的界面。

配置

  点「开始注册」会先保存 config.json。
  关掉启动教程后，随时按 F1 或点「教程」再打开。""",
    },
]


def chapter_index(chapter_id: str) -> int:
    for i, ch in enumerate(CHAPTERS):
        if ch["id"] == chapter_id:
            return i
    return 0
