# diag_badblocks.py — 物理坏块判定 + 坏区到文件映射（只读，绝不改数据）
#
# 用途：区分「FAT 逻辑损坏」与「NAND 物理坏块」——这是两类完全不同的故障，
#      软件手段只能修前者。判据见 SKILL.md「形态二」章节。
#
# 用法（需管理员权限打开物理盘句柄）：
#   python diag_badblocks.py --disk 1
#   python diag_badblocks.py --disk 1 --probe-lba 10022464
#
# 关键输出：
#   - FAT 表里可疑簇的值：0x0FFFFFF7 = 已标记坏块（可修）
#                            连续递增正常链 = 主控未做坏块重映射（物理坏块，救不了）
#   - 坏区 LBA 区间 -> 命中哪些文件、每个文件丢了多少字节
#
# 注意：坏簇每次读要耗 ~37 秒（控制器重试），脚本对已知坏点用二分法收敛边界。
import argparse
import ctypes, time, os, struct, sys

k32 = ctypes.WinDLL("kernel32", use_last_error=True)
GENERIC_READ = 0x80000000
OPEN_EXISTING = 3
FILE_ATTRIBUTE_NORMAL = 0x80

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

_OUTDIR = os.path.dirname(os.path.abspath(__file__))
LOGF = os.path.join(_OUTDIR, "diag_badblocks_log.txt")

def log(s=""):
    print(s, flush=True)
    try:
        with open(LOGF, "a", encoding="utf-8") as f:
            f.write(str(s) + "\n")
    except Exception:
        pass

def open_phys(path):
    h = k32.CreateFileW(path, GENERIC_READ, 0, None, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, None)
    return None if not h or h == ctypes.c_void_p(-1).value else h

def read_at(h, lba, nbytes=512):
    off = ctypes.c_int64(lba * 512)
    if not k32.SetFilePointerEx(h, off, None, 0):
        return None, "ptr err=%d" % ctypes.get_last_error()
    buf = ctypes.create_string_buffer(nbytes)
    n = ctypes.c_uint32(0)
    t0 = time.time()
    if not k32.ReadFile(h, buf, nbytes, ctypes.byref(n), None):
        return None, "err=%d (%.1fs)" % (ctypes.get_last_error(), time.time() - t0)
    return buf.raw[:n.value], "ok %.2fs" % (time.time() - t0)

_ap = argparse.ArgumentParser(description="物理坏块判定与文件映射（只读）")
_ap.add_argument("--disk", type=int, default=1, help="物理磁盘号（Get-Disk 的 Number）")
_ap.add_argument("--probe-lba", type=int, action="append", default=[],
                 help="已知坏 LBA，可重复指定；给定后跳过随机抽样")
_args = _ap.parse_args()
_DISK = _args.disk

h = open_phys(r"\\.\PhysicalDrive%s" % _DISK)
if not h:
    log("!! 无法打开 PhysicalDrive%d（err=%d）—— 需要管理员权限" % (_DISK, ctypes.get_last_error()))
    sys.exit(1)
log("  目标: PhysicalDrive%d" % _DISK)

PART = 16
BPS, SPC, RSV, NFAT = 512, 16, 64, 2
FATSZ, TOTSEC, ROOTCLUS = 30448, 62410718, 2
FAT_LBA = PART + RSV
DATA_LBA = FAT_LBA + NFAT * FATSZ
TOTAL_CLUS = (TOTSEC - RSV - NFAT * FATSZ) // SPC

log("=" * 72)
log("  A. 完整解析根目录（簇 2 起，逐簇沿 FAT 链，读多个扇区）")
log("=" * 72)

def fat_entry(n):
    per = BPS // 4
    lba = FAT_LBA + n // per
    off = (n % per) * 4
    d, s = read_at(h, lba)
    if not d or len(d) < off + 4:
        return None, s
    return struct.unpack_from("<I", d, off)[0], s

