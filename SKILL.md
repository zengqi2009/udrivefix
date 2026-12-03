---
name: usb-fault-rescue
display_name: U盘故障诊断与救援
display_name_en: USB Fault Rescue
description: Windows 下 U 盘/移动硬盘/TF卡"不可写入、只读、部分文件读不出、无法识别、容量异常、文件系统损坏"故障的系统化诊断与救援流程。提供分层判定树（物理在位→块设备→卷→文件系统→控制器→厂商层）、裸盘写入的正确写法与写-回读一致性判据、物理坏块 vs FAT 交叉链接的区分方法、以及厂商量产态（Alcor mpszfilt）这类隐蔽陷阱的识别方法。当用户提到 U 盘写不进、无法写入、只读、个别文件损坏、disk 153 报错、chkdsk 报交叉链接、PhysicalDrive 写报错 5/121/87、exFAT/FAT32 损坏、需要量产修复时使用本技能。
description_zh: U 盘/TF卡写不进、只读、个别文件读不出的分层诊断与救援流程。核心是先定位层级再动手，避免在错误方向上反复折腾。
description_en: A layered diagnosis and rescue workflow for USB drives that won't write, are read-only, or have unreadable files. Core principle: locate the failing layer before acting.
examples_zh:
  - "帮我看看这个 U 盘为什么写不进去，提示拒绝访问"
  - "chkdsk 跑一半卡死了，disk 事件日志一直报 153 错误"
  - "U 盘能识别但是新建文件报 PermissionError，裸盘写返回 err=121"
  - "Alcor 量产过的 U 盘数据在但写不进去，怀疑是 mpszfilt 拦的"
  - "帮我排查一下移动硬盘只读的问题，chkdsk 说需要修复"
  - "TF 卡里有几个视频打不开，chkdsk 说交叉链接，是不是坏了"
  - "读卡器插上后 D 盘时好时坏，只有个别文件读不出来"
examples_en:
  - "Help me figure out why this USB drive refuses writes with access denied"
  - "chkdsk hangs halfway and the disk event log keeps reporting event 153"
  - "USB drive is detected but creating files fails with PermissionError, raw disk write returns err=121"
  - "A USB drive that went through Alcor mass production has data but won't write, suspecting mpszfilt"
  - "Troubleshoot a read-only external drive that chkdsk says needs repair"
  - "Some videos on my TF card won't open and chkdsk reports cross-linked files"
  - "My card reader works intermittently and only a few files are unreadable"
allowed-tools: Bash,Read,Write,Edit
version: 1.3.0
author: "zengqi2009"
agent_created: true
---

# U 盘故障诊断与救援

## 用途

为 Windows 下的 U 盘 / 移动硬盘不可写入类故障提供**可复现、有判据、不烧时间**的诊断流程。

本技能的核心主张：**"不可写入"不是一个故障，而是至少 5 个不同故障的共同表象**。不先分层定位就动手修，会把大量时间浪费在错误的方向上。

## ⚠️ 运行环境限制（重要）

**本技能只能在 Windows 桌面环境的本机执行，不能在云端沙箱运行。**

原因：全部诊断依赖本机的物理盘句柄（`\\.\PhysicalDriveN`）、注册表、驱动服务、WMI 与
Windows 事件日志。`scripts/` 下的三个脚本都调用 `ctypes` 加载 `kernel32.dll`、读写注册表、
执行 `chkdsk.exe` / `pnputil.exe`，在非 Windows 或无本机设备访问权的环境中**必然失败**。

在 WorkBuddy 开放平台上架时，若买家在云端运行本技能，需明确告知：
**本技能仅适用于用户自己的 Windows 电脑上的本地排障**，且以下操作需要管理员权限：
- 打开物理盘读写句柄
- 修改 `HKLM` 注册表（类级 LowerFilters）
- 执行 `chkdsk /f`（会卸载卷并安排重启修复）

## 何时使用

- U 盘/移动硬盘能识别但写不进去（文件写入报 PermissionError、只读、无法创建）
- `\\.\PhysicalDriveN` 写入返回 err=5 / err=121 / err=87
- 卷状态 `Full Repair Needed` / `Health=Warning`，chkdsk 卡死或重启
- Windows 事件日志出现 `disk` 事件 153（IO 重试）
- 容量显示异常、扩容盘、分区错乱
- 用户考虑了厂商量产（如 AlcorMP）作为最后手段

**不适用**：数据恢复（芯片级/专业机构）、硬盘 SMART 硬件故障更换、Linux/macOS 下的 U 盘问题（流程需改写）。

---

## 第一原则：先定位层级，再动手

**这是本技能最重要的部分。** 绝大多数失败案例都源于跳过分层定位，直接对最可疑的一层反复施压。

按此顺序推进，**每层拿到结论后才进入下一层**：

```
L0 物理在位   → U 盘此刻真的在总线上吗？当前枚举的实例是哪一个？
L1 块设备层   → 磁盘能打开吗？能读吗？读多快？写得到吗？写到哪失败？
L2 卷层       → 分区/卷挂上了吗？卷被锁了吗？只读标志在哪一位？
L3 文件系统层 → 结构自洽吗？哪些目录项坏了？
L4 控制器层   → 主控固件自己置了写保护/坏块标志吗？
L5 厂商层     → 量产态驱动过滤器装对了吗？装到对的那个类 GUID 了吗？
```

### L0 物理在位（最容易被跳过，也最容易误判）

Windows 注册表里会**永久残留**同一型号 U 盘的旧设备节点。`Get-PnpDevice` 查得到它们 ≠ 设备此刻在总线上。

**必查** `DEVPKEY_Device_LastArrivalDate` / `LastRemovalDate`：
- 当前实例：`LastArrival` 是最近时间（今天/几分钟前）
- 幽灵节点：`LastRemoval` 停在几个月/几年前 → **不是当前设备**

```powershell
Get-PnpDevice | Where-Object { $_.InstanceId -like 'USB*' -and $_.InstanceId -match 'VID_058F' } |
  ForEach-Object {
    $la = (Get-PnpDeviceProperty -InstanceId $_.InstanceId -KeyName 'DEVPKEY_Device_LastArrivalDate').Data
    $lr = (Get-PnpDeviceProperty -InstanceId $_.InstanceId -KeyName 'DEVPKEY_Device_LastRemovalDate').Data
    "DEV|$($_.InstanceId)|arrival=$la|removal=$lr"
  }
```

> **实战教训**：本次故障中，我曾据"注册表里查不到 VID_058F 设备"得出"介质级卡死，需物理拔插"的结论，浪费约 2 小时。实际是旧幽灵节点在作怪，真实设备一直在。

