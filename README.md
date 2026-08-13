# grokLcode

Windows 桌面 Grok 注册控制台。填好邮箱后端和代理，点开始，盯着日志看成功 / 失败。成功号会落盘 SSO 账本，并可选铸出免费 Grok 4.5 / 4.6 用的 OIDC（CPA `xai-*.json`）。

> **法律责任：胡乱使用由你本人承担，不是一句「免责」就能了事。**  
> 违反 xAI / 邮箱商条款、批量倒卖账号、用于欺诈或任何违法违规行为，后果自负。作者不背书、不担责。详见 [LEGAL.md](LEGAL.md)。第一次打开程序必须点「我已知悉并自行承担法律责任」才能继续。

[![GitHub](https://img.shields.io/badge/GitHub-LcodeCoder%2Fgrok--register-181717?logo=github)](https://github.com/LcodeCoder/grok-register)

## 界面

配置（邮箱 / Clash / CPA，开始按钮钉在底部）：

![配置页](static/setting.png)

跑批日志（时间 · 线程 · 级别 · 正文）：

![日志页](static/running.png)

账号列表（模型 / 测试 / 续期 / 补传 / 删除）：

![账号页](static/account_list.png)

## 两种用法

### 1. 解压即用（推荐）

1. 安装本机 **Google Chrome**（注册和铸造会拉起有头浏览器）
2. 从 [Releases](https://github.com/LcodeCoder/grok-register/releases) 下载 `grokLcode-windows-x64.zip`
3. **先解压到文件夹**（不要在压缩包里直接双击，也不要只拖出一个 exe）
4. 双击 `grokLcode.exe`。第一次启动会解压自身，大约十几秒
5. 第一次会弹出教程（F1 可再开）。在「配置」填邮箱和代理，点底部 **开始注册**

`config.json`、`accounts_*.txt`、`cpa_auths/` 都写在 exe 同目录。

若提示 `Failed to load Python DLL` / 找不到模块：先解压完整 zip；再安装 [VC++ 2015–2022 x64](https://aka.ms/vs/17/release/vc_redist.x64.exe)；检查杀毒软件有没有隔离文件。

本机打包：

```powershell
powershell -ExecutionPolicy Bypass -File scripts/build_exe.ps1
# 产物：dist/grokLcode/grokLcode.exe
#       dist/grokLcode-windows-x64.zip
```

### 2. 源码运行

需要 Python 3.13、[uv](https://github.com/astral-sh/uv)、本机 Chrome。

```powershell
git clone https://github.com/LcodeCoder/grok-register.git
cd grok-register
uv sync
uv run python grok_register_ttk.py
```

或双击 `start.bat`。

可选：复制模板再改。不复制也行，GUI 里填完点开始会写出 `config.json`。

```powershell
copy config.example.json config.json
```

## 它做什么

一条成功链路产出两类凭证，**不要混用**：

| 产物 | 用途 | 落盘 |
|------|------|------|
| **SSO** | grok.com / grok2api Web 池 | `accounts_cli.txt` / `accounts_YYYYMMDD_HHMMSS.txt` 第三段 |
| **OIDC（CPA xAI）** | 免费 Grok 4.5 / 4.6（Grok Build / `cli-chat-proxy`） | `cpa_auths/xai-<邮箱>.json` |

免费 4.5 **不能**拿账本里的 sso JWT 直接打，必须再走 `accounts.x.ai` device-auth 铸 OIDC。

```
邮箱后端 → 注册 accounts.x.ai → SSO 账本
       → （可选）grok2api 入池
       → device-auth 铸 OIDC
       → cpa_auths/xai-email.json
       → （可选）CPA 热加载 / management 上传
```

## 配置页怎么填

开始 / 停止钉在配置页最底下，不用滚回去找。

**运行**

- 邮箱服务商：`cloudflare` / `cloudmail` / `duckmail` / `yyds`（下面字段会跟着切）
- 数量、并发（第一次建议 1×1，稳定后再加）
- 代理：`http://127.0.0.1:7890` 一类。xAI 通常需要；留空=直连

**Clash 节点（可选）**

填 Clash / Mihomo external-controller（常见 `http://127.0.0.1:9097`），刷新后切节点。随机切换必须填关键字，如 `香港`。

**邮箱后端**

| 服务商 | 必填 |
|--------|------|
| Cloudflare 临时邮箱 | API Base、路径四段、默认域名；按 settings 的 `needAuth` 选鉴权 |
| CloudMail | Worker URL、管理员邮箱/密码、默认域名 |
| DuckMail / YYDS | API Key 或 JWT |

CF 路径常见两套（逗号四段，必须和后端一致）：

```
新：/api/domains,/api/new_address,/api/token,/api/mails
旧：/domains,/accounts,/token,/messages
```

**CPA · OIDC**

- 注册成功后 mint OIDC：默认开
- Base URL：**必须** `https://cli-chat-proxy.grok.com/v1`（不要填 `api.x.ai`）
- 导出目录：默认 `./cpa_auths`
- 无头：保持关。纯 headless 容易被 Cloudflare 拦
- Management：可选，测连通后再开上传

点「开始注册」会先保存 `config.json`。F1 打开分章教程，可对照着填。

## 账号页

列表聚合 `accounts_cli.txt` + 所有 `accounts_*.txt`。同一邮箱以较新的文件为准。

| 操作 | 作用 |
|------|------|
| 点邮箱 | 看密码 / SSO（可显示、复制） |
| 右键邮箱 | 复制邮箱 |
| 模型 | 拉该号 `cli-chat-proxy` 的 `/models` 目录 |
| 测试 | 发一条 hello，更新状态 |
| 续期 | 刷新 token；不行再协议铸；再不行开浏览器 |
| 补传 | 把本地 `xai-*.json` 推到 CPA management |
| 删除 | 清本地账本和 CPA 文件（先确认）。不动 `emails_used.txt`，也不删远端 |

`/models` 上游现在经常只展示一条（例如 `grok-4.6`）。目录里没有的 id（如 `grok-4.5`）仍可能能直接调用，列表以目录为准，不会逐个实测。

## 日志

每一行：时间 · 线程 · 级别（STEP / OK / ERR / WARN / CPA / INFO）· 正文。停在底部会跟随新行。「复制全部」进剪贴板。

第一次跑通，日志里应依次出现：创建邮箱 → 验证码 → 填资料 → SSO → 注册成功 → `[cpa] 已写 xai-....json`。

## 快捷键

| 键 | 作用 |
|----|------|
| `F1` | 教程 |
| `Ctrl+1` / `2` / `3` | 配置 / 账号 / 日志 |
| `Ctrl+F` | 账号搜索 |
| `Esc` | 关弹窗；在搜索框则清空 |

## 环境与代理

| 依赖 | 说明 |
|------|------|
| Windows 10/11 桌面 | GUI + 有头 Chrome |
| Chrome | DrissionPage 驱动注册 / 铸造 |
| 代理 | 访问 xAI 通常需要，如 Clash `7890` / `7897` |
| 可选 | grok2api、CLIProxyAPI(CPA)、Clash API |

代理优先级：

```
cpa_proxy  >  proxy  >  环境变量 https_proxy / http_proxy
```

`cpa_proxy` 填 `direct` / `none` / `off` 时，铸造强制直连。Chromium `--proxy-server` 不能带账号密码。

## 源码 / CLI

```powershell
uv sync
uv run python grok_register_ttk.py
uv run python register_cli.py --extra 1 --threads 1
uv run python -u scripts/backfill_cpa_xai_from_accounts.py --limit 1 --probe --timeout 300
```

`register_cli.py`：`--extra N` 再注册 N 个；`--count N` 是总数目标（含已有行）。不要用 `--count 1` 期望「只新开 1 个」。

Linux 服务器无桌面时用 Docker（见 `Dockerfile`），OIDC 确认默认仍要有头浏览器。

## 目录

```
grok-register/
  grok_register_ttk.py     # 桌面入口
  start.bat                # 源码一键启动
  ui_guide.py              # 应用内教程
  clash_api.py             # Clash / Mihomo
  cpa_export.py            # 注册成功 → 铸 OIDC
  cpa_xai/                 # mint / probe / 写 xai-*.json
  turnstilePatch/          # Cloudflare Turnstile 扩展
  config.example.json      # 配置模板（// 键是注释）
  static/                  # README 截图
  scripts/                 # 补认证、探测、打包
  grokLcode.spec           # PyInstaller
```

运行后本地才会出现（已 gitignore）：

```
config.json
accounts_*.txt / accounts_cli.txt
cpa_auths/xai-*.json
emails_used.txt
```

## 排错

| 现象 | 处理 |
|------|------|
| 打不开注册页 | 代理 / Clash 节点能不能访问 x.ai |
| 创建邮箱失败 | Key、CF Base、路径四段、鉴权模式 |
| 一直等验证码 | 域名 MX、messages 路径、CloudMail token |
| SSO 等不到 | 保持有头；确认 `turnstilePatch` 还在 |
| 铸 OIDC 失败 | 换节点再续期；不要开无头 |
| hello / 模型失败 | 先看是否过期；Base URL 必须是 cli-chat-proxy |
| exe 闪退 | 先装 Chrome；杀毒软件可能误报 PyInstaller 包 |
| `/models` 只有 4.6 | 上游目录如此；调用仍可写 `grok-4.5` |

调试以 token 端点真正返回 `access_token` 为准，不要只信页面上的 “return to your device”。

## 安全

- `config.json`、账本、`cpa_auths/*.json` 含密码和 refresh_token，**不要提交 git、不要发到公开图床**
- 本仓库的截图已打码邮箱；你自己截图时注意日志里的账号
- 免费 Build 有额度和风控，批量请控并发和间隔

## 法律责任

完整条文见 [LEGAL.md](LEGAL.md)。摘要：

- 本软件仅供合法授权范围内的本机运维与调试。
- **违规、滥用、倒卖、违法使用，法律责任由使用者承担。**
- 作者、贡献者不对你的行为或任何损失、处罚、封禁负责。
- 不同意请立刻停用并删除软件和导出文件。

## 友情链接

- [LINUX DO](https://linux.do) -- 新理想社区
