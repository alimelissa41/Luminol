# Luminol DevLink — USB-C PTP 零拔卡热加载与实时调试手册

> **定位**：无需拔插 SD 卡、无需重刷 NAND，直接通过原厂 **USB-C `PC (Tether)` (`04DA:2382`)** PTP 通道实现 `.s5p` 插件毫秒级热加载/热重载/热卸载、SD 卡不限大小文件双向流式传输、实时 OSD 截屏、安全只读 DRAM 审计、线程安全 UI 遥控与持久环形日志追踪。  
> **适用对象**：Luminol 插件开发者、实机逆向/内存审计工程师、UI 自动化验证人员。  
> **核心源码**：[`sdk/include/s5_devlink.h`](../sdk/include/s5_devlink.h)、[`sdk/src/s5_devlink.c`](../sdk/src/s5_devlink.c)、[`tools/s5_dev.py`](../tools/s5_dev.py)、[`tools/test_devlink_qemu.py`](../tools/test_devlink_qemu.py)。

---

## 1. 硬件架构与内存布局

DevLink 完全运行在 SD 卡 Stage-2 核心运行时 `A:\S5_DK.BIN` 内部，**NAND 0 字节改动**，且与官方原厂联机软件（LUMIX Tether）100% 兼容：

| 组件 / 区域 | 地址 / 位置 | 说明 |
| :--- | :--- | :--- |
| **USB PTP 拦截点** | `0x07F6943E`（`09_postboot5.bin`） | 单条 4 字节 Thumb-2 `BL 0x07F81578`（原码 `0xF89BF018`）动态 Hook；所有非 `0x9D01..0x9D0C` 操作码原封不动透传给原厂 `0x07F81578` |
| **256 KiB 暂存区** | `0x071C0000..0x071FFFFF` | 由原 768 KiB `plugin_arena_1` 尾部独立划出的专用 `devlink_stage`（详见 [`registry/s5_v29.json`](../registry/s5_v29.json)），剩余 3 段插件竞技场合计 `1,012 KiB` RWX |
| **自愈与线程安全心跳** | `0x06475E62`（`uiTSK`） | 挂载在原生 `uiTSK` 主循环 `BL 0x06832C1C`（约 100 Hz，即使菜单空闲零按键也会持续运行）：① 定期自愈异步 DMA 加载的 `09_postboot5.bin` Hook；② 在原生 `uiTSK` 线程内以 `<= 10 ms` 延迟安全消费 `KEY_INJECT`；③ 驱动实机 1 ms `SYSTIM`（`0x08AB6394`）Toast 自动消失 |
| **持久环形日志** | `0x07202040`（`4 KiB`, `"S5LG"`） | 位于热重启保留区，记录热加载/卸载/自愈事件，可通过 `s5_dev.py log --follow` 实时追踪 |
| **实时 OSD 显存** | `0x0DA0A800` (FB0) / `0x0DD0A800` (FB1) | 物理步幅 **`1024 px`（`4096 B/行`）**，可见背屏区域为左上角 **`960×640`**，像素字节序为小端 **`[A, B, G, R]`**（32-bit 字 `0xRRGGBBAA`） |

---

## 2. 环境准备（相机端 & 宿主机）

### 2.1 相机端设置

1. 机身已安装 DevKit Base 底座且 SD 卡根目录部署最新 `A:\S5_DK.BIN`。
2. 打开相机设置菜单：**设置（扳手图标）→ USB → USB 模式 → 选择 `PC (Tether)`**。
3. 使用 USB-C 数据线连接相机与电脑；开机后等待 `09_postboot5.bin` 加载完成（约 1～2 秒），DevLink 会通过 `uiTSK` 心跳自动挂载 Hook（无需手动按任何按键）。

### 2.2 宿主机 Python 依赖

```bash
pip install -r requirements.txt
# 或单独安装 DevLink 所需的两项依赖：
pip install pyusb Pillow
```

- **Linux**：需确保系统已安装 `libusb-1.0`（Debian/Ubuntu：`sudo apt install libusb-1.0-0`）。
- **macOS**：`brew install libusb`。系统的 `ptpcamerad`（图像捕捉）会抢占相机 PTP 接口并自动重启，`s5_dev.py` 遇到 `Access denied` 时会自动结束它并重试。
- **Windows**：如原生驱动未暴露 libusb 接口，可使用 Zadig 为 `04DA:2382` 安装 `WinUSB` 驱动。

