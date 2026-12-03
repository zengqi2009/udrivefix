# -*- coding: utf-8 -*-
"""
tf_layout_probe_v1.py — 卡上真实布局测绘（只读）

目的：搞清 "55 aa" 数据与真实数据的分布
  - 分区表声称 type=0x0C 起始 LBA=16
  - 但 LBA16 处读到的是 "eb 58 90 4d MSDOS5.0"（厂商 boot 区），不是 FAT32 VBR
  - 需确认真实 VBR 在哪、引导区有多大、真实数据区在哪
输出：分区表逐项、0-512 扇区 hex 扫描找 VBR 签名 "FAT32   "
"""
import ctypes, os, struct, sys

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

NO_BUFFERING = 0x20000000
SECTOR = 512


def read_at(h, lba, n):
    buf = ctypes.create_string_buffer(n)
    moved = ctypes.c_int64(0)
    if not k32.SetFilePointerEx(h, ctypes.c_int64(lba * SECTOR), ctypes.byref(moved), 0):
        return None, ctypes.get_last_error()
    got = ctypes.c_uint32(0)
    if not k32.ReadFile(h, buf, n, ctypes.byref(got), None):
        return None, ctypes.get_last_error()
    if got.value != n:
        return None, 1117
    return buf.raw[:n], 0


def main():
    disk = int(sys.argv[1]) if len(sys.argv) > 1 else 1
    h = k32.CreateFileW(r'\\.\PhysicalDrive%d' % disk, 0x80000000, 0, None, 3, NO_BUFFERING, None)
    if not h or h == ctypes.c_void_p(-1).value:
        print('open fail err=%d' % ctypes.get_last_error())
        return
    try:
        print('=' * 68)
        print('  卡上布局测绘（只读）  PhysicalDrive%d' % disk)
        print('=' * 68)

        s0, _ = read_at(h, 0, SECTOR)
        print('[1] MBR 分区表（4 项全列）')
        for i in range(4):
            e = s0[446 + i * 16: 446 + (i + 1) * 16]
            if e[4] == 0:
                print('    #%d: 空' % i)
                continue
            print('    #%d: boot=0x%02X type=0x%02X 起始LBA=%d 扇区数=%d (%.2f GiB) 结束LBA=%d'
                  % (i, e[0], e[4], int.from_bytes(e[8:12], 'little'),
                     int.from_bytes(e[12:16], 'little'),
                     int.from_bytes(e[12:16], 'little') * 512 / 2 ** 30,
                     int.from_bytes(e[8:12], 'little') + int.from_bytes(e[12:16], 'little') - 1))
        print('    MBR 签名: %s' % s0[510:512].hex(' '))
        print()

        # 扫前 8192 扇区找 VBR
        print('[2] 前 8192 扇区扫描：找 FAT32 VBR / MSDOS 引导签名')
        hits = []
        chunk = 64 * SECTOR
        for base in range(0, 8192, 64):
            b, e = read_at(h, base, chunk)
            if b is None:
                print('    读失败 @LBA%d err=%d' % (base, e))
                continue
            for off in range(0, len(b) - SECTOR, SECTOR):
                sec = b[off:off + SECTOR]
                lba = base + off // SECTOR
                fs = sec[82:90]
                if fs.startswith(b'FAT32') or fs.startswith(b'FAT1') or fs.startswith(b'EXFAT'):
                    hits.append((lba, fs.decode('ascii', 'replace').strip('\x00 ')))
                elif sec[3:11] == b'MSDOS5.0':
                    hits.append((lba, 'MSDOS5.0'))
                elif sec[510:512] == b'\x55\xaa' and lba < 64:
                    hits.append((lba, '引导签名(55aa)'))
        for lba, tag in hits[:40]:
            print('    LBA %-6d %s' % (lba, tag))
        print()

        # 打印 LBA 0..64 的前 16 字节概览
        print('[3] LBA 0..48 内容概览')
        for lba in range(0, 49):
            b, e = read_at(h, lba, 64)
            if b is None:
                print('    LBA %-4d 读失败 err=%d' % (lba, e))
                continue
            print('    LBA %-4d %-47s | %s'
                  % (lba, b[:16].hex(' '),
                     ''.join(chr(c) if 32 <= c < 127 else '.' for c in b[:16])))
    finally:
        k32.CloseHandle(h)


if __name__ == '__main__':
    main()