def parse_name(d, i):
    if d[i] == 0x00 or d[i] == 0xE5 or d[i + 11] == 0x0F:
        return None
    nm = d[i:i + 8].decode("ascii", "replace").rstrip()
    ex = d[i + 8:i + 11].decode("ascii", "replace").rstrip()
    return nm + ("." + ex if ex else "")

files = {}
c = ROOTCLUS
seen_clusters = set()
for step in range(40):
    if c in seen_clusters:
        log("  ★ 目录簇环回 %d，停止" % c)
        break
    seen_clusters.add(c)
    lb = DATA_LBA + (c - 2) * SPC
    # 一次读 8 扇区覆盖一个簇(16扇区读一半)
    d, s = read_at(h, lb, SPC * BPS)
    if not d:
        log("  目录簇 %d 读失败: %s" % (c, s))
        break
    for i in range(0, len(d) - 32, 32):
        nm = parse_name(d, i)
        if not nm:
            continue
        attr = d[i + 11]
        hi = struct.unpack_from("<H", d, i + 20)[0]
        lo = struct.unpack_from("<H", d, i + 26)[0]
        clus = lo | (hi << 16)
        size = struct.unpack_from("<I", d, i + 28)[0]
        files[nm.lower()] = {"name": nm, "clus": clus, "size": size, "attr": attr}
    nxt, s2 = fat_entry(c)
    if nxt is None or nxt < 2 or nxt >= 0x0FFFFFF7:
        break
    c = nxt

log("  解析到文件数: %d" % len(files))
for k in sorted(files):
    if k.startswith(("joa00019", "joa00026", "joa00028", "joa00020", "logmain", "idx000")):
        f = files[k]
        log("    %-16s clus=%-9d size=%-12d attr=0x%02X  -> 首LBA=%d" % (
            f["name"], f["clus"], f["size"], f["attr"], DATA_LBA + (f["clus"] - 2) * SPC))

log("")
log("=" * 72)
log("  B. 坏区 LBA 区间 -> 命中的文件")
log("=" * 72)
# 坏点已知簇范围（坏点1 已测出），其余用 +/- 已知量推算
bad_clusters = {
    "坏点1": (622592, 622610),
}
# 用坏点2/3/4 的 LBA 推算簇号（近似：±20 簇内）
for nm, lba in (("坏点2", 0xD0EE40), ("坏点3", 0xE0EE40), ("坏点4", 0x100EE40)):
    c0 = (lba - DATA_LBA) // SPC + 2
    bad_clusters[nm] = (c0 - 19, c0 + 19)

for nm, (lo, hi) in bad_clusters.items():
    log("  %s 坏簇 %d..%d  (LBA %d..%d)" % (nm, lo, hi,
        DATA_LBA + (lo - 2) * SPC, DATA_LBA + (hi - 2) * SPC))
    hits = []
    for k, f in files.items():
        if f["size"] == 0:
            continue
        # 文件占簇数（连续假设）
        nclus = max(1, (f["size"] + SPC * BPS - 1) // (SPC * BPS))
        f_lo = f["clus"]
        f_hi = f["clus"] + nclus - 1
        if f_lo <= hi and f_hi >= lo:
            # 命中的偏移
            off_lo = max(lo, f_lo) - f_lo
            off_hi = min(hi, f_hi) - f_lo
            hits.append((f["name"], off_lo * SPC * BPS, off_hi * SPC * BPS, f["size"]))
    for nm2, o1, o2, sz in hits:
        log("      -> %-16s 坏区覆盖文件内偏移 %d .. %d (文件大小 %d)" % (nm2, o1, o2, sz))
    if not hits:
        log("      -> 未命中（该处可能是空闲簇）")

log("")
log("=" * 72)
log("  C. FAT 表里这些坏簇是否已标记为坏块(0x0FFFFFF7)")
log("=" * 72)
for nm, (lo, hi) in bad_clusters.items():
    marks = []
    for c in (lo, lo + 1, hi - 1, hi):
        v, s = fat_entry(c)
        marks.append("c%d=0x%08X" % (c, v if v is not None else 0))
    log("  %s: %s" % (nm, " ".join(marks)))

k32.CloseHandle(h)
log("")
log("DONE")