### 2.3 Linux 免 `sudo` 配置（udev 规则 & 避免 gvfs 抢占）

默认情况下 Linux 桌面环境的 `gvfs-gphoto2` 可能会自动占用相机 PTP 接口，且非 root 用户无权直接访问 `04DA:2382`。推荐一次性配置如下规则：

```bash
# 1. 创建 udev 规则，赋予 plugdev / 当前会话读写权限
sudo tee /etc/udev/rules.d/99-lumix-s5.rules <<'EOF'
# Panasonic LUMIX DC-S5 USB-C PTP PC (Tether)
SUBSYSTEM=="usb", ATTR{idVendor}=="04da", ATTR{idProduct}=="2382", MODE="0660", GROUP="plugdev", TAG+="uaccess"
EOF

sudo udevadm control --reload-rules
sudo udevadm trigger

# 2. 若桌面环境（GNOME/XFCE 等）自动挂载了相机，先卸载 gvfs 占用：
gio mount -u gphoto2://* 2>/dev/null || true
```

重新插拔 USB-C 后即可直接免 `sudo` 运行 `python3 tools/s5_dev.py ping`。

---

## 3. `tools/s5_dev.py` 命令速查表

所有命令均支持全局参数：`--pid <hex>`（覆盖默认 `0x2382`）、`--timeout <ms>`（默认 `10000`）、`--no-session`（跳过 `OpenSession`）。

### 3.1 连通性与运行状态检查

```bash
# 探测 DevLink 状态、ABI 版本、插件数、活跃 Hook 数、竞技场余量与显存基址
python3 tools/s5_dev.py ping

# 打印完整插件台账（Slot / 文件名 / 状态 / 加载基址 / Payload / BSS / CRC32 / init_rc）
python3 tools/s5_dev.py ledger
```

### 3.2 插件编译、热加载、热重载与热卸载（零拔卡核心工作流）

```bash
# 直接传入 plugins/<name>.c：自动调用 build_devkit.py --mod-only 编译并热推送到相机 RAM
python3 tools/s5_dev.py push plugins/v_patch.c

# 推送已编译好的 .s5p，并同时持久化写入 A:\MODS\<name>（下次冷开机仍生效）
python3 tools/s5_dev.py push out/mods/v_patch.s5p --persist

# 重复执行 push 同名插件 = 原地热重载：
#   1. 先校验新 .s5p 头部与 CRC32（损坏包直接拒收，绝不破坏当前在运行的旧版本）
#   2. 干净卸载旧版（回收全部旧插件 Hook、UI 条目与槽位内存）
#   3. 复用原 load_base（0 字节竞技场泄漏）加载新版并触发 s5_plugin_init()

# 干净热卸载插件（自动摘除该插件全部 Hook、恢复原厂指令字节、注销 UI 并回收尾段内存）
python3 tools/s5_dev.py unload v_patch.s5p
```

> **提示**：
> - 单个 `.s5p` 热加载包上限为 `256 KiB - 32 B`（`262,112 B`），`s5_dev.py push` 会在发送前做本地预检。
> - 若指定 `--persist` 但 SD 卡写入失败（例如未插卡或非 FAT32 8.3 文件名），`s5_dev.py push` 会明确报错并以**非零退出码**返回，避免误判已持久化。

### 3.3 SD 卡不限大小文件双向流式传输（`put` / `get`）

```bash
# 上传任意大小文件到相机 SD 卡（自动按 240 KiB 分块流式写入，自动创建缺失的父目录！）
python3 tools/s5_dev.py put out/01.S5B "A:\BG\01.S5B"
python3 tools/s5_dev.py put focus_48k.wav "A:\SFX\01.WAV"
python3 tools/s5_dev.py put out/S5_DK.BIN "A:\S5_DK.BIN"

# 从相机 SD 卡下载任意大小文件（内部基于 FS_SEEK 分块流式读取，无 256 KiB 上限）
python3 tools/s5_dev.py get "A:\S5_DK.LOG" ./s5_dk.log
python3 tools/s5_dev.py get "A:\BG\01.S5B" ./verify_01.s5b
```

