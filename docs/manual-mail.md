# 按学院手动发送晚归报表

管理员在概览页选择统计日期并点「查看」，再选学院、周报或月报。确认页有效期五分钟。报表使用该日期所在自然周或自然月，查询发送时的同步快照。每位启用的辅导员只收到其原权限与所选学院交集内的达标名单。无名单不发。相同学院、类型和周期处理完成后 60 秒内拒绝重复提交，服务重启会清空该内存记录。

Web 继续以只读方式查询，运行时隐藏 SMTP 配置。手动服务使用现有 wyt 账户和私有 Unix 套接字，不开网络监听端口。它只接受学院、日期、类型和用于核对的阈值，独立决定收件人和正文。手动服务用只读 SQLite，不读取或更新定时发送记录。仅信任该系统账号下的本地进程，勿给不受信任用户该账号的执行权限。

## 增量安装

适用于已运行 main 7859ff3 对应云端代码、目录和服务名与 deploy 模板一致的主机。旧版本或本地定制版本先对比差异。以下命令不打包配置、密钥、数据库或认证同步脚本。

在开发机的项目根目录执行 PowerShell 命令，替换 SSH 目标。

```powershell
$target = 'wyt@你的阿里云主机'
git fetch origin codex/manual-cloud-reports
git archive --format=tar --output=manual-mail.tar FETCH_HEAD access_control/manual_mail.py access_control/desk/notifications.py access_control/desk/web.py access_control/desk/templates/dashboard.html access_control/desk/templates/confirm_report.html access_control/desk/static/confirm-report.js deploy/door-manual-mail.service deploy/manual-mail-web.conf
scp -i "$HOME/.ssh/id_ed25519_server" manual-mail.tar "${target}:~/manual-mail.tar"
ssh -i "$HOME/.ssh/id_ed25519_server" $target
```

如有完整分支检出，可先在独立 Linux 测试目录用安装了 requirements.txt 的 Python 执行 `python -m unittest discover -s tests`。用例采用虚拟数据和 Mock，不需要真实 SMTP 配置。

在服务器使用 Bash。先确认两个配置指向同一数据库且两个门槛一致。检查不输出密码，不会调整定时配置。首次安装时以下备份涵盖三个被替换的文件。

```bash
set -eu
cd /home/wyt/door-mail-service
.venv/bin/python -B - <<'PY'
from access_control.settings import load_config
web = load_config("config/cloud-admin.toml")
mail = load_config("config/mail-server.toml")
assert mail.email["enabled"] and mail.data_dir == web.data_dir
for k in ("weekly_threshold", "monthly_threshold"):
    print(k, web.email[k], mail.email[k])
    assert web.email[k] == mail.email[k]
PY
backup=$(mktemp "$HOME/manual-before.XXXXXX")
tar -cf "$backup" access_control/desk/{web.py,notifications.py,templates/dashboard.html}
echo "$backup"
tar -xf "$HOME/manual-mail.tar"
.venv/bin/python -B -c 'import access_control.manual_mail, access_control.desk.web, access_control.desk.notifications'
sudo install -m 0644 deploy/door-manual-mail.service /etc/systemd/system/
sudo install -Dm 0644 deploy/manual-mail-web.conf /etc/systemd/system/door-cloud-web.service.d/manual-mail.conf
sudo systemctl daemon-reload
sudo systemctl enable --now door-manual-mail
sudo systemctl restart door-cloud-web
systemctl is-active door-manual-mail door-cloud-web door-mail
test -S /run/door-manual-mail/report.sock
```

无需重启 door-mail、修改 Nginx 或更新板端。检查管理员可进入确认页后点「取消」，检查宿管和辅导员没有按钮。生产环境点击确认将实际发送。若 25 秒内未返回，服务可能仍在发送，先执行 `sudo journalctl -u door-manual-mail -n 30 --no-pager` 核对结果再决定是否重试。

首次安装回滚时，将 backup 设为上面打印的完整路径，在服务目录执行以下命令。新增的未引用源码可留在原位。

```bash
sudo systemctl disable --now door-manual-mail
tar -xf "$backup"
sudo mv /etc/systemd/system/door-cloud-web.service.d/manual-mail.conf /etc/systemd/system/door-cloud-web.service.d/manual-mail.conf.disabled
sudo systemctl daemon-reload
sudo systemctl restart door-cloud-web
```