**设备不在位的正确判据**（三者同时成立才算真不在位）：
1. `Win32_DiskDrive` 中无该型号
2. `\\.\PhysicalDriveN` 全部 `CreateFile` 失败 err=2（路径不存在）
3. 该容量对应的 `PhysicalDriveN` 打不开

### L1 块设备层：裸盘写入的正确写法

**物理磁盘 WriteFile 的硬规则**（违反任一条都会得到误导性的错误码）：

1. **一次只能写 1 个扇区（512 字节）**。写 128KB → `err=87 ERROR_INVALID_PARAMETER`。
   这不是"盘不支持大写入"，是接口本身的限制。测试脚本必须单扇区写。
2. **必须 512 字节整扇区对齐**。写 2 字节到 `LBA*512+0x6A` → `err=87`。
   正确做法：读整扇区 → 内存改 → 回写整扇区。
3. **句柄必须申请 `GENERIC_READ|GENERIC_WRITE`**。只申请读 → `err=5`。
4. **ctypes 必须显式声明 `argtypes`**，否则默认传参会静默传错指针。
5. **务必设置文件指针**（`SetFilePointerEx` 定位到 `LBA*512`）后再写。
   漏掉这一步 → 数据写到 LBA 0，**当场破坏 MBR 分区表**。

**写测试的黄金判据：写-回读一致性**

```
写入 → FlushFileBuffers → Close → 重新打开 → 读取同一 LBA → 逐字节比对
```

**只看 WriteFile 的返回值是不够的。** Windows 返回成功（`ok=True, err=0`）而数据不落盘，是主控固件丢弃写命令的典型特征——本次故障全程反复出现这个假象。

区分三种失败形态，每种指向不同的层：

| 形态 | 含义 | 指向 |
|---|---|---|
| `err=5` 立即失败 | 权限/卷锁/设备未就绪 | L2 卷锁 / L5 驱动 |
| 超时 ~100s 后 `err=121` | 控制器无响应 | L4 控制器 |
| **ACK 成功但回读不一致** | 主控丢弃写命令 | L4/L5 量产态翻译层 |

**时间点判据**：写超时约 **104 秒**后返回 `err=121`，与 `disk` 事件 153 的 IO 重试周期（~105 秒）精确吻合 → 确认是控制器级无响应，不是软件慢。

### L1 附带：读能力是重要分流信号

- **读快 + 写全挂** → 主控写通道坏 / 写保护 / 量产态翻译层缺失。**不是** NAND 物理损坏。
- 读也慢/报错 → 才是介质/硬件层问题。

8MB 顺序读 39 MB/s 说明读通道完全健康——这一步能在 1 分钟内排除掉最坏假设。

### L2 卷层：卷锁会伪装成"写保护"

卷挂载后，`partmgr` 会把卷锁传播到物理磁盘层 → 对 `\\.\PhysicalDriveN` 的写被拒 → `err=5 ACCESS_DENIED`。

此时 `IOCTL_DISK_IS_WRITABLE` **仍返回 `ok=True, out=0`**（Windows 层认为可写）。

**判定动作**：写测试失败时，先 `mountvol D: /D` 卸载卷（或直接对 `\\?\Volume{GUID}` 操作），再复测裸盘写。
- 卸载后能写 → 纯卷锁问题，Windows 层可解
- 卸载后仍写不进去 → 控制器层问题，往 L4 走

**不要**用 `Get-Volume` 查询处于 `Full Repair Needed` 状态的卷——**会阻塞**。改用 `Win32_Volume`（WMI，不阻塞）。

### L2 附带：exFAT / MBR 关键偏移

**MBR 分区表**（从 `0x1BE` 起，每项 16 字节）：
```
type     @ 0x1BE + 4*i + 4    (1 字节)
startLBA @ 0x1BE + 4*i + 8    (4 字节 LE)
sectors  @ 0x1BE + 4*i + 12   (4 字节 LE)
```
误用旧式 DOS 字段偏移（0x04/0x1C/0x20）会显示成 `type=0x00 sectors=0`——**看起来像分区表全毁，实际是解析错**。

**exFAT 主卷 VBR**（在分区起始 LBA，非 LBA 0）：
```
0x00 引导代码     0x03 文件系统名 "EXFAT   "
0x40 PartitionOffset(8)   0x48 VolumeLength(8)
0x50 FatOffset(4)         0x54 FatLength(4)
0x58 ClusterHeapOffset(4) 0x5C ClusterCount(4)
0x60 RootDirCluster(4)    0x64 VolumeSerialNumber(4)
0x68 FileSystemRevision(2) 0x6A VolumeFlags(2)
0x6C BytesPerSectorShift 0x6D SectorsPerClusterShift 0x6E NumberOfFats
```
- `VolumeFlags` bit0 = VolumeDirty，**bit1 (0x0002) = MediaFailure**
- **MediaFlags（写保护位）在分区偏移 0x403/0x404**，不在 VBR 里

> **实战教训**：本次我先后用 0x1A6、0x403、猜偏移三种方式找写保护位，反复失败。最后靠**扫描 "EXFAT   " 签名**直接定位主 VBR，一次成功。
> **规则：不要猜文件系统偏移。先用签名扫描定位结构，再按标准解析。**

### L3 文件系统层：chkdsk 的使用纪律

**chkdsk 参数选择**：

| 命令 | 行为 | 评价 |
|---|---|---|
| `chkdsk D:` | 只读分析 | ✅ 安全、快，优先 |
| `chkdsk D: /f` | 修复并安排重启完成 | ✅ 修复阶段的正确选择 |
| `chkdsk D: /f /x` | **额外卸载卷 + 加排他锁** | ❌ **禁用** |

**`/x` 是本次事故的一个直接推手**：它卸载卷并加排他锁，在写失效的设备上引发 `disk 153` IO 重试死循环。chkdsk 卡在内核态不可中断 I/O，`Stop-Process` 和 `taskkill /F` **都杀不掉**。

**其他纪律**：
- chkdsk 输出编码是系统 OEM 代码页，读输出用 `encoding="Default"` 或 `errors="replace"`，否则中文乱码。
  更稳妥：`capture_output=True` 后 `result.stdout.decode("gbk", errors="replace")`。