> **FAT32 8.3 铁律**：松下 V2.9 固件在 `<= 32 GB` FAT32 卡上强制执行严格 ASCII 8.3 文件名校验（主名 `<= 8`、扩展名 `<= 3`），否则底层 `FS_OPEN` 返回 `0xA402`。目录名与文件名均须遵守 8.3 规范。

### 3.4 实时 OSD 截屏、UI 遥控、日志追踪与 DRAM 审计

```bash
# 抓取实时 960x640 OSD 显存并解码为 PNG（自动按 1024 步幅与 ABGR 像素序还原 + 裁剪 960x640）
python3 tools/s5_dev.py screen osd_fb0.png
python3 tools/s5_dev.py screen osd_fb1.png --fb 1

# 线程安全注入 UI 遥控按键（通过 uiTSK 100 Hz 心跳在 <=10 ms 内安全执行）
# 支持：open / close / up / down / left / right / center(ok) / set / back(qmenu) / play / disp / dial_l / dial_r
python3 tools/s5_dev.py key open
python3 tools/s5_dev.py key down
python3 tools/s5_dev.py key close

# 远程按原厂实体键（0x9D0C PHYS_KEY，需新版 S5_DK.BIN）：支持 name[:hold_ms] 或 bank:mask[:hold_ms]
# 涵盖：menu/set/center up down left right back/delete play disp q fn1..fn5 iso wb ev/expose
#       half shutter afon rec/movie lvf cdial_l/r fdial_l/r rdial_l/r joy joy_l/r/u/d wifi lens_fn zoom_w/t
python3 tools/s5_dev.py press menu down down set
python3 tools/s5_dev.py press shutter:300 --wait-idle
python3 tools/s5_dev.py press fdial_r fdial_r fdial_l --no-wait --wait-idle
python3 tools/s5_dev.py press --pending        # 查询队列待处理数
python3 tools/s5_dev.py press --flush          # 安全中止并释放当前按住的实体键

# 读取 4 KiB 持久环形日志或 SD 诊断日志（--src ring|dk|ui|cave）
python3 tools/s5_dev.py log --src ring
python3 tools/s5_dev.py log --follow        # 持续实时追踪环形日志
python3 tools/s5_dev.py log --src ui

# 只读安全 DRAM 审计（支持 0xFF 尾洞空置率审计或导出原始二进制）
python3 tools/s5_dev.py mem 0x079FC000 0x4EB000 --audit-ff
python3 tools/s5_dev.py mem 0x08AB6394 0x10
python3 tools/s5_dev.py mem 0x07100000 0x10000 --out core_dump.bin
```

### 3.5 照片 AF-C 连拍的候选框采集与离线回放

