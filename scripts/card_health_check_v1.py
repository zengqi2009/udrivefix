# card_health_check_v1.py — 存储卡/移动介质健康体检（通用版）
#
# 用途：对一块「插上的存储卡」做一次可复核的健康判定，回答"是否正常"。
#       适用于 TF/SD 卡（经读卡器）、U 盘、移动硬盘、MP3 等。
#
# 设计要点（来自 2026-12-03 实测踩坑）：
#   1. 独立取证，不继承任何历史卡的结论 —— 每次都重新采集证据。
#   2. 判定坏块必须【全盘顺序裸读】，随机抽样会漏掉成片坏区。
#      本脚本的 --mode raw 只做抽样（快速筛查）；
#      确���性判定请用配套的 card_full_scan_v1.py（计划任务承载）。
#   3. 写通道判定唯一有效判据 = 写后回读逐字节比对，不能只看 WriteFile 返回值。
#   4. chkdsk 盘符必须传 "D:" 而非 "D:\"（带反斜杠报「无效参数」，退出码同样是 3）。
#   5. chkdsk 中文输出是 GBK，用 capture_output + decode("gbk") 读取。
#   6. 零内容占位文件分析 —— 区分「数据丢失」与「循环录像残留占位」。
#
# 用法：
#   python card_health_check_v1.py --drive D:                    # B+C+D，无需管理员
#   python card_health_check_v1.py --mode raw --disk 1           # A，需管理员
#   python card_health_check_v1.py --mode all --disk 1 --drive D: # A+B+C+D，需管理员
#
# 写入范围：仅一个固定测试文件（写完即删），不触碰用户既有数据。
import argparse, ctypes, os, struct, sys, time, random

k32 = ctypes.WinDLL("kernel32", use_last_error=True)
GENERIC_READ = 0x80000000
OPEN_EXISTING = 3
FILE_ATTRIBUTE_NORMAL = 0x80
INVALID_HANDLE = ctypes.c_void_p(-1).value

k32.CreateFileW.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32,
                             ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p]
k32.CreateFileW.restype = ctypes.c_void_p
k32.ReadFile.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32,
                          ctypes.POINTER(ctypes.c_uint32), ctypes.c_void_p]
k32.ReadFile.restype = ctypes.c_int
k32.SetFilePointerEx.argtypes = [ctypes.c_void_p, ctypes.c_int64,
                                  ctypes.POINTER(ctypes.c_int64), ctypes.c_uint32]
k32.SetFilePointerEx.restype = ctypes.c_int
k32.CloseHandle.argtypes = [ctypes.c_void_p]
k32.CloseHandle.restype = ctypes.c_int

OUTDIR = os.path.dirname(os.path.abspath(__file__))
LOGF = os.path.join(OUTDIR, "card_health_check_v1_log.txt")
TEST_NAME = "__wb_health_test_v1.bin"
TEST_MB = 8


def log(s=""):
    print(s, flush=True)
    try:
        with open(LOGF, "a", encoding="utf-8") as f:
            f.write(str(s) + "\n")
    except Exception:
        pass


def hr(title):
    log("")
    log("-" * 74)
    log("  " + title)
    log("-" * 74)


# ============================ A. 介质裸读抽样 ============================
def open_phys(disk):
    h = k32.CreateFileW(r"\\.\PhysicalDrive%d" % disk, GENERIC_READ, 0, None,
                         OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, None)
    if not h or h == INVALID_HANDLE:
        log("!! 无法以只读方式打开 PhysicalDrive%d（err=%d）—— 需管理员权限"
            % (disk, ctypes.get_last_error()))
        return None
    return h


def read_at(h, lba, nbytes=512):
    off = ctypes.c_int64(lba * 512)
    if not k32.SetFilePointerEx(h, off, None, 0):
        return None, "ptr err=%d" % ctypes.get_last_error()
    buf = ctypes.create_string_buffer(nbytes)
    n = ctypes.c_uint32(0)
    t0 = time.time()
    if not k32.ReadFile(h, buf, nbytes, ctypes.byref(n), None):
        return None, "err=%d (%.1fs)" % (ctypes.get_last_error(), time.time() - t0)
    return buf.raw[:n.value], "ok %.3fs" % (time.time() - t0)


def disk_total_lba(disk):
    """用 DeviceIoControl 读磁盘容量，失败则返回 0"""
    IOCTL_DISK_GET_LENGTH_INFO = 0x00074004
    class _DISK_LENGTH_INFO(ctypes.Structure):
        _fields_ = [("Length", ctypes.c_int64),
                    ("AlignmentRequirement", ctypes.c_uint32),
                    ("PartitionLength", ctypes.c_uint64)]
    try:
        h = k32.CreateFileW(r"\\.\PhysicalDrive%d" % disk, 0, 0, None,
                             OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, None)
        if not h or h == INVALID_HANDLE:
            return 0
        info = _DISK_LENGTH_INFO()
        ret = ctypes.c_int32()
        ok = ctypes.windll.kernel32.DeviceIoControl(
            ctypes.c_void_p(h), IOCTL_DISK_GET_LENGTH_INFO, None, 0,
            ctypes.byref(info), ctypes.sizeof(info), ctypes.byref(ret), None)
        k32.CloseHandle(h)
        return int(info.Length) // 512 if ok else 0
    except Exception:
        return 0


