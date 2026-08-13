# Product

## Register

product

## Users

个人/小团队运维者，在本机批量注册 Grok 账号并导出 SSO / OIDC 凭证。使用场景是桌面工具：填好邮箱后端与代理后点开始，盯着日志看成功/失败。

## Product Purpose

grokLcode 桌面控制台。核心任务：配置邮箱源 → 并发注册 → 实时看日志 → 落盘 accounts 与 cpa_auths。成功标准是一次配置、稳定跑完、日志一眼能分出步骤/成功/失败。

## Brand Personality

专注 · 利落 · 终端感

## Anti-references

- 默认 Tk/ttk 灰白系统皮肤
- 杂乱的长表单墙（所有字段一次性铺开）
- 纯文本无级别的日志滚动区
- 过度圆角 / 玻璃拟态 / SaaS 营销落地页气质

## Design Principles

1. **任务优先**：主屏永远是「跑批 + 日志」，配置按场景分区。
2. **一眼扫状态**：成功/失败/运行态用语义色，不靠读完整句。
3. **终端可读日志**：时间 · 线程 · 级别 · 正文分行着色。
4. **密度服务于操作**：桌面工具可以密，但不能挤成无层次的表单墙。

## Accessibility & Inclusion

浅色工作台为主（对齐 grok-register-panel），可切换深色；正文对比 ≥ 4.5:1；关键操作有明确 disabled 态；不依赖纯色传达唯一信息（日志同时有级别标签）。
