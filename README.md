# 宿舍晚归门禁系统

这套单门原型运行在 DC-A568B RK3568 的 Ubuntu 20.04 上。已启用的人员刷脸或刷卡后，主板核对身份、自动写入本地记录，再向模型门舵机发出开门动作；宿管在局域网查看登记结果。本轮只使用刷脸、刷卡和舵机，门磁与红外不启用；晚归原因不收集。Arduino Uno R3 通过 USB 接到 RK3568 控制 SG90。RC522 可直接接 RK3568 的 3.3 V 排针，也能通过适当的电平转换接 Uno。

- 晚归时段默认是北京时间 00:00–06:00。系统自动按学号登记，同一人每晚一条。之后再次通行可产生新的流水。常规时段记录通行流水。
- 舵机回位和识别记录分别保存。刷到未知卡或匹配失败不会开门，并记入异常。门磁、红外和晚归原因不在本轮范围。
- 显示器打开门口屏 `/door`，显示识别提示、时间和设备状态。管理入口 `/admin` 用于人员录入、晚归登记、查询、CSV 导出和异常处理；晚归登记列表中会用红色标出本周晚归达到 3 次及以上的学生，可展开查看本周日期。

## 在电脑上演示

使用 Python 3.8–3.12。在项目目录执行：

```bash
bash scripts/install.sh --web-only
.venv/bin/python -m access_control --config config/demo.toml serve --seed-demo
```

