# 按学院手动发送晚归报表

管理员在概览页选择统计日期并点「查看」，再选学院、周报或月报。确认页有效期五分钟。报表使用该日期所在自然周或自然月，查询发送时的同步快照。每位启用的辅导员只收到其原权限与所选学院交集内的达标名单。无名单不发。相同学院、类型和周期处理完成后 60 秒内拒绝重复提交，服务重启会清空该内存记录。

Web 继续以只读方式查询，运行时隐藏 SMTP 配置。手动服务使用现有 wyt 账户和私有 Unix 套接字，不开网络监听端口。它只接受学院、日期、类型和用于核对的阈值，独立决定收件人和正文。手动服务用只读 SQLite，不读取或更新定时发送记录。仅信任该系统账号下的本地进程，勿给不受信任用户该账号的执行权限。

## 已部署手动邮件时，仅更新学院选项

收件学院按 `CAMPUS_DEPARTMENTS` 顺序显示，末尾追加名册中不重复的自定义学院。选项不受所选日期、晚归记录或辅导员数量限制。Web 确认和本地邮件服务使用同一份可选范围。辅导员仍只收到原有授权范围与所选学院交集中的达标学生，空名单不会调用 SMTP。

已运行 PR #13 的服务器先按下文第 1、2 节上传**新包**并预检。若已拿到新包，直接上传至 `~/manual-mail-compatible.tar`。确认两项服务正在运行后，在同一 Bash 会话用以下命令替代第 3 节。请避开正在发送的手动任务。

```bash
systemctl is-active door-cloud-web
systemctl is-active door-manual-mail
test -f "$work/release/before/access_control/manual_mail.py"
sudo systemctl stop door-cloud-web
for file in manual_mail.py desk/web.py; do
    install -m 0644 "$work/release/ready/access_control/$file" "access_control/$file"
done
.venv/bin/python -B -c 'import access_control.cloud_admin; from access_control.manual_mail import mail_departments'
sudo systemctl restart door-manual-mail
sudo systemctl start door-cloud-web
sleep 3
for unit in door-cloud-web door-manual-mail door-mail; do systemctl is-active "$unit"; done
test -S /run/door-manual-mail/report.sock
```

刷新概览，选择尚无学生的学院，打开确认页后点「取消」。不要在生产环境确认发送。若仅撤销此次更新，恢复预检备份的两个文件，保留原有手动邮件功能。

```bash
sudo systemctl stop door-cloud-web
for file in manual_mail.py desk/web.py; do
    install -m 0644 "$work/release/before/access_control/$file" "access_control/$file"
done
sudo systemctl restart door-manual-mail
sudo systemctl start door-cloud-web
```

## 云端增量安装与错误恢复

**不要把 tar 直接解压到服务目录。** 本包同时支持旧云端 `2bdb277`、主线 `7859ff3` 和旧云端误装首版 `84b1a59` 增量包后的恢复。若日志出现 `cannot import name 'MATCH_FAILED_MESSAGE'`，按下列同一流程修复。旧版从 reports 导入 DORM_BUILDINGS，新版从 policy 导入。仅补一个常量仍会留下导入冲突。

打包器通过 Git 三方合并把本 PR 的 Web 改动应用到旧版 web.py，保留旧版导入。服务器检查 state.py、policy.py、reports.py、service.py 的 SHA-256 和将覆盖的文件，自动选择版本。识别失败、文件有未知改动或隔离导入失败时停止，先比对现场，勿强行覆盖。旧版已知临时修复文件 web-cloud-2bdb277.py 也可升级。全程无需更新板端、认证同步、Nginx 或重启 door-mail。

### 1. 开发机打包

使用包含两个历史提交的完整 Git 仓库，在项目根目录运行 PowerShell。使用独立临时工作树，不会切换当前分支。需要 Git、Python 3.12 和 requirements.txt 依赖。示例使用已安装依赖的虚拟环境。

```powershell
$ErrorActionPreference = 'Stop'
$target = 'wyt@你的阿里云主机'
$python = (Resolve-Path .venv/Scripts/python.exe).Path
$tree = Join-Path $env:TEMP ("door-mail-" + [guid]::NewGuid())
git fetch origin codex/manual-cloud-reports
if ($LASTEXITCODE) { throw '拉取失败' }
git worktree add --detach $tree FETCH_HEAD
if ($LASTEXITCODE) { throw '工作树创建失败' }
Push-Location $tree
try {
    & $python -X utf8 deploy/verify_manual_bundle.py
    if ($LASTEXITCODE) { throw '兼容性测试失败' }
    & $python -X utf8 deploy/manual_bundle.py build manual-mail-compatible.tar
    if ($LASTEXITCODE) { throw '打包失败' }
    Get-FileHash manual-mail-compatible.tar
    scp -i "$HOME/.ssh/id_ed25519_server" manual-mail-compatible.tar "${target}:~/manual-mail-compatible.tar"
    if ($LASTEXITCODE) { throw '上传失败' }
    Remove-Item -LiteralPath ./manual-mail-compatible.tar
} finally { Pop-Location }
git worktree remove $tree
ssh -i "$HOME/.ssh/id_ed25519_server" $target
```