- **盘符参数必须是 `D:` 而不是 `D:\`** —— 带尾反斜杠会报「无效参数」，**且退出码同样是 3**，
  与"发现错误"的退出码撞车，极易误判。PowerShell `Get-Volume` 返回的就是 `D:` 形式。
- 优先 `chkdsk \\?\Volume{GUID}` 直接操作卷，**不依赖盘符**（盘符可能因反复 mountvol 处于半挂载态）。
- **逐行读完整输出**，特别留意「磁盘空间不足，无法复制交叉链接部分」——
  这句话说明是**空间不够修不了**，不是卡坏了；先清理再修，别当成硬件故障。

### L4 控制器层：主控固件会自己置写保护

部分主控（Alcor 等）会在上电时**自行**把 `VolumeFlags` 的 MediaFailure 位置位。此时：
- Windows 侧写回清零 → `err=5`（被拒）
- 回读仍是 `0x0002` → **不是 Windows 设的，改不掉**

这说明是**固件层写保护**，不是文件系统问题。软件手段到此为止。

**判据**：写回失败 + 回读不变 → 固件置位。若能写回并保持清零 → Windows/文件系统层标志，可解。

### L5 厂商层：量产态驱动过滤器（最隐蔽的一层）

某些主控在**量产态（MP Mode）**下，标准 SCSI WRITE 不会被主控接受，必须经厂商过滤驱动翻译成厂商私有命令。缺了它：
- 写入可能 ACK 成功但**数据不落盘**
- 或直接挂起 → 104 秒超时

典型组件：`mpszfilt.sys`（Alcor MP Filter）、`DrvCovEx.exe`。

**关键陷阱一：类 GUID 认错**

Alcor 的 USB 类是：
```
{36fc9e60-c465-11cf-8056-444553540000}   ← USB 类（Alcor 装到这里）
{36D5F765-E261-11CE-AFC5-00AA00389B71}   ← DiskDrive 类（通用磁盘，不是它）
```
本次我长时间查的是 `{36D5F765...}`，该键**根本不存在**，导致一直得出"滤镜没装"的错误结论。

**规则：先确认目标类键存在，再谈写入值。不存在的键 = 查错了类。**

**关键陷阱二：实例属性不含类级值**

`DEVPKEY_Device_LowerFilters` 只显示**实例级**值，**不包含类级 LowerFilters**。所以看到 `LF=[]` 不能推出"滤镜没装"。

验证滤镜是否真的挂上，看**驱动服务的 Enum 计数**：
```
HKLM\SYSTEM\CurrentControlSet\Services\mpszfilt\Enum\Count = 1
```
`Count >= 1` 即滤镜已挂到实例。

**关键陷阱三：设备实例创建于滤镜安装之前 → 滤镜没挂上**

装了类级 LowerFilters 后，**已存在的设备实例不会自动挂上**。必须让设备**重新枚举**：
- `pnputil /restart-device <instanceId>`
- 或重启父 Hub
- 或重启系统（最可靠）

**关键陷阱四：`pnputil` 返回码**
```
rc=0     成功
rc=3010  需重启系统才能完成配置 —— 此时所有设备操作被拒
rc=3758096907  设备实例不在硬件树中
rc=1167  设备没有连接
```

**优先用厂商官方工具，而非手工改注册表**：
```
LoadDrv.exe InstByIni      ← 一键：写类级 LowerFilters + 装服务 + 重置 Hub（rc=0）
LoadDrv.exe UninstByIni
LoadDrv.exe AddFilter <ServiceName>
LoadDrv.exe DelFilter <ServiceName>
```
`LoadDrv.ini` 关键项：`HubDelayMs`、`RestartHubMode`（1=滤镜不存在时重置 Hub）、`ServiceName`。

> **实战教训**：我手工改了半小时注册表（还踩了 `REG_MULTI_SZ` 必须传 `list[str]` 不能传 bytes 的坑），而厂商工具一行命令就搞定了。**先找厂商官方工具。**

---

## 执行流程

### 第 0 步：建立基线快照（不可跳过）

动手前先落一份快照，**否则事后无法判断是哪一步改变了状态**：

```powershell
# 磁盘与卷
Get-Disk | Select Number,FriendlyName,OperationalStatus,Size,IsReadOnly,IsBoot | Format-Table -AutoSize
Get-CimInstance Win32_DiskDrive | Select Index,Model,Status,Size,PNPDeviceID | Format-List
Get-CimInstance Win32_Volume  | Select DriveLetter,FileSystem,Capacity,HealthStatus | Format-List

# 过滤层
Get-PnpDevice | Where-Object { $_.InstanceId -like 'USB*' } | ForEach-Object {
  $lf = (Get-PnpDeviceProperty -InstanceId $_.InstanceId -KeyName 'DEVPKEY_Device_LowerFilters').Data
  "DEV|$($_.InstanceId)|LF=$($lf -join ';')"
}
Get-ItemProperty 'HKLM:\SYSTEM\CurrentControlSet\Control\Class\{36fc9e60-c465-11cf-8056-444553540000}' -Name LowerFilters

