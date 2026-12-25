# Google Play、苹果 App Store 与鸿蒙 HarmonyOS 公开政策晨检

在 Windows 上定时对比三个应用平台的公开审核和上架政策，有变化时按平台发送邮件。三个平台共用一个本机计划任务 `Survivor-GooglePlay-PolicyWatch`，私有配置、历史数据库和运行日志保存在 `%LOCALAPPDATA%\SurvivorPlayPolicyWatch`。

**首次使用**：先按[部署说明](#部署暂停和变更)安装，再在运行目录中配置自己的邮箱。仓库只提供空白配置模板；测试使用保留的 `example.org` 示例地址和模拟凭据，不会向真实邮箱发送邮件。

每天本机时间 **09:00**，检查以下八个固定来源，每页每天最多一次匿名 HTTPS GET。不打开详情链接、不渲染跟踪脚本，也不登录控制台。

| 平台 | 来源键 | 官方页面 |
|---|---|---|
| Google Play | `announcements` | [英文公告索引](https://support.google.com/googleplay/android-developer/announcements/13412212?hl=en) |
| Google Play | `deadlines` | [开发者计划截止日期表](https://support.google.com/googleplay/android-developer/table/12921780?hl=en) |
| Google Play | `requirements` | [产品要求目录](https://support.google.com/googleplay/android-developer/topic/18850941?hl=en) |
| Google Play | `requirements_memory` | [内存与 DEX 要求正文](https://support.google.com/googleplay/android-developer/answer/18852573?hl=en) |
| 苹果 App Store | `apple_review` | [App 审核指南](https://developer.apple.com/app-store/review/guidelines/) |
| 苹果 App Store | `apple_requirements` | [上架要求与日期](https://developer.apple.com/support/upcoming-requirements/) |
| 鸿蒙 HarmonyOS | `harmony_review` | [华为应用市场通用指南](https://developer.huawei.com/consumer/cn/doc/doccenter-submission/50104) |
| 鸿蒙 HarmonyOS | `harmony_requirements` | [鸿蒙应用发布准备工作](https://developer.huawei.com/consumer/cn/doc/doccenter-submission/agc-help-release-app-prepare-0000002306311921) |

谷歌和苹果使用英文原文；谷歌公告与产品要求目录只覆盖索引实际展示的内容，部分摘要可能被截断。华为使用同一文档的官方中文 `.md` 正文，邮件链接指向供人工核对的文档页。**华为应用市场通用指南涵盖多种应用类型，并非每条规则都适用于鸿蒙。** 不监控一般新闻、独立协议或账号内消息。

首次有效正文只存基线，不当作新规。此后，每个来源与**上一次成功获取的原文**比较；日期、条款、阈值和引用链接参与比较，剔除导航、统计参数等噪声。拒绝跳转、验证码、404/429、语言或主体结构不匹配的响应；某页失败不会覆盖旧基线或阻塞其他页。正文和差异事件使用同一个 SQLite 事务，事件保留完整前后版本，可还原统一差异。HTML 正文过滤和统一差异复用开源 [webchanges](https://github.com/mborsetti/webchanges) 3.40.1；抓取白名单、Markdown 处理、证据校验与投递状态由本工具处理。

## 看当前状态（不联网）

在**任务所属 Windows 账号**下打开 PowerShell，以下命令在任意目录都可用。自动任务从已部署副本执行，和仓库当前分支无关：

```powershell
$root = Join-Path $env:LOCALAPPDATA 'SurvivorPlayPolicyWatch'
$py = Join-Path $root 'venv\Scripts\python.exe'
$watch = Join-Path $root 'app\watch.py'
& $py -B -X utf8 $watch status
& $py -B -X utf8 $watch snapshot deadlines       # 换成表中任意来源键，查看最近成功的原文
Get-ScheduledTaskInfo -TaskName 'Survivor-GooglePlay-PolicyWatch'
```

`status` 列出每页最近成功时间、连续失败次数、告警状态、最近十条检查、所有变更累计计数和最近事件；`failed` 或停在 `started` 不代表政策没变。调度的最近一次起止时间和退出码记在运行目录的 `last-run.log`；0 成功，2 表示检查失败、待发事件/告警未投出或配置有异常。运行机长时间关机时本机不能告警，管理员可核对 `last_ok`、连续失败次数和计划任务最近执行时间。

## 接通 解读模型 与发布组邮箱

编辑**运行目录**的 `settings.json`（字段参考[配置模板](./settings.template.json)）。不要把真实地址、口令或密钥提交到仓库。没有变更、待处理事件或告警时，不产生模型费用或邮件。

**标题与收件人**：三个平台使用同一发布组邮箱。所有晨检邮件和对应弹窗都以 `【Google Play】`、`【苹果 App Store】` 或 `【鸿蒙 HarmonyOS】` 开头，例如 `【苹果 App Store】政策 #13 条款变化 · 审核指南`。每页独立产生变更事件，不跨页去重；助手单独发送的普通邮件不添加平台前缀。

| 通道 | 必填项 | 行为 |
|---|---|---|
| 解读模型 | `model_url`（公司认可的 HTTPS、兼容 `/chat/completions` 的完整端点）、`model_id`（部署标识）、当前用户的 `GPW_MODEL_KEY` 环境变量 | 只发送相关公开原文差异与有界上下文；没有默认公网服务、更不会切换到其他模型。引文不能核验或证据不足时按待核验处理。 |
| 发布组邮箱 | `smtp_host`、`smtp_port`、`smtp_mode`（`starttls` 或 `ssl`）、`smtp_user`、`mail_from`、`mail_to`（一个发布组地址）；当前用户的 `GPW_SMTP_PASSWORD` | 带证书验证的 SMTP 发信，不读取任何邮箱。服务器接受 ≠ 管理员已读。 |
| 本机弹窗 | `popup_enabled`（默认 `true`） | 只在该 Windows 账号的交互会话尝试一次短时提醒，不能替代发信。 |

密钥请在实际运行账号下通过组织允许的本机方式配置，不要放在 JSON、聊天或命令历史里。设置用户环境变量后要确保计划任务新进程取得新环境（必要时注销后重新登录）。`status` 只检查字段是否存在，不测试网络鉴权或实际投递；发信口令除了进程环境变量，也认当前 Windows 用户持久保存的值。

**待处理规则**：正文改变时先入队，解读模型 有充分证据确认仅文字修订才静默归档；实质或不确定的变化发发布组。对疑似文字修订，另校验数字、日期、比较符号及中英文义务用词等信号。模型未配或不可用，但邮箱可用时，只发一次标为“原文有变化，待解读”的原文提醒；恢复后若有实质变化/需核验，再补发解读。不因未配收件人而丢弃待发事件。邮件列出事件号、两个版本的引文或原文差异、日期及建议核对项；不据此判断任何包是否合规或需要重打。SMTP 已接受后若进程恰好在落库前退出，可能出现同一事件号的重复邮件。

**抓取失败告警**：同一页连续 2 次检查失败（`failed`，或进程中断留下的 `started`）时，告警列出连续次数、日期范围、最近错误和最近成功时间；持续失败每 7 天再提醒一次，恢复后的第一次成功补发恢复通知。按平台和通知类型分别汇总，同平台多页同时失败可合发一封。告警与政策变化事件分开，不产生模型费用，也不改动基线；只有投递失败的组会重试。

配置补齐后，下次晨检自动补处理，也可在上面的 PowerShell 会话执行：

```powershell
& $py -B -X utf8 $watch deliver                # 重试待处理事件和告警，不重新采集；有配置时可能实际发信
& $py -B -X utf8 $watch event 1                # 实际存在的事件号；查看完整差异，无网络操作
```

## 助手的后台发信动作

在当前 DSH 配置安装[后台邮件工具](integrations/dsh-mail/)后，可以直接告诉助手「把以下内容发给指定邮箱，主题是……」。助手调用 `send_email(to, subject, body)`；定时晨检在有真实事件时也复用同一个 Python 发件动作。两者都不依赖浏览器、屏幕、LLM 判读或桌面登录邮箱。

- 助手每次明确指定**一个**收件地址，支持中文纯文本主题、正文，不修改正式发布组或待处理队列，不支持附件。只在明确要求发信或已授权的任务中调用；助手工具仅在有 Full access 的 Windows 会话实际执行。
- 两个入口读取运行账号同一份发件配置和授权：先看进程环境变量 `GPW_SMTP_PASSWORD`，为空时直接读取当前 Windows 用户持久保存的值，因此新建或早于授权启动的进程都不必重启。
- `accepted` 表示 SMTP 已接受，不表示邮件到达收件箱；`not_sent` 表示明确未发；`unconfirmed` 表示提交结果不明，不应让动作自动重发。晨检原有的待发队列仍按上述规则处理。
- 管理员从项目稳定目录在 DSH「插件 → 添加插件」安装 `integrations/dsh-mail` 本地包；无需启动额外服务。单独禁用助手插件不会停用晨检，两者不互相调度。

## 部署、暂停和变更

以下命令只用于**新机器首次部署**。在本项目根目录（`install-task.ps1` 所在目录）打开 PowerShell；需要 Windows 当前用户、Python 3.12、PowerShell 5.1+、`uv`（或使用 `python -m venv` 与该环境的 `pip`），并能访问上述三平台的八个官方来源。现有部署升级时只需审核并更新代码，无需新建任务或改动私有配置；保留原谷歌基线和待处理事件，新增来源首次成功只记录基线。

```powershell
$root = Join-Path $env:LOCALAPPDATA 'SurvivorPlayPolicyWatch'
$venv = Join-Path $root 'venv'
uv venv --python 3.12 $venv
uv pip install --python (Join-Path $venv 'Scripts\python.exe') -r .\requirements.txt
.\install-task.ps1
```

不要在已有虚拟环境上重复创建。安装脚本部署列入白名单的晨检模块和后台邮件 Worker，并注册本用户、普通权限的每日任务；不覆盖已有私有配置、基线或不同定义的任务。已有本工具代码升级，先审核变更，再显式运行 `install-task.ps1 -UpdateCode`。产物位于 `%LOCALAPPDATA%\SurvivorPlayPolicyWatch`。任务采用当前账号的交互式登录，不保存 Windows 密码，也不保证关机、注销状态可在 09:00 准点运行；设置了错过后可用时补跑，不追补中间错过的网页版本。若注册被组织权限拒绝，工具仍可手动运行；不要提升权限或换账号踩掉原配置。

## 离线测试

在已安装依赖的 Python 3.12 环境和 Node.js 22 或更高版本下执行：

```powershell
python -B -X utf8 -m unittest discover -s tests
node --test tests/mail_integration.test.mjs tests/mail_plugin.test.mjs
```

## 暂停和恢复

```powershell
# 暂停/恢复：保留数据库和配置，不会触及任何构建任务。
Disable-ScheduledTask -TaskName 'Survivor-GooglePlay-PolicyWatch'
Enable-ScheduledTask -TaskName 'Survivor-GooglePlay-PolicyWatch'
```

**范围**：无 Jenkins 调用、无 Unity 构建、无修改项目流程；仅根据这些公开页面内容提示管理员核验，不能代替各平台的具体账号通知或正式审核。
