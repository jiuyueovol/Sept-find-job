# 个人背调 MCP Key 免费获取与多端配置指南

`Sept-find-job` 支持多源企业工商背调自动降级：
`本地缓存 → 企查查（agent.qcc.com） → 天眼查（ai.tianyancha.com） → 启信慧眼 → 宿主网络搜索 → 纯 JD 分析`。

所有个人 Key 均**仅保存在您本机用户目录 `~/.job-skills/config.json`** 中，绝不写入任何 Git 仓库，一次配置永久生效。

---

## 一、如何免费获取个人 MCP Key

> 以下平台均面向个人开发者/求职者提供免费每日或初始体验额度，按需注册 1~3 个即可享受自动降级与当日熔断无缝切换（不配置也能使用宿主网络搜索，完全不阻塞使用）。

### 1. 企查查个人 MCP（推荐第一顺位）
1. 访问企查查 Agent / MCP 开放平台：`https://agent.qcc.com`
2. 使用手机号或微信完成个人账号登录与实名认证。
3. 在控制台创建/复制您的个人 MCP Endpoint URL 或 API Key / Token。

### 2. 天眼查 AI（推荐第二顺位，支持 CLI 与远程 MCP）
- **方式 A（官方推荐 `tyc-cli` + OAuth 登录）**：
  1. 安装 CLI：`npm install -g tyc-cli`
  2. 执行 `tyc login --no-open --no-block`，在浏览器打开授权页输入 6 位验证码完成授权，再运行 `tyc login --resume`。
  3. 官方接入文档：`https://www.tianyancha.com/ai/guide.md`
- **方式 B（远程 MCP Server / API Key）**：
  1. 访问天眼查 AI 平台：`https://ai.tianyancha.com`，登录个人账号并获取调用额度与 API Key。
  2. 官方远程 MCP 端点：`https://mcp.tianyancha.com/mcp`（旧版兼容 `https://mcp.tianyancha.com/v1`），鉴权头 `Authorization: YOUR_API_KEY`。

### 3. 启信慧眼个人 MCP（推荐第三顺位）
1. 访问启信慧眼 / 启信宝开放平台，登录个人开发者账号。
2. 开通企业基础工商/风险查询 MCP 或 API 能力并复制 Endpoint URL / Key。

---

## 二、命令行一键配置（持久化至 `~/.job-skills/config.json`）

在项目根目录运行 `scripts/config_manager.py`：

```bash
# 1. 配置企查查（仅传 Key 时自动使用内置默认端点）
python scripts/config_manager.py set --provider qichacha --api-key "你的企查查Key"

# 2. 配置天眼查（仅传 Key 时自动使用内置默认端点）
python scripts/config_manager.py set --provider tianyancha --api-key "你的天眼查Key"

# 3. 配置启信慧眼（若平台提供了专属 MCP URL，可同时或单独传 --endpoint）
python scripts/config_manager.py set --provider qixin --api-key "你的启信慧眼Key" --endpoint "https://你的启信慧眼MCP端点"

# 4. 查看当前脱敏配置状态与熔断器状态
python scripts/config_manager.py status
```

> 提示：如果某平台提供的是自带鉴权参数的完整 HTTPS MCP URL，也可以只传 `--endpoint "https://..."`（无需重复传 `--api-key`）；请避免将包含真实密钥的命令复制到公开文档或聊天记录中。

---

## 三、兼容宿主已挂载的原生 MCP 工具

如果您已经在 Claude Code / Codex / Antigravity / Cursor / WorkBuddy 等客户端的 MCP 配置中直接挂载了官方的企查查或天眼查 MCP Server：
- **无需重复配置**：`Sept-find-job` 会优先兼容并复用宿主已挂载的原生工商查询工具。
- 当原生工具额度用完或不可用时，依然可以平滑降级到本地 `company_lookup.py` 路由或宿主网络搜索。

---

## 四、常见问题

1. **为什么查过一次的公司不再扣积分？**
   - `company_lookup.py` 默认将查询结果缓存在 `~/.job-skills/cache/companies.json`（默认有效期 7 天），同公司重复查询直接命中本地缓存。
2. **某个平台今天免费积分用完了怎么办？**
   - 脚本识别到积分/额度耗尽后会自动触发**当日熔断**，当天自动跳过该平台并降级到下一平台；**次日 0 点后自动恢复**，也可手动运行 `python scripts/config_manager.py reset-breaker --provider qichacha` 重置。
3. **如何彻底清除本地 Key？**
   - 运行 `python scripts/config_manager.py unset --provider qichacha`，或直接删除 `~/.job-skills/config.json`。