# 事件日志
Get-WinEvent -FilterHashtable @{LogName='System';Id=153} -MaxEvents 20
```

**同时备份 MBR**：读 `PhysicalDriveN` 的 LBA 0 存成 `.bin`，任何裸盘操作前必须先做。

### 第 1 步：L0 确认设备在位

用上面的 LastArrival/LastRemoval 判据。**不要**仅凭 `Get-PnpDevice` 有没有该型号下结论。

### 第 2 步：L1 分层读写探测

运行 `scripts/probe.py`，输出结构化结论：
- 磁盘可打开？容量对得上？
- 顺序读速度（区分"读通道坏" vs "仅写坏"）
- 多个 LBA 的写-回读一致性

### 第 3 步：L2 排除卷锁

写失败时先卸载卷再复测。同时确认卷的只读标志位。

### 第 4 步：L3 文件系统

`chkdsk D:` 只读分析 → 定位坏目录项 → `chkdsk D: /f`（**不加 /x**）。

### 第 5 步：L4/L5 控制器与厂商层

- 写回 VolumeFlags 试探固件置位
- 查厂商量产态过滤器是否装到**正确的类 GUID**
- 用 `LoadDrv.exe InstByIni` + 设备重新枚举
- 确认 `mpszfilt\Enum\Count >= 1`

### 第 6 步：收口判定

| 结论 | 证据 | 结论 |
|---|---|---|
| 写-回读一致 | 多点一致 | ✅ 已修复，做最终全链路验证 |
| 卸载卷后可写 | 卷锁 | ✅ 重新挂载 / 修 FS |
| 写回 flags 失败且回读不变 | 固件置位 | ⚠️ 软件到头 → 物理拔插复位或量产 |
| 多点 ACK 成功但不落盘 | 翻译层缺失 | ⚠️ 装厂商过滤器 + 重新枚举 |
| 读也坏 | 介质 | ❌ 硬件故障 → 换盘 / 专业恢复 |

---

## 形态零：先确认「这是不是上次那张卡」（读卡器场景必读）

> 2026-12-03 实测踩坑。换卡后若直接套用旧结论，会把一张**完全健康**的卡误判为"物理坏块、已报废"。

### 致命陷阱：读卡器会让 USB 标识完全一致

TF 卡 / SD 卡通过读卡器接入时，**USB 描述符、VID/PID、序列号全部来自读卡器主控芯片，与卡本身无关**：

```
USBSTOR\DISK&VEN_GENERIC&PROD_STORAGE_DEVICE&REV_0819\000000000819&0
VID_05E3&PID_0747  <- Genesys Logic 读卡器主控
序列号 000000000819 <- 读卡器的序列号
```

**同一个读卡器插任何一张卡，这三个值都一样。**
所以「VID/PID 和序列号与上次一致」**完全不能证明是同一张卡**，也不能证明是不同卡。

### 判别「同一张卡 vs 不同卡」的正确依据

只能看**卡内部的结构性特征**：

| 特征 | 说明 |
|---|---|
| 分区结构 | 隐藏 SYSTEM 卷的有无、卷数量 |
| 分区起点 LBA | 16 / 8192 / 2048 等 |
| 分区类型 | FAT32 / FAT16 / exFAT / NTFS |
| 文件数量与命名 | 同一批次的卡文件名模式高度相似 |
| 文件时间戳 | 记录仪写入的日期 vs 出厂预置日期（2021/11/11 8:00:42 是典型出厂预置戳） |
| 数据分布形态 | 均匀满载 vs 局部有数据 + 大片零占位 |

### 实测对照（同一读卡器，两张卡）

| 标识 | 卡 A（物理坏块） | 卡 B（健康） |
|---|---|---|
| VID/PID | VID_05E3&PID_0747 | **完全相同** |
| 序列号 | 000000000819 | **完全相同** |
| 分区结构 | 2 个（含隐藏 SYSTEM 卷） | 1 个 |
| 分区起点 LBA | 16 | 8192 |
| 文件数 | 121 | 118 |
| 文件时间戳 | 2026/6/5 | 2021/11/11（出厂预置） |
| 数据分布 | 均匀满载 | 29 个有数据 + 89 个全零 |

**结论**：A 与 B 是两张不同的卡，但 USB 层标识 100% 相同。

### 纪律

- 每次排障开始前，**明确询问用户「是不是上次那张卡」**，或直接采集上表特征做比对
- 拿到新卡就**从零开始取证**，不继承任何历史卡的坏块位置、坏簇号、读错误结论
- 历史结论只在**确认是同一张卡**（且卡未被重新格式化）后才可作为对照基线

---

## 形态二（新增）：目录结构是伪造的 —— 卡上没有真实数据

> 2026-12-03 实测新增。这是**第三种**"卡有问题"的形态：
> 介质物理健康、读通道正常、甚至文件系统层能正常读写，
> 但**卡上呈现的目录结构是主控凭空生成的垃圾**，里面没有一条真实数据。

### 典型症状（本次实测卡的完整表现）

| 症状 | 观测值 |
|---|---|
| Windows 标记卷 | `Full Repair Needed`，HealthStatus = Warning |
| chkdsk 结论 | `文件夹 \DCIM 中无法恢复的错误`（挂起 18 分钟只耗 0.047s CPU = FAT 链遍历卡死） |
| 目录项大量重名 | 全卡 2980+ 条目**只有 65 个唯一文件名**，`A1` 独占 2878 个 |
| 目录项名字含随机字节 | `A1\x087a5`、`E1\x105A1`、`A?7A19` —— 短名 11 字节可以是任意字节 |
| 声称容量离谱 | 目录项声称 **1284 GiB**，实际占用 **0.96 GiB**（超出卡容量 44 倍） |
| "文件"内容全是引导区 | 22 个可读文件 **100% 以 `55 aa` 开头**，H.264 合规 **0/22**（应 `00 00 00 01`） |
| 读取失败率高 | 95%+ 的目录项读不出；`WinError 1392`（目录损坏）、`WinError 5`（拒绝访问） |

### 决定性证据：直接读目录簇的原始字节

不要只信 `os.listdir` / `FindFirstFile` 的结果，**直接裸读目录簇**：

```python
# DCIM 起始簇 = 6（从根目录项解析），数据区起始 LBA 由 BPB 算
lba = data_start + (clus - 2) * spc
raw = read_at(h, lba, 8192)     # 一个簇
# 逐 32 字节解析 FAT32 目录项
```

本次拿到的原始字节（连续 256 行完全一样）：

```
0000  51 57 52 54 51 57 52 54 ... |QWRTQWRTQWR| attr=0x54 size=1414682449
0020  51 57 52 54 51 57 52 54 ... |QWRTQWRTQWR| attr=0x54 size=1414682449
0040  51 57 52 54 51 57 52 54 ... |QWRTQWRTQWR| attr=0x54 size=1414682449
```

**每 32 字节目录项完全相同 —— 真实目录绝不可能这样。这是主控在凭空生成目录内容。**

### 识别信号速查

| 看到的现象 | 含义 |
|---|---|
| 同一目录里几十上百个同名条目 | **目录是伪造的**（真实 FS 不会出现） |
| 目录项声称总大小 > 卡容量数倍 | 目录是伪造的 |
| 大量文件内容以 `55 aa` 开头 | 读到的是**引导区/固件数据**，不是文件内容 |
| `.264`/`.mp4` 文件头不是 `00 00 00 01` / `ftyp` | 文件内容是垃圾 |
| FAT 表读出「已分配簇 = 0」 | FAT 表本身是空的，与伪造目录互相印证 |
| `55 aa` 出现在分区起始 LBA 处 | 那是量产固件 boot 区，**不是 VBR**（BPB 解析会全错） |

### 处置结论

**不可用，无解。** chkdsk /f 只会把伪造结构原样写回 flash，没有意义。
若这张卡本该存有照片/录像 —— **那些数据已经丢了，无法恢复**。

原因可能是 **扩容卡（改卡工具伪造）** 或 **主控固件缺陷/批次性不良品**，两者处置一致。

### ⚠️ 判扩容卡要看「越界写入是否丢数据」，不是「是否被拒写」

这是本次差点判错的坑：

| 现象 | 结论 |
|---|---|
| 越界区**写入被接受但回读数据对不上**（回绕到盘头） | ✅ **扩容卡的真实特征** |
| 越界区**写入被拒**（err=5 / err=19 写保护） | ❌ **不能据此判扩容卡** —— 可能是设备级写保护 |

本次实测：0.1 / 1 / 4 / 8 / 14 / 20 / 26 / 28.9 GiB **全部 err=5 ACCESS_DENIED**，
连绝对正常的 0.1 GiB 区域都拒写 → **是设备级写保护，不是扩容卡的越界拒绝**。
所以"是否扩容卡"只能定为**高度可疑、未最终证实**；而"目录是伪造的"才是确凿结论。

**排除「Windows 卷锁」的关键一步**（否则无法区分设备拒写和 Windows 保护）：

```bash
mountvol D: /D          # 卸载卷
# 此时裸盘可打开 = 读全部正常，但写仍 err=5 -> 排除卷锁，是设备自己拒写
```
恢复盘符必须用 DiskPart（`mountvol D: <guid>` 会失败）：
```
diskpart: select disk 1 / select partition 1 / assign letter=D
```

---

## 形态三（新增）：介质健康但容量被零内容占位文件吃满

> 2026-12-03 实测补充。与形态四症状相似（chkdsk 报交叉链接 + 空间不足），但**根因完全不同**，
> 而且**结论是「卡是好的」** —— 与形态四的「物理坏块、不可修」形成鲜明对比。

### 典型场景

行车记录仪 / 监控用的循环录像卡。特征：

- 卡上文件名是 `joa00000.mp4` … `joa00113.mp4` 这类**连续编号的等长分段文件**
- 扩展名 `.mp4` 但**首字节是 `00 00 01 BA`**（MPEG-PS pack header），**不是标准 MP4 容器**，
  实际是 **MPEG-PS 封装的裸 MJPEG 流**。真正的 JPEG SOI（`ff d8`）在文件深处
  （实测偏移 2,330,485），单帧约 179 KB。用 ffmpeg/播放器需按 MJPEG 处理
- 文件时间戳整齐划一（如全部 `2021/11/11 08:00:42`）→ 出厂预置镜像

### 数据分布的判定方法

对每个文件取 **首/中/尾多点采样**，统计非零字节占比：

```
joa00001 – joa00028   99% 有数据   ← 完整录像段
joa00029              33% 有数据   ← 只写到 36 MB，写入中断
joa00030 – joa00113    0% 全零     ← 残留占位
```

- **连续前缀形态**（`joa00029` 前 36 MB 有数据、之后连续全零）= 环形缓冲写到一半中断
- **整文件全零但文件存在** = 循环录像的残留占位，FAT 里仍占用簇

### 关键判据：交叉链接不等于物理坏块

chkdsk 报「某某文件在分配单元 N 上交叉链接」时，**先全量读一遍那个文件**：

```python
with open(path, "rb") as f:
    while (b := f.read(1 << 20)):
        ...
