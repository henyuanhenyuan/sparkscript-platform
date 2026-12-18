# 星火智稿 · 抖音开放平台 CLI 接入说明

公网 IP `<YOUR_SERVER_IP>` 对应 `/opt/daren-v2/current`，API 服务为
`daren-v2-api.service`，运行账号为 `<SERVICE_USER>`，HOME 为 `/var/lib/daren-v2`。
安装、登录和 MCP 调用均使用该账号和同一份 CLI。

## 安装与授权

按[官方指南](https://lf-aihub.douyinpic.com/obj/developer/douyin-open-cli/douyin-open-cli-installation-guide.md)
识别服务器系统及架构，下载并审查 `install.sh`，使用安装器的版本化安装包和
SHA-256 校验流程。CLI 位于 `/var/lib/daren-v2/.local/bin/douyin-open-cli`，
官方 Skill 位于 `/var/lib/daren-v2/.agents/skills/douyin-open-cli`。

```sh
sudo -u <SERVICE_USER> -H /var/lib/daren-v2/.local/bin/douyin-open-cli --version
sudo -u <SERVICE_USER> -H /var/lib/daren-v2/.local/bin/douyin-open-cli auth login --begin
# 私下向发起登录的用户显示返回的 PNG；用户确认后检查同一个 pending。
sudo -u <SERVICE_USER> -H /var/lib/daren-v2/.local/bin/douyin-open-cli auth login --complete
sudo -u <SERVICE_USER> -H /var/lib/daren-v2/.local/bin/douyin-open-cli auth status
```

不公开二维码，不复制账号票据，不把凭据写入代码或安装记录。后续更新使用官方
安装器并保持安装账号、HOME 和安装位置一致；以新版本 help 和 Skill 为准。

## 工作台连接

独立服务 `daren-v2-douyin-cli.service` 只监听 `127.0.0.1:18844`，
每个 HTTP 请求须携带私有 Bearer 凭据。工作台通过已有 MCP 客户端访问；
MCP 凭据使用工作台现有密钥加密保存，接口列表不会返回明文。

将本仓库以下文件放到固定目录 `/opt/daren-v2/integrations/douyin-open-cli/`：

- `services/mcp/douyin_open_cli_mcp.py`
- `deploy/register_douyin_cli.py`
- `parity/douyin_open_cli_mcp_test.py`

复制 systemd unit 到 `/etc/systemd/system/daren-v2-douyin-cli.service`。
参照 `deploy/systemd/douyin-cli.env.example` 创建
`/opt/daren-v2/douyin-cli.env`，生成随机令牌并将文件权限设为 `0600`。
启动适配服务后，在 API 环境中、以工作台账号运行注册脚本。注册前会完成 MCP 握手
并检查真实 CLI 授权，注册后可在「设置 → 接口 → MCP 连接」查看「抖音官方 CLI」。
工作台助手可按现有账号权限调用这些工具。

研究进入「视频卖点提炼与原文对照」时，系统对已有真实作品链接、缺少原文的抖音视频
调用已启用的官方 MCP 工具。本机没有登记该连接时，使用运行账号的 CLI。Windows 默认
从 `LOCALAPPDATA` 查找，也可用 `DOUYIN_OPEN_CLI_BIN` 指定绝对路径。

官方作品文本带来源单独展示。字幕和转写原文来自实际媒体，挂车关系取自商品卡。
巨量百应 GMV 使用独立授权及来源。Windows 和云端服务账号使用各自的授权存储。
如需复用 Windows 端，可用私有连接将现有 MCP 适配器转发至服务器回环地址，设置
`DOUYIN_CLI_MCP_URL` 后运行注册脚本。Bearer 凭据和账号授权由各自的运行环境保管。

当前 1.0.12 提供四个工具：授权状态、自己的作品、收藏作品、作品文本。
该版本未提供关键词视频搜索命令，也不提供百应成交或 GMV 数据。
作品列表的时间单位是毫秒，收藏列表的时间单位是微秒；作品 ID 始终按字符串传递。
适配器不提供任意命令执行、发布、删除或退出账号。

## 验证与停用

```sh
systemctl is-active daren-v2-douyin-cli.service
sudo -u <SERVICE_USER> -H /opt/daren-v2/venv/bin/python \
  /opt/daren-v2/integrations/douyin-open-cli/parity/douyin_open_cli_mcp_test.py
```

核对工作台 MCP 测试发现四个工具，调用授权状态，按需查询一条真实作品验证。
适配器的参数校验、凭据脱敏和 HTTP 授权测试不访问真实账号。
基础 MCP 接入不需要变更数据库结构。网页扫码入口需要发布前端及 API 代码，并重启 API 服务。

## 网页扫码登录

管理员在「设置 → 接口」的「HTTP 与数据源」或「MCP 连接」页查看「抖音账号」。
未登录时点击「扫码登录」，已有账号时点击「重新扫码登录」即可在页面生成新二维码。
用户使用抖音扫一扫并确认授权后，页面自动核对登录结果并收起二维码。
过期后主动重新生成；刷新页面会恢复同一位管理员尚未过期的流程。

二维码只通过需要管理员权限的接口返回，不使用公开图片链接，也不缓存。
只有发起该次登录的管理员可查看或确认其二维码；其他管理员等待当前流程结束。
认证仍保存在 `<SERVICE_USER>` 的官方 CLI 存储中，供当前整个工作台共用。
账号令牌不发送到前端。新接口位于 `/api/douyin/cli/status`、
`/api/douyin/cli/login` 和 `/api/douyin/cli/login/complete`。

停用时先在工作台停用该 MCP 连接，再停止并禁用
`daren-v2-douyin-cli.service`。保留原授权，后续可重新启用；
只有用户明确要求退出时才运行官方 `auth logout`。
