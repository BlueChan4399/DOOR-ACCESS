# 宿舍晚归门禁系统

这套单门原型运行在 DC-A568B RK3568 的 Ubuntu 20.04 上。已启用的人员刷卡或扫脸后，主板核对身份、写入本地记录，再向模型门舵机发出开门动作。门磁确认开关门，两对红外核销进入，宿管在局域网查看登记和通行结果。Arduino Uno R3 通过 USB 接到 RK3568 控制 SG90。RC522 可直接接 RK3568 的 3.3 V 排针，也能通过适当的电平转换接 Uno。

- 晚归时段默认是北京时间 00:00–06:00。系统自动按学号登记，同一人每晚一条。之后再次通行可产生新的流水。常规时段记录通行流水。
- 舵机回位、门磁确认和红外核销分别记录。刷到未知卡或匹配失败不会开门。晚归时段的外出由红外记录。
- 显示器打开门口屏 `/door`，显示识别提示、时间和门状态。管理入口 `/admin` 用于人员录入、晚归登记、查询、CSV 导出和异常处理。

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

管理员可增加宿管和辅导员账号。把下列楼栋、学院名称填成「人员」页面录入的值：

```bash
.venv/bin/python -m access_control --config config/local.toml set-staff dorm --role manager --scope 模型楼
.venv/bin/python -m access_control --config config/local.toml set-staff adviser --role counselor --scope 科创实践
```

## 单独验收门口屏摄像头预览

预览默认关闭。开启后，门口屏复用人脸识别线程采集的画面，与现有识别提示同时显示。画面只保留在内存中，并且仅由板载浏览器通过 `127.0.0.1` 读取。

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

| 成员 | 模块 | 主要文件 |
|---|---|---|
| 陈宝如 | 身份识别 | `access_control/identity/`、`firmware/uno_rc522_servo/` |
| 郭亚楠 | 门磁与通行检测 | `access_control/sensors/` |
| 王昱彤 | 舵机控制与门口电气提示 | `access_control/actuator/` |
| 赵雨洁 | 自动登记、数据库和宿管网页 | `access_control/desk/` |

接口、联调和配置归属见[四人协作](docs/四人协作.md)。

## 运行与数据

- 数据库和网页会话密钥在 `.local/board/`，演示数据在 `.local/demo/`。分享代码时排除 `.local/` 和 `config/local.toml`。
- 原型在可信局域网使用。识别仅使用本组自愿测试人员。YuNet + SFace 提供人脸匹配，当前版本没有活体检测。RFID 分支读取卡的 UID，适合模型验证。
- 在任一运行环境执行 `.venv/bin/python -m unittest discover -s tests -v`。验证模型输入输出使用 `.venv/bin/python -m access_control --config config/board.toml model-check`。

模型来自 OpenCV Zoo，文件名、散列值和下载逻辑在 `scripts/fetch-models.py`，许可证在 `models/`。[OpenCV YuNet + SFace 文档](https://legacy-docs.opencv.org/4.x/d0/dd4/tutorial_dnn_face.html)