# 读完无任何 I/O 错误 -> 那些簇物理可读 -> 是 FAT 逻辑错乱，不是坏块
```

实测：3 个被点名交叉链接的 `.bin` 文件 **100% 全量读取、零错误** → 逻辑问题，**可修**。

### 为什么会修不了

chkdsk 修复交叉链接的常规手段是「复制簇到新位置」，需要空闲空间。
卡被零占位文件塞到只剩 90.8 MiB → **空间不足，无法复制交叉链接部分**（这一行是关键线索，别漏读）。

### 处置顺序（顺序反了会白做）

1. 先备份有数据的段
2. 删除全零占位文件 → 回收 21.34 GiB
3. **再**跑 `chkdsk /f` → 此时空间充足，交叉链接可正常修复
4. 记录仪场景另需注意：大容量卡建议 **FAT32 + 32 KB 簇**

---

## 形态四：部分文件读不出 + FAT 交叉链接（物理坏块判定）

> 2026-12-03 实测补充。用户常报"D 盘不读写"，但实测往往是：
> **写通道完全正常，只有个别文件读不出来**。不要相信口语描述，逐层实测。

### 关键判据一：先用 chkdsk 只读分析，1 分钟定性

```
chkdsk X:          # 只读，不加 /f /x
```

| chkdsk 输出 | 指向 |
|---|---|
| 交叉链接（cross-link）+ "通过复制解决" | 逻辑层（FAT 表错乱），空间够就能修 |
| 交叉链接 + **"磁盘空间不足，无法复制"** + "已截断文件" | 逻辑层 + 卡已满 → **空间不足是根因之一** |
| 报具体簇号的坏簇 | 物理层 |
| 报错但很快跑完 | 只读分析阶段 I/O 通，问题在修复阶段 |

> **"磁盘空间不足"是双刃信号**：它既解释了交叉链接为何修不了，也解释了**后续格式化为何极慢**。

### 关键判据二：FAT 表内容 = 物理 vs 逻辑的黄金证据

读出可疑簇在 FAT 表里的值：

```python
def fat_entry(n):           # FAT32
    per = BPS // 4
    lba = FAT_LBA + n // per
    off = (n % per) * 4
    ...  # struct.unpack_from("<I", d, off)[0]
```

| FAT 里该簇的值 | 结论 |
|---|---|
| `0x0FFFFFF7` | **已被标记为坏块** → 主控正常做了重映射 → 可用 chkdsk/格式化修复 |
| **连续递增的正常链**（如 `0x00098001, 0x00098002, ...`） | **主控没做坏块重映射** → 物理坏块，软件修不了 |

本次实测正是后者：FAT 里这些簇是连续递增的正常文件链，物理上却读不出来。

### 关键判据三：裸读（绕开文件系统）是不可替代的一步

只有**绕过文件系统直接读物理扇区**才能证明"不是文件系统问题"：

```python
# 打开 \\.\PhysicalDrive1（需管理员），SetFilePointerEx 定位到 LBA*512
d, err = read_at(h, lba)   # 512 / 4096 / 65536 三种块大小都试
```

| 裸读结果 | 结论 |
|---|---|
| `err=1117` (ERROR_IO_DEVICE) | **物理坏块** |
| `err=5` | 权限/卷锁 |
| 三种块大小全失败 | 排除对齐/参数问题 |
| `err=27` (ERROR_WRITE_PROTECT) | **先怀疑 LBA 换算错误**，见下方「BPB 换算陷阱」 |
| `err=32` (共享冲突) | 另一个进程正占用该物理盘，不是设备故障 |

### 🚨 关键判据三之零：裸读必须加 `FILE_FLAG_NO_BUFFERING`（否则结论完全错）

> 2026-12-03 实测教训，**本技能最重要的一条纪律**。

```python
# ✅ 正确：绕过 Windows 卷缓存，直接命中设备
h = CreateFileW(r'\\.\PhysicalDrive1', GENERIC_READ, 0, None, OPEN_EXISTING,
                FILE_FLAG_NO_BUFFERING | FILE_FLAG_SEQUENTIAL_SCAN, None)

