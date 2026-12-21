# 每日早报 v7

Python 3.12+ 标准库，无需安装依赖。系统 curl 可作图片抓取兜底。

## 本地重排

在仓库根目录运行以下 PowerShell 命令。

```powershell
$env:PYTHONDONTWRITEBYTECODE='1'
$env:PYTHONIOENCODING='utf-8'
$py='C:\Users\于德科\AppData\Local\Python\pythoncore-3.14-64\python.exe'
& $py generate_brief.py --render-only 2026-12-21
```

重排需要对应日期的 JSON、用量记录和站内全文。它重新联网提取配图，更新归档，首页保留最新一期。不调用 OpenAI，也不发信。配图命中统计提取到的地址，外站图片加载失败时保留文字。

去掉重排参数即可生成北京时间当日早报。已有当日 HTML 时自动跳过。`--force` 或 `FORCE_RUN=true` 会再次产生用量并选取新稿。老马家先查新增稿，再按期号降序选取未释放的历史文字稿。索引和释放日期保存在 data/。

## 云端运行

1. 将仓库放在 main 分支。Pages 选择从 main 的 /docs 发布。首页为 docs/index.html，往期在 docs/archive/，全文在 docs/articles/。公开内容包括早报 JSON 和用量记录。
2. 在 Actions Secrets 配置 OPENAI_API_KEY。可选配置 QQ_EMAIL 和 QQ_AUTH_CODE，通知发到该 QQ 邮箱。Actions 变量 SITE_URL 默认为 https://akulamatata1985.github.io/daily-brief/ 。邮件在生成后、推送前发送。
3. 允许工作流向 main 写入。工作流仅接受 workflow_dispatch。可在 Actions 手动触发，或由 cron-job.org 按北京时间每日 POST 到下方地址，替换 OWNER 和 REPO。

```text
https://api.github.com/repos/OWNER/REPO/actions/workflows/daily-brief.yml/dispatches
Authorization: Bearer <目标仓库 Actions 写入令牌>
Accept: application/vnd.github+json
Content-Type: application/json

{"ref":"main"}
```

令牌仅配置在调度服务的请求头中。首次运行后核对 Actions 摘要、main 提交及 Pages 部署记录。若默认 GITHUB_TOKEN 的提交未触发分支式 Pages 构建，需另行配置部署触发方式。