def mode_raw(disk, samples, bench_mb):
    hr("A. 介质裸读抽样（只读物理盘）")
    h = open_phys(disk)
    if not h:
        return None
    total_lba = disk_total_lba(disk)
    if not total_lba:
        log("  无法读取磁盘容量，按 32GB 估算")
        total_lba = 62500000
    log("  物理盘容量: %.2f GiB (%d 扇区)" % (total_lba * 512 / 2**30, total_lba))

    t0 = time.time()
    d, s = read_at(h, 0, bench_mb * 1024 * 1024)
    el = time.time() - t0
    if d:
        log("  A1 顺序基准读 %d MB: %s  吞吐 %.1f MB/s"
            % (bench_mb, s, bench_mb / max(el, 0.001)))
    else:
        log("  A1 顺序基准读失败: %s" % s)

    log("  A2 随机抽样 %d 点 ..." % samples)
    random.seed()
    errs = []
    t0 = time.time()
    for _ in range(samples):
        lba = random.randrange(total_lba)
        dd, ss = read_at(h, lba, 4096)
        if not dd:
            errs.append((lba, ss))
            log("     !! 抽样读失败 @ LBA %d : %s" % (lba, ss))
    log("     抽样完成 %d 点，失败 %d 个，耗时 %.1fs" % (samples, len(errs), time.time() - t0))
    if errs:
        log("  ★ 抽样存在读错误 —— 介质可能有坏块，需全盘扫描确认")
    else:
        log("  ★ 抽样 0 错误（注意：抽样不足以排除坏区，需全盘扫描）")
    k32.CloseHandle(h)
    return errs