验证脚本仅使用临时目录、虚拟数据库和 Mock。包内没有配置、凭据、数据库或板端程序。已有可信兼容包时可直接校验并上传。

### 2. 阿里云预检

以下命令适用于 wyt 账号和仓库提供的 systemd 路径。先比对开发机和服务器的 SHA-256，两端一致再继续。以下各段在同一 Bash 会话执行。

```bash
sha256sum "$HOME/manual-mail-compatible.tar"
```

```bash
set -eu
umask 077
cd /home/wyt/door-mail-service
work=$(mktemp -d "$HOME/manual-mail.XXXXXXXX")
echo "保留工作目录 $work"
mkdir "$work/bundle"
tar -xf "$HOME/manual-mail-compatible.tar" -C "$work/bundle"
.venv/bin/python -B "$work/bundle/manual_bundle.py" stage "$PWD" "$work/release"
.venv/bin/python -B - <<'PY'
from access_control.settings import load_config
web = load_config("config/cloud-admin.toml")
mail = load_config("config/mail-server.toml")
if not mail.email["enabled"] or mail.data_dir != web.data_dir:
    raise SystemExit("请核对邮件开关和数据库路径")
for key in ("weekly_threshold", "monthly_threshold"):
    print(key, web.email[key], mail.email[key])
    if web.email[key] != mail.email[key]:
        raise SystemExit("请先核对两个配置的门槛")
PY
```

记录打印的工作目录。预检仅在该目录生成文件并在隔离副本中验证导入，不调用 SMTP。若门槛不同，核对现行定时策略与云端展示配置，不要为恢复页面擅改定时计划。若网页已故障且源码预检通过，可直接使用第 4 节恢复基础后台。

### 3. 安装和验收

以下操作短暂中断 Web。确认没有手动任务正在执行。若服务名、路径或已有 systemd 配置经过定制，请先核对差异。仅安装 ready 中的六个文件和两项服务配置。

```bash
sudo systemctl stop door-cloud-web
cp -R "$work/release/ready/access_control/." access_control/
.venv/bin/python -B -c 'import access_control.cloud_admin, access_control.manual_mail, access_control.desk.notifications'
sudo install -m 0644 "$work/bundle/deploy/door-manual-mail.service" /etc/systemd/system/
sudo install -Dm 0644 "$work/bundle/deploy/manual-mail-web.conf" /etc/systemd/system/door-cloud-web.service.d/manual-mail.conf
sudo systemctl daemon-reload
sudo systemctl enable door-manual-mail
sudo systemctl restart door-manual-mail
sudo systemctl start door-cloud-web
sleep 3
for unit in door-cloud-web door-manual-mail door-mail; do systemctl is-active "$unit"; done
test -S /run/door-manual-mail/report.sock
```

管理员选择学院后分别打开两种确认页，点击「取消」。检查宿管和辅导员看不到按钮。**不要在生产环境点确认进行测试**，确认会实际发送。若响应超过 25 秒，先用 `sudo journalctl -u door-manual-mail -n 30 --no-pager` 核实结果。启动失败可查看 `sudo journalctl -u door-cloud-web -n 60 --no-pager`。

### 4. 恢复不含手动按钮的原版云端后台

`release/before` 保留原现场，可能包含故障代码。下列恢复使用 `release/rollback` 中与依赖匹配的原版 web.py、dashboard.html、notifications.py，不依赖首次安装时的旧备份。重新登录后把 work 设为第 2 节打印的实际路径。仅适用于上述标准服务名和本功能专用单元。

```bash
set -eu
cd /home/wyt/door-mail-service
test -f "$work/release/rollback/access_control/desk/web.py"
sudo systemctl stop door-cloud-web
if systemctl cat door-manual-mail.service >/dev/null 2>&1; then
    sudo systemctl disable --now door-manual-mail
fi
cp -R "$work/release/rollback/access_control/." access_control/
.venv/bin/python -B -c 'import access_control.cloud_admin'
sudo systemctl start door-cloud-web
sleep 3
systemctl is-active door-cloud-web
systemctl is-active door-mail
```

回滚后保留 Web 对 SMTP 配置的访问限制。未使用的新增文件可留在原位。无需还原数据库或同步数据。
