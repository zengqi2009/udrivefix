# card_full_scan_v1.py — 存储介质全盘顺序裸读扫描（判定坏块的唯一可靠手段）
#
# 为什么必须全盘扫描：
#   坏区可能只有 19 个簇（约 10 KB）。300 点随机抽样命中概率极低，
#   **抽样全过 ≠ 没有坏块**。2026-12-03 实测：一张有 4 处成片坏区的卡，
#   60 点随机抽样 0 失败 —— 必须全盘顺序裸读才能定性。
#
# 用法（需管理员；裸盘句柄独占，同一时刻只能有一个扫描在跑）：
#   python card_full_scan_v1.py --disk 1
#   python card_full_scan_v1.py --disk 1 --chunk-sectors 512
#
# 只读保证：全程仅以 GENERIC_READ 打开物理盘，绝不写入介质。
#
# ⚠️ 长任务必须脱离父进程（父进程超时/被杀会连带杀掉提权子进程）。
#    用配套的 card_full_scan_runner_v1.py 通过计划任务（SYSTEM）启动。
import argparse, ctypes, os, sys, time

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
LOGF = os.path.join(OUTDIR, "card_full_scan_v1_log.txt")


def log(s=""):
    print(s, flush=True)
    try:
        with open(LOGF, "a", encoding="utf-8") as f:
            f.write(str(s) + "\n")
    except Exception:
        pass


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


def disk_total_bytes(disk):
    IOCTL_DISK_GET_LENGTH_INFO = 0x00074004

    class _LI(ctypes.Structure):
        _fields_ = [("Length", ctypes.c_int64),
                    ("AlignmentRequirement", ctypes.c_uint32),
                    ("PartitionLength", ctypes.c_uint64)]
    try:
        h = k32.CreateFileW(r"\\.\PhysicalDrive%d" % disk, 0, 0, None,
                             OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, None)
        if not h or h == INVALID_HANDLE:
            return 0
        info = _LI()
        ret = ctypes.c_int32()
        ok = ctypes.windll.kernel32.DeviceIoControl(
            ctypes.c_void_p(h), IOCTL_DISK_GET_LENGTH_INFO, None, 0,
            ctypes.byref(info), ctypes.sizeof(info), ctypes.byref(ret), None)
        k32.CloseHandle(h)
        return int(info.Length) if ok else 0
    except Exception:
        return 0


def cluster(sorted_lbas, gap=16):
    out = []
    if not sorted_lbas:
        return out
    s = p = sorted_lbas[0]
    for i in sorted_lbas[1:]:
        if i <= p + gap:
            p = i
        else:
            out.append((s, p))
            s = p = i
    out.append((s, p))
    return out


def main():
    ap = argparse.ArgumentParser(description="全盘顺序裸读扫描（只读）")
    ap.add_argument("--disk", type=int, default=1)
    ap.add_argument("--chunk-sectors", type=int, default=512,
                    help="每批扇区数（512 = 256KB）")
    args = ap.parse_args()

    h = open_phys(args.disk)
    if not h:
        return 1
    total_bytes = disk_total_bytes(args.disk)
    if not total_bytes:
        total_bytes = 31247564800
    total_lba = total_bytes // 512

    log("=" * 74)
    log("  全盘顺序裸读扫描 v1  |  PhysicalDrive%d  |  %s"
        % (args.disk, time.strftime("%Y-%m-%d %H:%M:%S")))
    log("  容量 %.2f GiB (%d 扇区)  每批 %d 扇区" %
        (total_bytes / 2**30, total_lba, args.chunk_sectors))
    log("  只读模式，不改写介质")
    log("=" * 74)

    errors = []
    cs = args.chunk_sectors
    lba = 0
    scanned = 0
    t0 = time.time()
    nxt = 500 * 1024 * 1024
    while lba < total_lba:
        n = min(cs, total_lba - lba)
        d, s = read_at(h, lba, n * 512)
        if not d:
            errors.append((lba, s))
            log("  !! 读失败 @ LBA %d : %s" % (lba, s))
            # 降到 512 字节粒度定位
            for k in range(n):
                d2, s2 = read_at(h, lba + k, 512)
                if not d2:
                    errors.append((lba + k, s2))
        scanned += n
        if scanned * 512 >= nxt:
            el = time.time() - t0
            log("    ... %6.2f GiB / %.2f GiB  (%.1f MB/s)  错误 %d"
                % (scanned * 512 / 2**30, total_lba * 512 / 2**30,
                   scanned * 512 / 1048576 / max(el, 0.001), len(errors)))
            nxt += 500 * 1024 * 1024
        lba += n

    el = time.time() - t0
    log("")
    log("  扫描完成: %d 扇区 (%.2f GiB), 耗时 %.0fs (%.1f MB/s), 读错误 %d 处"
        % (scanned, scanned * 512 / 2**30, el,
           scanned * 512 / 1048576 / max(el, 0.001), len(errors)))
    k32.CloseHandle(h)

    log("")
    log("  读错误明细:")
    if errors:
        for l, s in sorted(set(errors))[:60]:
            log("    LBA %-12d %s" % (l, s))
        log("  错误聚类:")
        for lo, hi in cluster(sorted(set(l for l, _ in errors))):
            log("    LBA %d .. %d  (跨度 %d 扇区 = %.1f KB)"
                % (lo, hi, hi - lo + 1, (hi - lo + 1) * 512 / 1024))
        log("  ★ 判定：存在物理不可读区域（坏块），介质不健康")
    else:
        log("    无")
        log("  ★ 判定：全盘 0 读错误，介质物理层健康")
    log("")
    log("DONE")
    return 0


if __name__ == "__main__":
    sys.exit(main())