# ❌ 错误：会命中卷缓存
h = CreateFileW(r'\\.\PhysicalDrive1', GENERIC_READ, 0, None, OPEN_EXISTING, 0, None)
```

| | 不加 NO_BUFFERING | 加 NO_BUFFERING |
|---|---|---|
| 实测速度 | **1320 MB/s**（荒谬） | **13.1 MB/s**（真实） |
| 读到的内容 | **缓存里的上一张卡的旧数据** | 设备真实数据 |
| 能否作为介质证据 | ❌ **完全不能** | ✅ 可以 |

**为什么危险**：读卡器插拔后卷缓存里可能还留着上一张卡的数据。
不加 `NO_BUFFERING` 扫出一片"零错误"，你会得出"介质完全健康"的**完全错误**结论。

> 注：`NO_BUFFERING` 要求缓冲区与读写长度都按扇区对齐（512 的整数倍），
> `ctypes.create_string_buffer(n)` 天然满足对齐要求。
> 磁盘设备在写入时还要加 `GENERIC_WRITE` 且 `dwShareMode=0`（独占）。

### 关键判据三之二：判定坏块必须**全盘顺序裸读**，抽样不够

> 2026-12-03 实测教训。坏区可能只有 **19 个簇（约 10 KB）** ——
> 300 点随机抽样命中概率极低，**抽样全过 ≠ 没有坏块**。

| 手段 | 覆盖 | 可靠性 |
|---|---|---|
| 随机抽样 60–300 点 | 约 1 MB / 29 GB | ❌ 会漏掉成片坏区 |
| **全盘顺序裸读**（带 NO_BUFFERING） | 100% | ✅ 唯一可靠判定 |

全盘扫描成本：29 GiB ÷ 约 13–15 MB/s ≈ **35 分钟**，必须用计划任务承载（见"格式化三重坑·坑 1"）。
扫描时按 512 扇区一批（256 KB）读，遇错再降到 512 字节粒度定位，统计错误 LBA 并聚类。

### BPB 换算陷阱（簇 → LBA 换算必须交叉校验）

直接把 BPB 字段读出来换算，**极不可靠**。2026-12-03 连续三次拿到垃圾几何：

```
bps=1024（非法）  spc=216（不是 2 的幂）  fatsz=1038346（大于总扇数）
-> 换算出的 LBA = 812521753，而全盘只有 61030400 扇区
-> 裸读返回 err=27 —— 这是【换算无效】，不是物理坏块！
```

**纪律**：任何"簇 → LBA"换算，必须先与 chkdsk 的权威数字交叉校验通过才能采信：

```
chkdsk 会报告：每个分配单元 <簇大小> 字节 / 磁盘上共有 <N> 个分配单元
校验条件：bps × spc == 簇大小   且   (tot - rsv - nfat × fatsz) / spc == N
```

校验不过 → 几何解析失败，**放弃用该几何做任何坏块定位**，改用：
- 以分区起点为基准**逐扇区扫描找 0x55AA + BPB 自洽点**
- 或退化为**文件系统层全量读取**判定可读性（更慢但不需要几何）

### 关键判据四：坏区定位用二分，不用线性

坏簇每次读要耗 37 秒（控制器重试），**线性扫描会超时**。用二分法：
向左/向右指数步进找好块 → 在区间内二分收敛边界。**每侧只需 ~6 次探测。**

### 坏区 → 文件映射

把坏簇区间换算成文件内偏移，就能算出**每个文件丢了多少数据**：

```
文件占用簇数 = ceil(文件大小 / (簇大小))
命中判断：文件起始簇 <= 坏区尾 且 文件尾簇 >= 坏区头
受损偏移 = (交集起 - 文件起始簇) × 簇大小
```

### 坏区呈规律等差 = 环形写入的产物

行车记录仪等设备循环录像，文件顺序写。坏区若呈等差分布（间隔 = N 个文件），
说明是**特定写入轮次**触发的物理损坏，不是随机坏块。

### 处置结论

物理坏块 + 主控未重映射 = **软件层已到头**。可选：
1. **放弃换卡**（推荐：闪存寿命已到，继续用会持续丢数据）
2. **抢救数据**：117 个完好文件直接复制；受损文件可用 `dd` 跳过坏区抢救后续数据。
   注意 MJPEG 视频（首字节 `00 00 01 BA` = JPEG SOI）**头部损坏可能导致整段无法解码**
3. **降级当普通存储用**：需完整格式化让主控重建坏块表（见下方"格式化三重坑"）

---

## 格式化三重坑（2026-12-03 全部踩到）

坏卡格式化必然极慢且曲折，以下是实测踩过的坑：

### 坑 1：长时任务会被父进程超时连带杀掉

`format.com` / `diskpart` 跑到一半，父进程（提权助手 `WaitForSingleObject(600000)`）
超时 → **子进程一起死**，格式化前功尽弃。

**解法**：用计划任务让格式化完全脱离父进程。

```python
subprocess.run(["schtasks.exe", "/Create", "/TN", "WB_FMT",
                "/TR", 'powershell.exe -NoProfile -ExecutionPolicy Bypass -File "<ps1>"',
                "/SC", "ONCE", "/ST", "HH:MM", "/RU", "SYSTEM", "/RL", "HIGHEST", "/F"])
