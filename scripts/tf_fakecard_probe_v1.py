# -*- coding: utf-8 -*-
"""
tf_fakecard_probe_v1.py — 假卡（扩容卡）取证

思路：假卡的典型特征是
  1) FAT 表里的簇链指向超出真实容量的区域
  2) 目录项里出现大量同名、声称超大的文件（本次实证：A1 x1470 声称 879MB）
  3) 实际读取这些文件时数据是重复/垃圾/全零
本脚本在**只读**前提下做三件事：
  A. 读 MBR/VBR 拿几何（带自检）
  B. 读 FAT 表，统计被占用的簇数 / 声称总容量
  C. 读 DCIM 目录项原始字节，逐条解析出 (名字, 属性, 声称大小, 起始簇)
     并对其中声称最大的若干条做实际读取，验证是否与声称一致
"""
import argparse, ctypes, os, struct, sys, time

k32 = ctypes.WinDLL('kernel32', use_last_error=True)
k32.CreateFileW.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32,
                             ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p]
k32.CreateFileW.restype = ctypes.c_void_p
k32.SetFilePointerEx.argtypes = [ctypes.c_void_p, ctypes.c_int64, ctypes.c_void_p, ctypes.c_uint32]
k32.SetFilePointerEx.restype = ctypes.c_bool
k32.ReadFile.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32,
                         ctypes.POINTER(ctypes.c_uint32), ctypes.c_void_p]
k32.ReadFile.restype = ctypes.c_bool
k32.CloseHandle.argtypes = [ctypes.c_void_p]
k32.CloseHandle.restype = ctypes.c_bool

GENERIC_READ = 0x80000000
OPEN_EXISTING = 3
SECTOR = 512


def open_disk(n):
    h = k32.CreateFileW(r'\\.\PhysicalDrive%d' % n, GENERIC_READ, 0, None, OPEN_EXISTING, 0, None)
    if not h or h == ctypes.c_void_p(-1).value:
        raise RuntimeError('CreateFileW failed err=%d' % ctypes.get_last_error())
    return h


def read_at(h, lba, nbytes):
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


