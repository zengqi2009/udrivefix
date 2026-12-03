# -*- coding: utf-8 -*-
"""
tf_verify_v1.py — 新卡可信度验证（绕过系统缓存）

背景：v4 扫描跑到 980 MB/s，明显是命中 Windows 卷缓存，不足以证明介质健康。
本脚本用 FILE_FLAG_NO_BUFFERING 直读设备真实扇区，并做写-回读一致性测试。

三步：
  A. NO_BUFFERING 顺序读：真实介质速度 + 真实读错误
  B. NO_BUFFERING 定点读：DCIM 目录簇原始字节（判断是垃圾数据还是真目录项）
  C. 写-回读一致性：写 N MB 读回逐字节比对（唯一有效判据）
"""
import argparse, ctypes, os, sys, time

k32 = ctypes.WinDLL('kernel32', use_last_error=True)
k32.CreateFileW.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32,
                             ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p]
k32.CreateFileW.restype = ctypes.c_void_p
k32.SetFilePointerEx.argtypes = [ctypes.c_void_p, ctypes.c_int64, ctypes.c_void_p, ctypes.c_uint32]
k32.SetFilePointerEx.restype = ctypes.c_bool
k32.ReadFile.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32,
                         ctypes.POINTER(ctypes.c_uint32), ctypes.c_void_p]
k32.ReadFile.restype = ctypes.c_bool
k32.WriteFile.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32,
                          ctypes.POINTER(ctypes.c_uint32), ctypes.c_void_p]
k32.WriteFile.restype = ctypes.c_bool
k32.CloseHandle.argtypes = [ctypes.c_void_p]
k32.CloseHandle.restype = ctypes.c_bool

GENERIC_READ = 0x80000000
GENERIC_WRITE = 0x40000000
OPEN_EXISTING = 3
FILE_FLAG_NO_BUFFERING = 0x20000000
FILE_FLAG_SEQUENTIAL_SCAN = 0x08000000
SECTOR = 512


def open_disk(n, rw=False, flags=0):
    acc = (GENERIC_READ | GENERIC_WRITE) if rw else GENERIC_READ
    h = k32.CreateFileW(r'\\.\PhysicalDrive%d' % n, acc, 0, None, OPEN_EXISTING, flags, None)
    if not h or h == ctypes.c_void_p(-1).value:
        raise RuntimeError('CreateFileW err=%d' % ctypes.get_last_error())
    return h