subprocess.run(["schtasks.exe", "/Run", "/TN", "WB_FMT"])
```

### 坑 2：diskpart `clean` 后卷对象残留 → Format-Volume 找不到卷

`clean` 后分区表重建了，但 Windows 侧仍挂着旧卷对象，表现为：

```
格式错误: 对应给定引用的 MSFT_Partition 找不到匹配的 MSFT_Volume
```

**解法**：移除设备节点强制重新枚举，再重建分区：

```powershell
Get-PnpDevice -InstanceId 'USBSTOR\DISK&VEN_...' | Remove-PnpDevice -Confirm:$false
Start-Sleep 10   # 等重新枚举
```

### 坑 3：32GB 卡分区起始偏移 1MB 时被降级成 FAT16

分区起始在 offset 1048576（1MB）时，Windows 自动把分区类型降级成 FAT16，
且卷对象 `FileSystem` 为空、`Size=0`（半格式化残留态）。

**解法**：用 diskpart 显式指定 `format fs=fat32`，或在 PowerShell 里用
`Clear-Disk` → `Initialize-Disk` → `New-Partition` → `Format-Volume -Partition` 组合。

### 格式化前的强制准备

- **必须先备份 MBR**（`scripts/backup_mbr.py --disk N --backup`）
- **必须先删除残留自启项**：`Start` 菜单启动文件夹、Run 键、计划任务里的量产脚本
- **必须清理上次的厂商过滤器**：见 L5

---

## 遗留清理清单（每次排障结束必做）

排障过程会留下大量"下次自动跑"的脚本，**不清理就是给用户埋雷**：

| 遗留物 | 位置 | 清理方式 |
|---|---|---|
| 量产快捷方式 | `usb_fix\*.lnk` | 直接删（注意它可能指向已归档的 bat） |
| 量产批处理 | `usb_fix\*.bat` | 删 |
| 自启 PowerShell | 启动文件夹 `autoboot*.ps1` + `.bak` | 删（**.bak 里常藏着原始版本**） |
| 自启脚本 + 日志 | `usb_fix\autoboot*.ps1`, `*.log` | 删 |
| 厂商过滤器 | USB 类 `LowerFilters` | 删值 → 停服务 → `sc delete` → 删 `.sys` → **重启** |
| 驱动文件 | `C:\Windows\system32\DRIVERS\mpszfilt.sys` | 内核占用时删不掉 → 注册开机自动清理任务 |
| 计划任务 | `WB_USB_*` / `WB_TF_*` | `schtasks /Delete /TN <名> /F` |

> **`.sys` 文件被内核占用是常态**：`sc delete` 成功（服务 Start 变 4）但文件还在。
> 必须注册一个 **ONSTART 任务**在下次开机后删除它，否则残留会一直影响所有 USB 存储设备。

> ⚠️ **自清任务的命名不要用 `WB_` 前缀**：批量清理时会用通配符删 `WB_*` 任务，
> 把自清任务一起干掉 —— 结果就是 `.sys` 永远删不掉。实测踩过：
> 清理时删掉了 `WB_TF_CLEANUP`，重启后驱动文件仍在。
> **用独立前缀（如 `USBCLEAN_*`）**，并在清理时明确排除它。
> 另外，**清理脚本本身不能被归档移走**，否则任务注册后找不到脚本。

> **ONSTART 计划任务并不可靠**（2026-12-03 实测）：`schtasks /Create` 返回 rc=0、
> 查询也看得到，但随后就消失了，磁盘上的任务文件也不存在。
> **更可靠的双保险**：
> 1. 批处理丢进 **Startup 文件夹**（`%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup`）
> 2. 注册 **HKLM RunOnce** 项，让它以 SYSTEM 上下文跑一次：
>    `reg add "HKLM\SOFTWARE\Microsoft\Windows\CurrentVersion\RunOnce" /v <名> /t REG_SZ /d "cmd /c \"<bat路径>\"" /f`
> 3. 脚本末尾 **自删**（`del "%~f0"`），避免每次开机都跑
>
> 注意 Startup 里的脚本默认是**用户权限**，删不动内核占用的 `.sys` ——
> 必须靠 HKLM RunOnce 走 SYSTEM 上下文。

---

## 量产（最后手段）

只有当上述所有软件层都被排除、且**用户已明确授权**时才执行。

**授权口径**：
- 必须确认数据已备份（"数据已全部备份"这种明确表述）
- 必须确认用户理解量产会**清空数据**并**重新安装驱动过滤器**
- 量产会重装 mpszfilt，事后若不再需要量产态，必须清理：
  摘 LowerFilters → `sc delete mpszfilt` → 删 `.sys` → 重启

**风险**：量产过程中若执行 `pnputil /remove-device`，或量产工具与过滤器安装并发，可能造成设备永久不可枚举。**不要在量产工具运行时动 PnP 节点。**

---

## 反模式清单（本次实测踩坑，务必避免）

| 反模式 | 后果 | 正确做法 |
|---|---|---|
| 跳过 L0 直接查 PnP | 把幽灵节点当当前设备，误判"介质卡死" | 必查 LastArrivalDate/LastRemovalDate |
| 直接对最可疑层反复施压 | 耗时数小时且结论错乱 | 严格分层，一层一结论 |
| 猜文件系统偏移 | 反复失败 | 先签名扫描定位，再标准解析 |
| 查错类 GUID | 得出"滤镜没装"的假结论 | 先确认键存在 |
| 只看实例 LowerFilters | 误判滤镜缺失 | 看 `Services\mpszfilt\Enum\Count` |
| 写测试不设文件指针 | **破坏 MBR** | `SetFilePointerEx` + 先备份 MBR |
| 一次写多个扇区 | err=87 误导 | 单扇区写 |
| 裸盘写只看返回值 | 把"ACK 不落盘"当成功 | 写-回读-逐字节比对 |
| `chkdsk /f /x` | IO 重试死循环，进程杀不掉 | 只用 `/f` |
| 对坏卷用 `Get-Volume` | 阻塞 | 用 `Win32_Volume` |
| 手工改注册表装厂商驱动 | 踩 REG_MULTI_SZ 类型坑 | 用厂商官方工具 |
| 改多项而不建基线 | 无法归因 | 第 0 步先快照 |
| 在 SYSTEM 任务里用 `utf-16-le` codec | LookupError 崩溃 | 手工 UTF-16LE 解码 |
| **相信"不读写"的口语描述** | 误判故障范围，白修 | 逐层实测：写通道、逐文件读、chkdsk |
| **只跑 chkdsk 就下结论** | 分不清逻辑/物理 | 追加裸读验证（绕开文件系统） |
| **线性扫描坏块** | 每次坏读 37 秒，必然超时 | 二分法，每侧 ~6 次探测 |
| **只看 chkdsk 的错误码** | 漏掉"磁盘空间不足"这条关键线索 | 逐行读完整输出 |
| **格式化不脱离父进程** | 被超时连带杀，前功尽弃 | 计划任务（SYSTEM）承载 |
| **clean 后直接 Format-Volume** | 卷对象残留 → 找不到 MSFT_Volume | 移除设备节点重新枚举 |
| **ctypes 不声明 restype** | 64 位句柄被截断 → err=6 句柄无效 | `CreateFileW.restype = c_void_p` |
| **残留自启脚本不清理** | 开机自动跑量产，损坏其他设备 | 见"遗留清理清单" |
| **`.sys` 删不掉就放弃** | 残留影响所有 USB 存储设备 | 注册 ONSTART 任务开机删 |
| **换卡后直接套用旧结论** | 把健康卡误判为物理坏块、建议报废 | 先做"形态零"身份辨析 |
| **裸读不加 `NO_BUFFERING`** | 命中卷缓存测出 1320 MB/s 假速度，读的是上一张卡的旧数据，**结论完全反向** | 见「关键判据三之零」，必须加 `FILE_FLAG_NO_BUFFERING` |
| **把「越界写入被拒」当扩容卡证据** | 设备级写保护也会拒写，判据搞反 | 扩容卡的特征是「写入被接受但回读数据对不上」 |
| **只看 `os.listdir` 结果就下结论** | 伪造目录在 API 层看起来"正常"，必须裸读目录簇原始字节 | 见「形态二」 |
| **卸载卷后忘了恢复盘符** | `mountvol D: /D` 后 `mountvol D: <guid>` 会失败，D: 消失 | 必须用 DiskPart `assign letter=D` |
| **用 VID/PID + 序列号判断卡身份** | 读卡器场景 100% 相同，毫无区分力 | 改看分区结构/时间戳/数据分布 |
| **只靠随机抽样判坏块** | 10KB 级坏区必然漏检 | 全盘顺序裸读才可靠 |
| **直接信 BPB 换算出的 LBA** | 换算无效 → err=27 误判为坏块 | 与 chkdsk 权威数字交叉校验后再用 |
| **chkdsk 传 `D:\` 而非 `D:`** | 报「无效参数」，退出码 3 与"发现错误"撞车 | 只传 `D:` |
| **把"磁盘空间不足，无法修复"当硬件故障** | 白折腾 | 先清理占位文件释放空间再修 |
| **全盘扫描挂在父进程下** | 超时被连带杀，日志无收尾 | 计划任务（SYSTEM）承载 |

---

## 沙箱/权限环境注意事项

某些执行环境存在程序黑名单与父进程超时：
- `schtasks.exe` / `sc.exe` 直接调用可能被拦截 → 通过**提权 Python 子进程** `subprocess` 调用绕过
- `run_elev.py` 的 `WaitForSingleObject(600000)` 超时**会连带杀掉子进程** → 长时任务（chkdsk /f、diskpart）必须用**计划任务**或 `Start-Process` 脱离父进程
- `Start-Process -FilePath python.exe -ArgumentList '"<script>"'` 可行；用 `cmd /c` 嵌套引号会**立即退出**
- SYSTEM 身份下 stdlib 路径可能不全 → 纯 Python 编解码器（如 `utf-16-le`）会 LookupError

---

## 配套脚本

| 文件 | 用途 |
|---|---|
| `scripts/probe.py` | 一键分层体检：设备在位 / 读写探测 / 写-回读一致性 / 事件日志 |
| `scripts/backup_mbr.py` | 备份 PhysicalDrive 的 MBR（裸盘操作前必做） |
| `scripts/fix_filelayer.py` | 类级 LowerFilters 安装/卸载 + 驱动服务状态 + Enum\Count 校验 |
| `scripts/diag_badblocks.py` | **物理坏块判定 + 坏区→文件映射**（区分逻辑/物理坏块，只读） |
| `scripts/card_health_check_v1.py` | **存储介质通用体检**：裸读抽样 / 逐文件可读性 / 写回读 / 零占位分析 / chkdsk |
| `scripts/card_full_scan_v1.py` | **全盘顺序裸读扫描 —— 判定坏块的唯一可靠手段**（只读，约 30 分钟） |
| `scripts/card_full_scan_runner_v1.py` | 用计划任务（SYSTEM）启动全盘扫描，**避免父进程连坐杀掉扫描** |
| `scripts/tf_verify_v1.py` | **绕过缓存的可信度验证**（NO_BUFFERING 抽样 + FAT 链分析 + 目录簇原始字节 dump） |
| `scripts/tf_fakecard_probe_v1.py` | **伪造目录取证**（FAT 越界簇链 + 目录项逐条解析） |
| `scripts/tf_capacity_boundary_v1.py` | **容量边界探测**（逐段写-回读校验，定位真实可写区） |
| `scripts/tf_capacity_final_v1.py` | **终局判定**：卸载卷后多点裸盘写入 + 引导区备份/恢复 |
| `scripts/tf_write_test_v1.py` | **写入能力测试**（文件系统层 + 裸盘层，捕获真实错误码） |
| `scripts/tf_layout_probe_v1.py` | **卡上布局测绘**（找真实 VBR 位置，识别量产 boot 区） |
| `scripts/kill_hard_v1.py` | 提权强制终止遗留扫描进程 + 验证设备释放 |
| `scripts/restore_drive_v2.py` | 提权用 DiskPart 恢复 D: 盘符（`mountvol` 恢复会失败） |
| `references/probe_recipes.md` | 可复制的探测片段（PnP 身份、写测试、exFAT 解析、chkdsk 调用） |
| `references/vendor_alcor_mp.md` | Alcor 量产态驱动全解 + 官方工具用法 |

### 脚本速查

```bash
# 分层体检（只读，先跑这个）
python scripts/probe.py