def parse_dir_entries(buf, base_clus):
    """解析一个目录簇（8192字节）里的 32 字节 FAT32 目录项"""
    out = []
    for i in range(0, len(buf) - 31, 32):
        e = buf[i:i + 32]
        if e[0] == 0x00:
            break
        if e[0] == 0xE5:
            continue
        attr = e[11]
        if attr == 0x0F:      # LFN 片段，跳过
            continue
        name = e[0:8].decode('ascii', 'replace').rstrip()
        ext = e[8:11].decode('ascii', 'replace').rstrip()
        sname = (name + ('.' + ext if ext else ''))
        size = int.from_bytes(e[28:32], 'little')
        clus = int.from_bytes(e[26:28], 'little') | (int.from_bytes(e[20:22], 'little') << 16)
        out.append(dict(off=i, name=sname, attr=attr, size=size, clus=clus))
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--disk', type=int, default=1)
    ap.add_argument('--root-clus', type=int, default=2, help='根目录簇号')
    args = ap.parse_args()

    h = open_disk(args.disk)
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
        totsec = int.from_bytes(v[32:36], 'little')
        chk = bps * spc
        data_start = pstart + rsvd + nfat * fatsz
        total_clus = (pcount - rsvd - nfat * fatsz) // spc
        print('几何: bps=%d spc=%d 簇=%d字节 FAT数=%d FAT大小=%d 分区起始LBA=%d' % (bps, spc, chk, nfat, fatsz, pstart))
        print('数据区起始LBA=%d  总簇数=%d (%.2f GiB)' % (data_start, total_clus, total_clus * chk / 2 ** 30))
        print()

        # --- 读 FAT 表，统计已分配簇 ---
        fat_lba = pstart + rsvd
        fat_bytes = fatsz * SECTOR
        fat, err = read_at(h, fat_lba, fat_bytes)
        if fat is None:
            print('!! 读 FAT 失败 err=%d' % err)
            return
        used = 0
        free = 0
        max_clus = 0
        for i in range(0, len(fat) - 3, 4):
            v4 = int.from_bytes(fat[i:i + 4], 'little')
            if v4 == 0:
                break
            if v4 & 0x0FFFFFFF == 0x0FFFFFF7:
                free += 1
            elif v4 >= 0x0FFFFFF8:
                break
            else:
                used += 1
                if v4 > max_clus:
                    max_clus = v4
        print('FAT 表统计: 已分配簇=%d  坏簇标记(0x0FFFFFF7)=%d  最大簇链目标=%d (合法上限 %d)'
              % (used, free, max_clus, total_clus))
        print('=> 越界簇链: %s' % ('是！存在簇号超出分区容量' if max_clus > total_clus else '否'))
        print()

        # --- 读根目录 -> DCIM -> 子目录原始项 ---
        def read_clus_chain(start_clus, max_clus_n=64):
            """沿 FAT 链读取簇"""
            clus = start_clus
            data = b''
            chain = []
            for _ in range(max_clus_n):
                if clus < 2 or clus >= total_clus + 2:
                    chain.append(('OOB', clus))
                    break
                lba = data_start + (clus - 2) * spc
                b, e = read_at(h, lba, chk)
                if b is None:
                    chain.append(('ERR', clus, e))
                    break
                data += b
                chain.append(clus)
                # 下一簇
                fo = (clus * 4) % fat_bytes
                v4 = int.from_bytes(fat[fo:fo + 4], 'little')
                if v4 >= 0x0FFFFFF8 or v4 == 0:
                    break
                clus = v4
            return data, chain

        root, rchain = read_clus_chain(args.root_clus)
        print('根目录簇链(%d簇): %s' % (len(rchain), rchain[:12]))
        ents = parse_dir_entries(root, args.root_clus)
        print('根目录条目 %d:' % len(ents))
        for e in ents:
            print('   %-16s attr=0x%02X size=%-12d clus=%d' % (e['name'], e['attr'], e['size'], e['clus']))
        dcim = next((e for e in ents if e['name'].upper() == 'DCIM'), None)
        if not dcim:
            print('无 DCIM，退出')
            return
        print()
        ddata, dchain = read_clus_chain(dcim['clus'], 8)
        print('DCIM 目录簇链(%d簇): %s' % (len(dchain), dchain))
        dents = parse_dir_entries(ddata, dcim['clus'])
        print('DCIM 原始条目 %d 条:' % len(dents))
        # 按名字分组统计
        from collections import Counter
        cnt = Counter(e['name'] for e in dents)
        print('  重名分布 (前10):')
        for nm, n in cnt.most_common(10):
            if n > 1:
                sizes = set(e['size'] for e in dents if e['name'] == nm)
                print('     %-16s x%-4d 声称大小集合=%s' % (nm, n, sorted(sizes)[:4]))
        print()

        # --- 验证：对声称最大的文件实际读取 ---
        big = sorted(dents, key=lambda e: -e['size'])[:3]
        print('=== 实际读取验证（声称最大的目录项）===')
        for e in big:
            lba = data_start + (e['clus'] - 2) * spc
            if e['clus'] < 2 or e['clus'] >= total_clus + 2:
                print('  %-16s 起始簇=%d 越界，无法读取（声称大小 %.2f GiB）'
                      % (e['name'], e['clus'], e['size'] / 2 ** 30))
                continue
            b, err = read_at(h, lba, min(chk, 4096))
            if b is None:
                print('  %-16s 起始簇=%d 读取失败 err=%d (声称 %.2f GiB)'
                      % (e['name'], e['clus'], err, e['size'] / 2 ** 30))
            else:
                z = b.count(0)
                print('  %-16s 起始簇=%d 读到 %d 字节 零字节占比=%.0f%%  声称 %.2f GiB'
                      % (e['name'], e['clus'], len(b), z * 100 // len(b), e['size'] / 2 ** 30))
                print('        前32字节: %s' % b[:32].hex(' '))
    finally:
        k32.CloseHandle(h)


if __name__ == '__main__':
    main()