打开 [演示台](http://127.0.0.1:8000/demo)。账号为 `demo`，密码为 `Demo-Access-2026`。点「模拟识别」，门打开后点「模拟进入」，再到「晚归登记」和「通行流水」查看结果。也可以试陌生卡、手动推门和模拟外出。演示服务只监听本机，使用独立的模拟数据。

## 在 RK3568 上运行

板上项目目录为 `~/door-access`。`config/board.toml` 是可复制的模板，`config/local.toml` 保存实际设备配置。查找接口可运行 `bash scripts/probe-board.sh`。重新打包部署时，脚本会传输源码及模型并保留板上的设备配置与数据。

```bash
# 在电脑的项目目录运行，可替换为板子当前地址
bash scripts/deploy-to-board.sh ztl@192.168.31.155
```

Ubuntu 20.04 需要 `python3-venv` 才能在线建立带 pip 的虚拟环境。板上已有 `wheelhouse/` 时，部署脚本会用其中的 ARM64 软件包离线安装。首次启动前，在板上创建管理账号并启用服务：

```bash
cd ~/door-access
.venv/bin/python -m access_control --config config/local.toml set-staff admin
systemctl --user enable --now door-access
```

已部署的设备直接打开 [宿管管理](http://192.168.31.155:8000/admin) 或 [门口屏](http://192.168.31.155:8000/door)。Linux 用户服务随用户会话启动。设置开机即启动可在板上运行 `sudo loginctl enable-linger ztl`。在板上桌面启动门口全屏可运行 `bash ~/door-access/scripts/kiosk.sh`，用 Alt+F4 关闭。设备接线、型号、电平和校准顺序见[接线与验收](docs/接线与验收.md)。

在管理页先添加测试人员，再进对应人员详情。

- **人脸**让本人站到摄像头约 60 cm 处，确认同意后点「开始录入」，按提示轻微转头。采集完成后先离开镜头，再回到镜头前测试。只保存 SFace 特征向量，原始画面在推理时使用。
- **RFID**刷一次空白卡，点「填入最近刷到的卡」并保存资料。同一张卡只允许绑定一位人员。更换读卡器时重新核对实际读出的格式。

管理员登录后，在顶部「账号」页维护账号：宿管账号填写负责楼栋（学1–学20楼各建一个）；辅导员账号用教工号作为账号，填写可查看学院、班级和邮箱。也可以继续用命令行创建单一权限的账号：

```bash
.venv/bin/python -m access_control --config config/local.toml set-staff dorm --role manager --scope 学九楼
.venv/bin/python -m access_control --config config/local.toml set-staff adviser --role counselor --scope 计算机师范班
```

登录时先选身份（宿管/辅导员/管理员），再使用对应账号和密码登录。宿管只能看到授权楼栋，辅导员只能看到授权学院和班级范围内（同时设置时取交集），管理员查看全部。账号密码由管理员在「账号」页设置；系统不预置宿管默认密码，20 个宿管账号和辅导员教工号账号由管理员创建。旧的账号单值 `scope` 会在启动时迁移到新的楼栋/学院/班级权限字段。学生资料中的楼栋、班级名称要与账号权限完全一致。人员编辑页的「班级」字段和三位的演示班级「计算机师范班」会自动补齐；已有班级不会被覆盖。

## 晚归邮件提醒

账号管理页填写的「邮箱」是邮件收件地址；辅导员登录仍使用教工号。

在 `config/local.toml` 增加邮件配置并重启服务：

```toml
[email]
enabled = true
smtp_host = "smtp.qq.com"
smtp_port = 465
smtp_username = "your@qq.com"
smtp_password = "邮箱授权码"   # 通常是邮箱服务商的授权码，不是网页登录密码
smtp_security = "ssl"          # ssl | starttls | none
from_address = "your@qq.com"
weekly_day = "sunday"          # monday–sunday；默认周日 20:00
weekly_time = "20:00"
monthly_time = "20:00"         # 每月最后一天 20:00
weekly_threshold = 3
monthly_threshold = 15
```

- 每周日 20:00 给辅导员发送其负责范围本周（周一至周日）晚归达到 3 次及以上的学生名单。
- 每月最后一天 20:00 发送本月（自然月）晚归达到 15 次及以上的名单。
- 只给账号设置了邮箱的辅导员发送；没有达标学生、没有邮箱的账号不发邮件。
- 同一周期同一账号发送一次，发送结果记录在 `notification_log`，服务重启不会重复发送。
- 邮件内容使用账号的学院/班级权限过滤，不会把其他班级名单发给辅导员。

改完配置后重启：

```bash
systemctl --user restart door-access
```

测试 SMTP 可使用以下命令。第一封不会读取学生名单，也不会写入发送记录，适合单独验证邮箱配置：

```bash
.venv/bin/python -m access_control --config config/local.toml send-test-email 480339610@qq.com
```

下面两条会按当前周期发送真实名单，并写入发送记录（同一周期不会重复发）：

```bash
.venv/bin/python -m access_control --config config/local.toml send-notifications --kind weekly
.venv/bin/python -m access_control --config config/local.toml send-notifications --kind monthly
```

## 单独验收门口屏摄像头预览

预览默认关闭。开启后，门口屏复用前一个人脸识别线程采集的画面，与现有识别提示同时显示。画面只保留在内存中，并且仅由板载浏览器通过 `127.0.0.1` 读取。

在板上用独立目录放置待测分支。从该目录的 `config/board.toml` 复制一份 `config/local-preview.toml`，保留模板中关闭的 RFID、舵机、传感器和提示设备，只修改以下配置：

- 顶层 `data_dir = "../.local/preview"`，测试数据与会话密钥写在独立目录。
- `[web]` 的 `host = "127.0.0.1"`、`port = 8001`。
- `[camera]` 的 `enabled = true`、`preview_enabled = true`。把 `device` 填成已验证的摄像头路径。如果复用 `~/door-access/models`，而待测仓库位于 `~/door-access-preview`，填 `models_dir = "../../door-access/models"`。

确认 `ffplay` 已退出、摄像头空闲后，在待测仓库目录运行下列命令。这里复用现有 Python 环境，命令会加载当前目录的待测源码。

```bash
~/door-access/.venv/bin/python -m access_control --config config/local-preview.toml set-staff preview-admin
~/door-access/.venv/bin/python -m access_control --config config/local-preview.toml serve
```

在板载浏览器打开 [测试门口屏](http://127.0.0.1:8001/door) 和 [测试管理页](http://127.0.0.1:8001/admin)。用测试账号录入一名自愿参与的测试人员，验收实时画面和识别提示。测试结束后，在启动测试服务的终端按 Ctrl+C。若现有服务正在使用摄像头，等到约好的空闲时段再验收。

## 四人分工

| 成员 | 负责内容 | 主要文件 |
|---|---|---|
| 王昱彤 | 人脸识别 + 查询导出：YuNet/SFace 识别、人脸录入采集、摄像头与模型验证；晚归登记查询、通行流水、CSV 导出、异常页 | `access_control/identity/face.py`、`models/`、`scripts/fetch-models.py`；`access_control/desk/reports.py`、`registrations/access/anomalies` 模板 |
| 陈宝如 | 刷卡 + Uno 通信 + 测试验收：RC522 读卡、Uno 固件、串口协议、卡绑定页「填入最近刷到的卡」；`tests/`；补写缺失的《接线与验收》 | `access_control/identity/rc522.py`、`rfid.py`、`serial_bridge.py`、`firmware/`、`tests/test_system.py` |
| 郭亚楠 | 开门执行闭环 + 部署：指令状态机（claim/finish/过期/重启恢复）、舵机驱动与校准、LED/蜂鸣器提示、门口屏 `/door`、部署脚本 | `access_control/actuator/`、`access_control/desk/service.py` 中 claim 到 finish 段、`door.html`、`scripts/` |
| 赵雨洁 | 身份库 + 自动登记 + 总装：数据库与表结构、人员与账号权限、识别后自动登记、登录与 CSRF、Runtime 与命令行入口、配置加载 | `access_control/desk/database.py`、`people.py`、`policy.py`、`schema.sql`、`service.identify`、`desk/web.py` 登录与人员路由、`runtime.py`、`__main__.py`、`settings.py` |

接口、联调和配置归属见[四人协作](docs/四人协作.md)。门磁、红外代码保留为后续扩展，本轮不启用。

## 运行与数据

- 数据库和网页会话密钥在 `.local/board/`，演示数据在 `.local/demo/`。分享代码时排除 `.local/` 和 `config/local.toml`。
- 原型在可信局域网使用。识别仅使用本组自愿测试人员。YuNet + SFace 提供人脸匹配，当前版本没有活体检测。RFID 分支读取卡的 UID，适合模型验证。
- 在任一运行环境执行 `.venv/bin/python -m unittest discover -s tests -v`。验证模型输入输出使用 `.venv/bin/python -m access_control --config config/board.toml model-check`。

模型来自 OpenCV Zoo，文件名、散列值和下载逻辑在 `scripts/fetch-models.py`，许可证在 `models/`。[OpenCV YuNet + SFace 文档](https://legacy-docs.opencv.org/4.x/d0/dd4/tutorial_dnn_face.html)

## 云端独立管理后台

已部署邮件同步归档见 [邮件服务部署归档](docs/邮件服务部署归档.md)。云端只读管理后台的账号初始化、SSH 隧道、HTTPS、部署和回滚见 [云端管理后台部署与验收](docs/云端管理后台部署与验收.md)。