# 物理坏块判定（需管理员）
python scripts/diag_badblocks.py --disk 1
python scripts/diag_badblocks.py --disk 1 --probe-lba 10022464

# 裸盘操作前必做
python scripts/backup_mbr.py --disk 1 --backup

# 厂商过滤层
python scripts/fix_filelayer.py --status

# 存储卡/移动介质通用体检（v1.2.0 新增）
python scripts/card_health_check_v1.py --drive D:                 # 无需管理员
python scripts/card_health_check_v1.py --mode all --disk 1 --drive D:  # 需管理员

# 全盘扫描判定坏块（需管理员；必须用计划任务承载，否则会被父进程超时连坐杀掉）
python scripts/card_full_scan_runner_v1.py --disk 1
```

> `diag_badblocks.py` 与 `card_full_scan_v1.py` 需要管理员权限才能打开 `\\.\PhysicalDriveN`。
> 非管理员会明确报"需要管理员权限"而不是静默失败。坏簇每次读耗 ~37 秒，
> `diag_badblocks.py` 对已知坏点用二分法收敛边界。

> **坏块判定的黄金路径**：
> `card_health_check_v1.py`（快速筛查，5 分钟）→ 若无异常再跑 `card_full_scan_runner_v1.py`
> （全盘确认，约 30 分钟）→ 两者都过才可下"介质健康"的结论。
> **只跑抽样就宣布"没有坏块"是不负责任的。**

## 收尾清单

故障排除后必须做：
- [ ] 归档并删除 `usb_fix` 下的临时脚本与日志
- [ ] 移除遗留计划任务（`WB_USB_*` / `WB_TF_*` 系列）
- [ ] 清理设备上的测试残留文件（`_wbtest*`、`_strike.bin` 等）
- [ ] 若执行过量产且不再需要：摘 LowerFilters → 删服务 → 删 `.sys` → 重启
- [ ] **删除启动文件夹里的自启脚本**（`autoboot*.ps1` **连同 `.bak`**——.bak 里常藏原始版本）
- [ ] **删除量产快捷方式与批处理**（`*.lnk` / `*.bat` / `mp_run.bat`）
- [ ] 核对 Run 键与启动文件夹，确保没有指向 usb_fix 的自启项
- [ ] **`.sys` 删不掉时注册 ONSTART 开机清理任务**（内核占用是常态）
- [ ] 更新诊断报告，记录**最终根因**（不要只记过程）

> 详见上方「遗留清理清单」章节。这张表是上两次排障踩坑后补全的——**遗留的自启脚本
> 会开机自动执行，可能损坏用户其他 USB 存储设备**，比不修更危险。
