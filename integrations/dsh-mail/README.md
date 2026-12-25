# 后台发邮件 / Background email

向助手明确提出收件人、主题和纯文本内容即可。`send_email` 是 Windows 本机的原生助手工具；它复用 Google Play 政策晨检已部署的 SMTP 动作，不打开邮箱、读信或接管屏幕。不要在工具参数或聊天中填写授权码。

先部署项目的 Python 模块，再通过 DSH 插件管理器将本目录作为本地包安装。助手会话须为 Full access，本机发件配置与授权须就绪。`accepted` 表示 SMTP 接受而非已读；`unconfirmed` 表示结果不明，不应自动再次发送。没有任何 SMTP 回执的网页试发不能用于验收此工具。