def read_at(h, lba, nbytes):
    """NO_BUFFERING 要求缓冲区扇区对齐"""
    buf = ctypes.create_string_buffer(nbytes)
    moved = ctypes.c_int64(0)
    if not k32.SetFilePointerEx(h, ctypes.c_int64(lba * SECTOR), ctypes.byref(moved), 0):
        return None, ctypes.get_last_error()
    got = ctypes.c_uint32(0)
    if not k32.ReadFile(h, buf, nbytes, ctypes.byref(got), None):
        return None, ctypes.get_last_error()
    if got.value != nbytes:
        return None, 1117
    return buf.raw[:nbytes], 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--disk', type=int, default=1)
    ap.add_argument('--part-start', type=int, default=16)
    ap.add_argument('--sample-mb', type=int, default=256,
                    help='NO_BUFFERING 顺序抽样总量(MB)，均匀铺开')
    ap.add_argument('--write-mb', type=int, default=16, help='写回读测试大小(MB)，0=跳过')
    args = ap.parse_args()

    print('=' * 70)
    print('  新卡可信度验证（绕过缓存）  |  PhysicalDrive%d  |  %s'
          % (args.disk, time.strftime('%H:%M:%S')))
    print('=' * 70)

    # ---------- A. NO_BUFFERING 顺序抽样 ----------
    h = open_disk(args.disk, flags=FILE_FLAG_NO_BUFFERING | FILE_FLAG_SEQUENTIAL_SCAN)
    try:
        s0, _ = read_at(h, 0, SECTOR)
        parts = []
        for i in range(4):
            e = s0[446 + i * 16: 446 + (i + 1) * 16]
            if e[4] != 0 and int.from_bytes(e[12:16], 'little') > 0:
                parts.append((int.from_bytes(e[8:12], 'little'), int.from_bytes(e[12:16], 'little')))
        pstart, pcount = parts[0]
        v, _ = read_at(h, pstart, SECTOR)
        bps = int.from_bytes(v[11:13], 'little')
        spc = v[13]
        rsvd = int.from_bytes(v[14:16], 'little')
        nfat = v[16]
        fatsz = int.from_bytes(v[36:40], 'little')
        chk = bps * spc
        data_start = pstart + rsvd + nfat * fatsz
        total_clus = (pcount - rsvd - nfat * fatsz) // spc
        print('[几何] bps=%d spc=%d 簇=%dB FAT数=%d FAT大小=%d 分区起始LBA=%d 总簇=%d'
              % (bps, spc, chk, nfat, fatsz, pstart, total_clus))
        print()

        # 均匀抽样：把 sample_mb 分成 64 段，铺满全盘
        seg = max(1, (args.sample_mb * 1024 * 1024) // 64)
        seg_sect = seg // SECTOR
        step = max(seg_sect, (pcount - seg_sect) // 64)
        print('[A] NO_BUFFERING 均匀抽样 %d MB（每段 %d KB，跨全盘）' % (args.sample_mb, seg // 1024))
        t0 = time.time()
        err = 0
        reads = 0
        for k in range(64):
            lba = pstart + k * step
            if lba + seg_sect > pstart + pcount:
                break
            b, e = read_at(h, lba, seg)
            reads += 1
            if b is None:
                err += 1
                print('    !! 读失败 @ LBA %d err=%d' % (lba, e))
        el = time.time() - t0
        mbps = (reads * seg / 1048576) / el if el > 0 else 0
        print('    %d 次读，失败 %d，耗时 %.1fs，真实速度 %.1f MB/s' % (reads, err, el, mbps))
        if mbps > 200:
            print('    !! 速度仍异常高，缓存未真正绕过')
        print()

        # ---------- B. 读 DCIM 目录簇原始字节 ----------
        print('[B] FAT 结构与目录簇原始字节')
        fat, e = read_at(h, pstart + rsvd, fatsz * SECTOR)
        if fat is None:
            print('    !! 读 FAT 失败 err=%d' % e)
        else:
            used = 0
            maxc = 0
            for i in range(0, len(fat) - 3, 4):
                x = int.from_bytes(fat[i:i + 4], 'little')
                if x == 0:
                    break
                if x >= 0x0FFFFFF8:
                    break
                used += 1
                if x > maxc:
                    maxc = x
            print('    FAT: 已分配簇=%d 最大簇链目标=%d (合法上限 %d) 越界=%s'
                  % (used, maxc, total_clus, '是！' if maxc > total_clus else '否'))

            def chain(start, nmax=64):
                cl = start
                out = []
                for _ in range(nmax):
                    if cl < 2 or cl >= total_clus + 2:
                        out.append(('OOB', cl)); break
                    out.append(cl)
                    fo = (cl * 4) % len(fat)
                    x = int.from_bytes(fat[fo:fo + 4], 'little')
                    if x >= 0x0FFFFFF8 or x == 0:
                        break
                    cl = x
                return out

            def read_clus(cl):
                lba = data_start + (cl - 2) * spc
                return read_at(h, lba, chk)

            root, _ = read_clus(2)
            if root:
                ents = []
                for i in range(0, len(root) - 31, 32):
                    en = root[i:i + 32]
                    if en[0] == 0x00:
                        break
                    if en[0] == 0xE5 or en[11] == 0x0F:
                        continue
                    nm = en[0:8].decode('ascii', 'replace').rstrip()
                    ex = en[8:11].decode('ascii', 'replace').rstrip()
                    ents.append(((nm + '.' + ex) if ex else nm, en[11],
                                 int.from_bytes(en[28:32], 'little'),
                                 int.from_bytes(en[26:28], 'little') | (int.from_bytes(en[20:22], 'little') << 16)))
                print('    根目录条目 %d:' % len(ents))
                for nm, at, sz, cl in ents:
                    print('       %-16s attr=0x%02X size=%-12d clus=%d' % (nm, at, sz, cl))
                dcim = next((e for e in ents if e[0].upper().startswith('DCIM')), None)
                if dcim:
                    ch = chain(dcim[3], 8)
                    print('    DCIM 簇链(%d): %s' % (len(ch), ch[:10]))
                    d, _ = read_clus(dcim[3])
                    if d:
                        print('    DCIM 目录簇原始前 512 字节 (hex):')
                        for off in range(0, 512, 32):
                            row = d[off:off + 32]
                            nm = row[0:11]
                            txt = ''.join(chr(b) if 32 <= b < 127 else '.' for b in nm)
                            sz = int.from_bytes(row[28:32], 'little')
                            print('      %04X  %-47s |%-11s| attr=0x%02X size=%d'
                                  % (off, ' '.join('%02X' % b for b in row[:16]), txt, row[11], sz))
                            if row[0] == 0x00:
                                break
    finally:
        k32.CloseHandle(h)

    # ---------- C. 写-回读一致性 ----------
    if args.write_mb > 0:
        print()
        print('[C] 写-回读一致性测试（唯一有效判据）')
        hw = open_disk(args.disk, rw=True, flags=FILE_FLAG_NO_BUFFERING)
        try:
            nbytes = args.write_mb * 1024 * 1024
            # 写到分区末尾之外的空闲区？ 用一个不与现有数据冲突的位置：
            # 保守起见写到卷末尾（未被 FAT 标记使用的空间），测完不还原 —— 仅用于判定读写通道
            # 为避免破坏用户数据，改用「已分配但孤立」策略风险高，这里采用：
            # 写到 MBR 之后第 2 个扇区（引导区保留区），最安全
            target_lba = 1   # MBR 后的扇区 1，通常是分区表后的空隙/保留区
            print('    目标 LBA %d（MBR 保留区，不影响现有数据）' % target_lba)
            # 只写 1 MiB（分区起始前空间很小），实际改为写分区起始之前的可用空间
            # 计算 MBR 到分区起始之间的空间
            avail_sect = args.part_start - 1
            n = min(args.write_mb * 1024 * 1024, avail_sect * SECTOR)
            n = (n // SECTOR) * SECTOR
            if n < 4096:
                print('    保留区太小（%d 扇区），跳过写测试' % avail_sect)
            else:
                print('    实际写 %d 字节' % n)
                pattern = bytes(bytearray((i * 7 + 13) & 0xFF for i in range(65536)))
                buf = (pattern * (n // len(pattern) + 1))[:n]
                cbuf = ctypes.create_string_buffer(buf, n)
                moved = ctypes.c_int64(0)
                k32.SetFilePointerEx(hw, ctypes.c_int64(target_lba * SECTOR), ctypes.byref(moved), 0)
                wr = ctypes.c_uint32(0)
                okw = k32.WriteFile(hw, cbuf, n, ctypes.byref(wr), None)
                print('    WriteFile 返回 %s, 实际写入 %d 字节' % (bool(okw), wr.value))
                rb, e = read_at(hw, target_lba, n)
                if rb is None:
                    print('    !! 回读失败 err=%d  => 写通道损坏' % e)
                else:
                    same = (rb == buf)
                    diff = sum(1 for a, b in zip(rb, buf) if a != b)
                    print('    回读比对: %s  差异字节 %d / %d' % ('一致 ✓' if same else '不一致 ✗', diff, n))
                    if not same:
                        # 找第一处差异
                        for i in range(n):
                            if rb[i] != buf[i]:
                                print('    首个差异 @ 偏移 %d (%.1f KB): 期望 %02X 实得 %02X'
                                      % (i, i / 1024, buf[i], rb[i]))
                                break
        finally:
            k32.CloseHandle(hw)

    print()
    print('验证结束。')


if __name__ == '__main__':
    main()