# ============================ B. 文件可读性 + 零占位分析 ============================
def mode_files(drive):
    hr("B. 文件可读性抽检（每个文件 头/中/尾 三点）")
    try:
        names = sorted(os.listdir(drive))
    except Exception as e:
        log("  !! 无法枚举目录: %s" % e)
        return None
    files = [(n, os.path.getsize(os.path.join(drive, n))) for n in names
             if os.path.isfile(os.path.join(drive, n))]
    if not files:
        log("  (目录为空)")
        return []
    log("  文件总数 %d，合计 %.2f GiB" % (len(files), sum(s for _, s in files) / 2**30))

    bad = []
    checked = 0
    t0 = time.time()
    for n, sz in files:
        p = os.path.join(drive, n)
        if sz == 0:
            pts = [0]
        elif sz <= 3 * 1024 * 1024:
            pts = [0, max(0, sz - 65536)]
        else:
            pts = [0, sz // 2, max(0, sz - 65536)]
        for off in pts:
            try:
                with open(p, "rb") as f:
                    f.seek(off)
                    buf = f.read(65536)
                if len(buf) < 512 and sz > 0:
                    raise IOError("短读 %d 字节 (期望位置 %d)" % (len(buf), off))
                checked += 1
            except Exception as e:
                bad.append((n, off, str(e)))
                log("  !! 读失败  %-24s 偏移 %-12d : %s" % (n, off, e))
    log("  抽读点 %d 个，失败 %d 个，耗时 %.1fs" % (checked, len(bad), time.time() - t0))
    if bad:
        log("  ★ 存在不可读位置 —— 疑似物理坏块命中")
    else:
        log("  ★ 所有文件头/中/尾均可正常读取")

    # 零内容占位分析
    hr("B2. 零内容占位文件分析（区分「数据丢失」与「循环录像残留」）")
    zeros, partial, full = [], [], []
    for n, sz in files:
        p = os.path.join(drive, n)
        nz = 0
        tot = 0
        try:
            with open(p, "rb") as f:
                for frac in (0.0, 0.25, 0.5, 0.75, 0.999):
                    f.seek(int(sz * frac))
                    b = f.read(1 << 20)
                    if not b:
                        break
                    nz += len(b) - b.count(0)
                    tot += len(b)
        except Exception:
            continue
        if tot == 0:
            continue
        if nz == 0:
            zeros.append((n, sz))
        elif nz == tot:
            full.append((n, sz))
        else:
            partial.append((n, sz, nz * 100 // tot))
    log("  完全有数据 : %d 个 (%.2f GiB)" % (len(full), sum(s for _, s in full) / 2**30))
    log("  部分有数据 : %d 个" % len(partial))
    for n, sz, pct in partial[:12]:
        log("      %-26s %8.0f MB  非零 %d%%" % (n, sz / 1048576, pct))
    log("  全零占位   : %d 个 (%.2f GiB)  <- 可回收空间"
        % (len(zeros), sum(s for _, s in zeros) / 2**30))
    for n, sz in zeros[:12]:
        log("      %-26s %8.0f MB" % (n, sz / 1048576))
    if len(zeros) > 12:
        log("      ... 其余 %d 个略" % (len(zeros) - 12))
    return bad


# ============================ C. 写回读一致性 ============================
def mode_write(drive):
    hr("C. 写通道 + 写后回读逐字节比对（唯一有效判据）")
    path = os.path.join(drive, TEST_NAME)
    size = TEST_MB * 1024 * 1024
    x = 0x12345678
    pattern = b""
    while len(pattern) < 4096:
        x = (1103515245 * x + 12345) & 0xFFFFFFFF
        pattern += x.to_bytes(4, "little")
    block = (pattern * (size // len(pattern) + 1))[:size]

    try:
        with open(path, "wb") as f:
            f.write(block)
        log("  已写入测试文件 %d MB -> %s" % (TEST_MB, path))
    except Exception as e:
        log("  !! 写入失败: %s" % e)
        return False

    t0 = time.time()
    try:
        with open(path, "rb") as f:
            got = f.read()
    except Exception as e:
        log("  !! 回读失败: %s" % e)
        try:
            os.remove(path)
        except Exception:
            pass
        return False
    log("  回读耗时 %.1fs，读到 %d 字节" % (time.time() - t0, len(got)))

    diff = 0
    if len(got) != len(block):
        log("  ★ 长度不一致: 写 %d / 读 %d" % (len(block), len(got)))
        diff = -1
    else:
        for i in range(0, len(block), 4096):
            if got[i:i + 4096] != block[i:i + 4096]:
                diff += 1
                if diff <= 5:
                    log("  !! 差异块 @ 偏移 %d" % i)
    try:
        os.remove(path)
        log("  测试文件已删除")
    except Exception as e:
        log("  (测试文件删除失败: %s)" % e)

    if diff == 0:
        log("  ★ 写后回读逐字节完全一致 -> 写通道正常")
        return True
    log("  ★ 回读存在差异 -> 写通道异常")
    return False


# ============================ D. 文件系统 ============================
def mode_fs(drive):
    hr("D. 文件系统与卷状态")
    import subprocess
    # 盘符必须是无尾反斜杠形式，否则报「无效参数」且退出码与"发现错误"撞车
    vol = drive.rstrip("\\").rstrip(":")
    vol = (vol + ":") if vol else "C:"
    try:
        r = subprocess.run(["chkdsk", vol], capture_output=True, timeout=1800)
        out = r.stdout.decode("gbk", errors="replace")
        for line in out.splitlines():
            s = line.strip()
            if s:
                log("  chkdsk| " + s)
        log("  chkdsk 退出码: %d  (0=干净, 1=已修复, 2=需安排重启, 3=发现错误未修复)"
            % r.returncode)
        if "磁盘空间不足" in out:
            log("  ★★ 关键线索：磁盘空间不足导致无法修复 —— 先清理占位文件释放空间再重跑 /f")
        return r.returncode, out
    except subprocess.TimeoutExpired:
        log("  !! chkdsk 超时（1800s）—— 介质可能存在重试卡死")
        return -1, ""
    except Exception as e:
        log("  !! chkdsk 执行异常: %s" % e)
        return -2, ""


def main():
    ap = argparse.ArgumentParser(description="存储介质健康体检（通用）")
    ap.add_argument("--mode", choices=["raw", "file", "all"], default="file")
    ap.add_argument("--disk", type=int, default=1)
    ap.add_argument("--drive", default="D:")
    ap.add_argument("--samples", type=int, default=300)
    ap.add_argument("--bench-mb", type=int, default=32)
    args = ap.parse_args()

    log("=" * 74)
    log("  存储介质健康体检 v1  |  %s" % time.strftime("%Y-%m-%d %H:%M:%S"))
    log("  目标: PhysicalDrive%d / %s" % (args.disk, args.drive))
    log("  判定口径: 独立取证，不继承任何历史卡结论")
    log("=" * 74)

    v = {}
    if args.mode in ("raw", "all"):
        v["A"] = mode_raw(args.disk, args.samples, args.bench_mb)
    if args.mode in ("file", "all"):
        v["B"] = mode_files(args.drive)
        v["C"] = mode_write(args.drive)
        v["D"] = mode_fs(args.drive)

    log("")
    log("=" * 74)
    log("  体检汇总")
    log("=" * 74)
    if "A" in v:
        log("  A 裸读抽样     : %s" % ("0 错误" if not v["A"] else "%d 处错误" % len(v["A"])))
    if "B" in v:
        log("  B 文件可读性   : %s" % ("全部可读" if not v["B"] else "%d 处不可读" % len(v["B"])))
    if "C" in v:
        log("  C 写回读一致性 : %s" % ("完全一致" if v["C"] else "存在差异/失败"))
    if "D" in v:
        log("  D chkdsk 退出码 : %d" % v["D"][0])
    log("")
    log("  提醒：判定坏块需另跑 card_full_scan_v1.py 做全盘顺序裸读")
    log("")
    log("DONE")


if __name__ == "__main__":
    main()