针对初代 DC-S5 V2.90，主机工具可记录固件用于坐标命中测试的三个矩形，在电脑上尝试跟随同一个移动矩形。矩形对应人脸、人体还是其他区域，需与原厂取景框实测核对。回放输出供研究者对照，镜头继续由原厂 AF 控制。 [Issue #72](https://github.com/LumiMod/Luminol/issues/72)

**先在电脑上运行合成示例。** 从仓库根目录执行，回放只需 Python 标准库。

```bash
python tools/af_box_replay.py tests/fixtures/af_box_crossing.jsonl --strategy all
python tools/af_box_replay.py tests/fixtures/af_box_crossing.jsonl --score
```

示例中目标移动并换槽。默认 IoU 策略在第 150 和 200 毫秒分别建议槽 2 和槽 1。第 250 毫秒两框相交，IoU 策略从这时起在当前半按中保持弃权。这个例子演示了几何规则的行为。两个人在相邻采样之间互换位置、矩形恰好接续时，仅凭这组数据仍可能认错人。

**采集实机记录。** 在已具备第 2 节 DevLink 环境的 DC-S5 V2.90 测试机上，使用 `PC (Tether)` 连接。先核对机型和固件版本，USB PID 仅用于选择接口。采集在同一会话中每次读取固定的 60 字节，将结果写入一个新的本地文件。先对照连接空闲和连接采集两种状态下的实际连拍速度。

```bash
python tools/s5_dev.py af-boxes af-run.jsonl --count 100 --interval-ms 50 --include-unknown-bytes
python tools/af_box_replay.py af-run.jsonl
```

每行的 `t_ms`、`end_ms` 是相对于采集开始的主机读请求起止时间。成功时记录三个槽位的原始 `flag` 和四个坐标，短读或传输错误记作 `boxes: null` 并附原因。一次 USB 读取与一次曝光的对应关系、三个槽位是否同帧更新，都需要实机核对。

`--include-unknown-bytes` 会为每个槽位增加 `unknown_bytes`，依次保存该槽位偏移 16、18、19 的原始字节。它们的含义待实测，回放按坐标和 `flag` 工作。采集中可按 Ctrl+C，工具会保留已写好的记录、报告有效样本数，并以退出码 130 结束。

可将终端的 `Capture start` 提示、机背和按键动作拍进同一段录像作为粗略同步。边界误差内的读数保留为未知。在数据副本上标注 `phase`（`idle`、`half`、`burst`），阶段沿用至下一次标注。也可在原始文件上指定已核实的单次半按窗口。比如 `--half-press 500 1300` 表示 `[500, 1300)` 毫秒。读取可以从 500 毫秒开始，但必须在 1300 毫秒前结束，因为 1300 毫秒是下一阶段的起点。全按和空闲阶段输出空建议。未标阶段的 `observe` 输出只用于探索。

**选框条件。** 默认 `--strategy iou` 延续原有规则。初次捕获要求只有一个候选，之后关联位置。唯一候选与上一框的交并比至少为 `--min-iou`（默认 0.4，取值大于 0 且不超过 1），坐标至少变化一次，且一致观测跨越 80 毫秒。两个框都与上一框重叠，或新框与其他候选相交时，IoU 策略弃权。已经确认的目标失去后，余下的半按阶段保持弃权。

`--strategy direction` 用连续观测的中心点估计移动方向和速度。已确认的目标快速移动或短暂消失时，它可以根据外推位置和方向重新关联一个可信的新观测。几个框同时符合条件或目标框与其他候选相交时保持弃权。`--strategy single_candidate` 在恰好只有一个候选时报告该候选。`--strategy all` 在每行的 `decisions` 中输出三个策略各自的槽位和原因。选一个策略时，`slot` 与 `reason` 仍在每行顶层。

暂以原始 `flag` 的 1 和 2 作为候选，二者权重相同。全按和空闲阶段、人工接管、断读、未知标志、不合法的框以及读窗或连续观测间隔超过 200 毫秒时，所有策略都弃权。确认时间和读窗上限分别由 `--confirm-ms` 和 `--max-gap-ms` 设置。真实静止的人与停止更新的记录可能产生相同坐标。

**比较选框策略。** 在副本中，给能与录像可靠对齐的半按样本逐行添加 `target_slot`。填 0、1 或 2 表示预先指定的目标对应的槽位，填 `null` 表示确认候选中没有该目标。无法判断时省略该字段。`--score` 在同一组可靠标注上输出三种策略的选对、选错、有目标但弃权和无目标时弃权次数。评分只用半按阶段，跳过人工接管、断读和超过时间上限的样本。新的 `strategies` 字段包含每种策略的完整结果。顶层 `tracker` 与 `single_candidate` 保留原有四项统计。

`id_switches` 按选错身份的事件计数，正确跟随同一目标换槽时计数不变。`recovery_ms` 列出目标曾被选对、弃权后再次选对所经过的时间，单位为毫秒，使用第一次弃权和恢复时各自的主机读起点。`recovery_bounds_ms` 给出由两次读窗导出的耗时下、上界。`recovery_censored` 记录到可靠标注中断或当前阶段结束时仍未观察到恢复的事件。按连拍串比较，并在成片上另算首张、后续合焦率和每秒清晰张数。USB 读窗位于主机时钟上，每张照片的曝光区间需要单独对齐。

**对齐成片和计算 2×2 结果。** 准备两张 UTF-8 CSV。试次表每次全按一行，拍到零张时填 `frame_count=0`。同一试次的照片从 1 连续编号，每张保留一行盲评。

```csv
trial_id,drive_mode,selection_mode,hold_ms,frame_count,trace,t0_ms,sync_tol_ms
h01,H,auto,2000,3,af-run.jsonl,530,80
m01,M,preselect,2000,0,,,
```

```csv
trial_id,frame_idx,sharp_label,offset_ms,offset_tol_ms,filename
h01,1,清,0,,P1000001.JPG
h01,2,失,200,10,P1000002.JPG
h01,3,？,,,P1000003.JPG
```

```bash
python tools/af_burst_align.py trials.csv photos.csv
```

`drive_mode` 填 `H` 或 `M`，`selection_mode` 填 `auto` 或 `preselect`。`hold_ms` 是实测从全按到松手的时长。`trace` 的相对路径以试次表所在目录为基准。`t0_ms` 是原始采集时钟上的首张**曝光估计**，`sync_tol_ms` 是同步误差半径。只有快门触发时间时，应把触发到曝光的延迟计入估计和误差。后续照片的 `offset_ms` 填相对首张曝光的时间差。如用导出的 EXIF 计算时间差，可把时间戳精度对应的不确定性记作 `offset_tol_ms`，与同步误差相加。首张偏移默认为 0，后续偏移未知时留空。三项配对字段全部留空时仍可统计盲评。文件名和盲评表里的偏移误差可以省略。英文盲评标签可填 `sharp`、`miss` 或 `unknown`。

报告保留每张照片的闭区间曝光估计，并列出附近的 USB 采样证据。只有完整落在曝光窗口内的有效读数可用于判断。跨界读窗、失读和超出采样范围会降低可信度。没有标签的读数仍可报告候选有无。在原始 JSONL 的副本上，可用 `target_slot` 标注目标对应的槽，用 `selected_slot` 标注经原厂界面核实的相机所选槽。明确没有对应槽时填 `null`，无法判断时省略字段。只有标注足够时才报告是否选中目标或是否观察到跳人。匹配给出疑似原因供复核，曝光之间的状态仍可能变化。

报告按试次、四组实验条件和全体汇总。首张清晰率以全部全按试次为分母，零张和首张不可判单列。第二张起的清晰率只以可判的后续照片为分母。每秒清晰张数用确认清晰的总张数除以全部全按时长，包括零张试次。比率没有对应分母时输出 `null`。

### 单人纵向追焦与停步、转身测试

使用同一个 `af_burst_align.py` 命令，在试次表增加 `lens`、`aperture` 和 `motion` 三列。添加 `af_config` 可区分不同的优先级和运动预测设置。纯照片盲评可以省略 USB 轨迹及曝光时间列。旧 CSV 仍输出原来的四组分析。

```csv
trial_id,drive_mode,selection_mode,hold_ms,frame_count,lens,aperture,motion,af_config
h01,H,preselect,2000,3,Meike 85 Pro,1.8,approach,FOCUS/default
m01,M,preselect,2000,0,Meike 85 Pro,1.8,approach,FOCUS/default
```

```csv
trial_id,frame_idx,sharp_label,motion_phase,miss_reason,filename
h01,1,sharp,,,P1000001.JPG
h01,2,miss,,back,P1000002.JPG
h01,3,miss,,motion_blur,P1000003.JPG
```

- `motion` 支持 `static`（静止）、`approach`（走近）、`recede`（走远）、`stop`（突然停步）、`turn`（原地转身）。`stop` 组逐张标注 `approach`、`recede` 或 `post_stop`。转身时，`eye_hidden` 表示近眼不可见，清晰度填 `unknown`。眼睛重新可见后的连续照片标为 `eye_returned`。无法确认动作阶段可填 `unknown`。
- 只在 `sharp_label=miss` 时填写 `miss_reason`。用 `front` 或 `back` 记录实际清晰平面在近眼前方或后方，`motion_blur` 记录拖影，`other` 记录其他已知原因，`unknown` 或留空表示看不出来。开启盲评时先标清晰度和偏焦方向，再查阅对焦框及设置。
- 建议 85mm 与 35mm 分开测试，H/M 交替，每串约两秒，固定路线、光圈、短快门和光线，先关闭闪光。每种动作和档位先各拍五串。保留没有拍到照片的试次，再用独立一批拍摄复查。
- 报告的 `depth.groups` 按镜头、光圈、H/M、选人方式、AF 设置和动作分组。对照 `metrics.sharp_per_second`、实际张数、`longest_focus_miss_run`（连续可确认偏焦）和 `phases` 内的偏焦方向及涉及的试次数。走近时焦点落后、走远时焦点落前，与滞后假设一致。有选中目标的可靠框记录时，报告另列确认选中的张数。每串的 `depth.metrics.recovery` 记录首次停步后或眼睛返回后，直到第一张清楚之前的已判失败和不可判张数。

#### 可选的离线位置回放

有按镜头校准且已同步的记录时，可以在试次表增加 `depth_trace`、`t0_ms`、`sync_tol_ms` 三列，照片时间沿用 `offset_ms` 和 `offset_tol_ms`。位置文件为 JSONL，相对路径从试次表目录计算。每行给出统一时钟下的 `t_ms`、实际 `lens_pos`、可信的 `target_pos` 和同一连续目标的 `track_id`。两种位置使用同一支镜头的同一位置坐标。目标位置未知时填 `null`，跟踪丢失重获后使用不同的 `track_id`。这里读取的是整理好的位置记录，DevLink 人脸框日志和 DFD 原始分档不能直接作为目标位置输入。

```json
{"t_ms":120,"lens_pos":845,"target_pos":855,"track_id":"subject-1"}
{"t_ms":140,"lens_pos":852,"target_pos":864,"track_id":"subject-1"}
{"t_ms":160,"lens_pos":860,"target_pos":873,"track_id":"subject-1"}
```

```bash
python -X utf8 tools/af_burst_align.py trials.csv photos.csv --depth-lead-ms 40 --max-sample-gap-ms 50 > report.json
```

`--depth-lead-ms` 是离线试验参数，上例 40 ms 仅用于演示。预测使用截至曝光最早估计时刻之前指定提前量的最近三条记录，并与保持最后一个目标位置作比较。报告逐张记下参考范围、所用样本和 `better`、`worse`、`ambiguous` 等回放结果。曝光时间窗口过宽、参考测量未夹住曝光窗口、样本间隔太长、目标无效或跟踪切换时，不评分。默认最大时间窗口和采样间隔都是 50 ms。

回放评估的是轨迹外推相对于保持最后读数的误差，原厂 H 档和镜头实际合焦表现仍由盲评成片判断。选择提前量后，用新的拍摄批次复核，尤其要看停止和折返后的表现。此分析在电脑上运行，镜头控制和固件独立于这份报告。

---

## 4. USB PTP 厂商协议规范（`0x9D01..0x9D0C`）

所有 DevLink 指令均位于非冲突的厂商操作码段 `0x9D01..0x9D0C`（避开标准 PTP `0x10xx` 与松下原厂 `0x91xx..0x98xx`）：

| Opcode | 名称 | 数据方向 | 命令参数 (`p0..p2`) | 载荷 / 响应参数 |
| :--- | :--- | :--- | :--- | :--- |
| `0x9D01` | `PING` | Data-IN | 无 | 64 B `S5DevLinkInfo`（魔数 `"DLNK"`、ABI、插件/Hook/竞技场统计、FB0 信息） |
| `0x9D02` | `LEDGER` | Data-IN | 无 | 完整 `S5PluginLedger` 台账结构体 |
| `0x9D03` | `LOG_READ` | Data-IN | `p0`: `0`=Ring, `1`=`S5_DK.LOG`, `2`=`S5_UI.LOG`, `3`=`CAVE.LOG` | 日志字节；响应 `p0=len`, (`p1=seq` 仅 Ring) |
| `0x9D04` | `MEM_READ` | Data-IN | `p0=addr`, `p1=len` (`<= 256 KiB`) | 原始 DRAM 字节；仅放行 `0x06280000..0x0FFFFFFF` 与 `0x86280000..0x8FFFFFFF` |
| `0x9D05` | `PUSH_PLUGIN` | Data-OUT | `p0=flags` (bit0=persist), `p1=total_len` | `[name[32] \| s5p_bytes]`；响应 `p0=status, p1=load_base, p2=slot, p3=init_rc, p4=persisted` |
| `0x9D06` | `UNLOAD_PLUGIN` | Data-OUT | 无 | `[name[32]]`；响应 `p0=0(OK)/1(ERR)` |
| `0x9D07` | `KEY_INJECT` | 无数据 | `p0=S5_UI_KEY_*` (`0x100`=open, `0x101`=close) | 写入原子队列，由 `uiTSK` 心跳安全消费 |
| `0x9D08` | `SCREEN_GRAB` | Data-IN | `p0=byte_off`, `p1=len`, `p2=fb_idx(0/1)` | OSD 显存分块，总长度 `1024 * 640 * 4 = 2,621,440 B` |
| `0x9D09` | `FILE_WRITE` | Data-OUT | `p0=chunk_len`, `p1=stream_flags` | `p1=0` 兼容单次写入；流式标志：`1=OPEN`, `2=CONT`, `4=CLOSE`, `8=MKDIR`。`OPEN` 块载荷为 `[path[64] \| data]`，`CONT`/`CLOSE` 块为 `[data]`；响应 `p0=err, p1=written` |
| `0x9D0A` | `SET_PATH` | Data-OUT | 无 | `[path[64]]`，为后续 `FILE_READ` 设定目标 SD 路径 |
| `0x9D0B` | `FILE_READ` | Data-IN | `p0=offset`, `p1=len` (`<= 256 KiB`) | 基于 `FS_SEEK(fd, offset, 0)` 分块读取；响应 `p0=got_bytes, p1=eof(0/1)` |
| `0x9D0C` | `PHYS_KEY` | 无数据 | `p0=bank(0..2)`, `p1=mask`, `p2=hold_ms`（或控制帧 `p0=0xFF, p1=0, p2=0/1` 查询/安全中止） | 写入 16 项无锁 SPSC 队列，由 `uiTSK` 心跳按实机 1 ms `SYSTIM` 精确计时（20 ms 最小步进、60 ms 按键间隔），基于锁存包 `0x08CA967C` 调用原厂 `0x06642D22(0, pkt)`（拨轮位附带硬件有符号 `int8_t` 步数 `+1/-1`）；响应 `p0=待处理数`；队列满返回 `0x2019` (`DeviceBusy`)，参数非法返回 `0x201D` |

常用 PTP 响应码：`0x2001` (`OK`)、`0x2002` (`GeneralError`)、`0x2005` (`OperationNotSupported`)、`0x2009` (`InvalidObjectHandle / NotFound`)、`0x200C` (`StoreFull / StagingOverflow`)、`0x2019` (`DeviceBusy`)、`0x201D` (`InvalidParameter`)。

---

## 5. 安全红线与验证体系

1. **零 MMIO 越界**：`MEM_READ` 严格白名单校验安全 DRAM 范围，拒绝 `0x70000000..0x7FFFFFFF` MMIO、异常向量与回绕地址（返回 `0x201D`）。
2. **禁止写入固件升级包**：`FILE_WRITE` 与 `PUSH_PLUGIN --persist` 强制校验路径必须以 `A:\` 或 `B:\` 开头，拦截 `..` 路径穿越与 `/` 斜杠，且大小写无关拒绝一切 `*.UPD`（如 `MC801E.UPD`）写入。
3. **热重载原子保护**：`PUSH_PLUGIN` 在卸载旧版插件**之前**先校验新包的 `"S5P1"` 头部与 IEEE CRC32，坏包直接返回 `ERR_CRC(3)`，旧插件零受损。
4. **线程安全**：USB PTP 任务绝不直接操作 UI 状态机或调用 `commit_ui()`；按键注入仅通过原子槽投递，由原生 `uiTSK` 心跳在 10 ms 内安全消费。
5. **自动验证门禁**：
   - **Tier 1 主机单测**：`tests/host_mock_test.c`（随 `build_devkit.py` 强制执行），覆盖 Hook 归属隔离、流式多分块 `FILE_WRITE`/`FILE_READ`、MMIO/UPD 防火墙与 `SCREEN_GRAB` 全步幅校验。
   - **Tier 2 Cortex-A7 QEMU 端到端**：`python3 tools/run_qemu_suite.py --tier l2`（包含 [`tools/test_devlink_qemu.py`](../tools/test_devlink_qemu.py)），在真实编译的 ARMv7 Thumb-2 `S5_DK.BIN` 上验证 `09_postboot5` 自愈 Hook、3 分块热加载/热重载/热卸载 `v_patch.s5p`、心跳线程安全 `KEY_INJECT`、`> 256 KiB` 流式 SD 读写、`1024×640×4` `SCREEN_GRAB` 及 `core_shutdown()` 100% 原厂还原。
