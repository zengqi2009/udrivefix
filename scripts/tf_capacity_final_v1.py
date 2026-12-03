# -*- coding: utf-8 -*-
"""
tf_capacity_final_v1.py — 扩容卡判定终局测试

关键区分：裸盘写入被拒 err=5 可能有两种原因
  (a) Windows 卷锁保护（卷已挂载时阻止裸盘写入）—— 与容量无关
  (b) 主控拒绝超出真实容量的写入 —— 证明是扩容卡

做法：
  1. 备份 MBR + 引导区（前 64 LBA）
  2. mountvol D: /D 卸载卷
  3. 在多个容量位置测试裸盘写入（写唯一标记 + 回读校验）
  4. 恢复备份，mountvol 重新挂载
"""
import ctypes, os, subprocess, sys, time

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
k32.FlushFileBuffers.argtypes = [ctypes.c_void_p]
k32.FlushFileBuffers.restype = ctypes.c_bool

SECTOR = 512
NO_BUFFERING = 0x20000000
GEN_RW = 0x80000000 | 0x40000000
OPEN_EXISTING = 3

OUT = r'C:\zq\AI-OPC\workbuddy\usb_fix\cap_final_out.txt'
BK = r'C:\zq\AI-OPC\workbuddy\usb_fix\mbr_boot_backup.bin'
lines = []


def p(s):
    lines.append(str(s))
    print(s)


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


def write_at(h, lba, data):
    buf = ctypes.create_string_buffer(data, len(data))
    moved = ctypes.c_int64(0)
    if not k32.SetFilePointerEx(h, ctypes.c_int64(lba * SECTOR), ctypes.byref(moved), 0):
        return None, ctypes.get_last_error()
    wr = ctypes.c_uint32(0)
    ctypes.set_last_error(0)
    if not k32.WriteFile(h, buf, len(data), ctypes.byref(wr), None):
        return None, ctypes.get_last_error()
    if wr.value != len(data):
        return None, 1117
    k32.FlushFileBuffers(h)
    return b'OK', 0


def main():
    disk = 1
    total_sectors = 61030366
    part_start = 16

    p('=' * 72)
    p('  扩容卡判定终局测试（卸载卷后裸盘写入）')
    p('=' * 72)

    h = k32.CreateFileW(r'\\.\PhysicalDrive%d' % disk, GEN_RW, 0, None, OPEN_EXISTING, NO_BUFFERING, None)
    if not h or h == ctypes.c_void_p(-1).value:
        p('打开失败 err=%d' % ctypes.get_last_error())
        with open(OUT, 'w', encoding='utf-8') as f:
            f.write('\n'.join(lines))
        return
    try:
        # 1. 备份 MBR + 引导区
        boot, e = read_at(h, 0, 64 * SECTOR)
        if boot:
            with open(BK, 'wb') as f:
                f.write(boot)
            p('已备份 MBR+引导区 64 扇区 -> %s (%d 字节)' % (BK, len(boot)))
        k32.CloseHandle(h)
        h = None
    finally:
        if h:
            k32.CloseHandle(h)

    # 2. 卸载卷
    p('')
    p('[1] 卸载卷 D: (mountvol /D) ...')
    r = subprocess.run(['mountvol', 'D:', '/D'], capture_output=True, text=True,
                       encoding='utf-8', errors='replace')
    p('    mountvol ret=%s out=%s err=%s' % (r.returncode, r.stdout.strip()[:150], r.stderr.strip()[:150]))
    time.sleep(4)

    h = k32.CreateFileW(r'\\.\PhysicalDrive%d' % disk, GEN_RW, 0, None, OPEN_EXISTING, NO_BUFFERING, None)
    if not h or h == ctypes.c_void_p(-1).value:
        p('卸载后打开仍失败 err=%d (说明设备本身被拒，非卷锁)' % ctypes.get_last_error())
        # 重新挂载
        subprocess.run(['mountvol', 'D:', 'D:\\'], capture_output=True, text=True,
                       encoding='utf-8', errors='replace')
        with open(OUT, 'w', encoding='utf-8') as f:
            f.write('\n'.join(lines))
        return
    p('    卸载后成功打开裸盘 —— 说明此前 err=5 是 Windows 卷锁保护')
    p('')

    try:
        # 3. 多点写入测试
        p('[2] 多点裸盘写入测试（每点 4 MB，写后回读校验）')
        seg = 4 * 1024 * 1024
        nsect = seg // SECTOR
        # 测点：0.1 / 1 / 4 / 8 / 14 / 20 / 26 / 28.9 GiB
        test_offsets_gb = [0.1, 1, 4, 8, 14, 20, 26, 28.9]
        results = []
        for gb in test_offsets_gb:
            lba = int(gb * 2 ** 30 / SECTOR)
            if lba + nsect > part_start + total_sectors:
                continue
            orig, e = read_at(h, lba, seg)
            if orig is None:
                p('    %5.1f GiB  读失败 err=%d' % (gb, e))
                results.append((gb, 'READ_ERR'))
                continue
            mark = b'WBCAPFINAL' + bytes(bytearray(((i * 37 + 5) & 0xFF) for i in range(seg - 10)))
            w, e = write_at(h, lba, mark)
            if w is None:
                p('    %5.1f GiB  写入被拒 err=%d  %s'
                  % (gb, e, {5: 'ACCESS_DENIED', 19: '写保护', 1117: 'IO_DEVICE'}.get(e, '')))
                results.append((gb, 'DENIED'))
                write_at(h, lba, orig)
            else:
                back, e2 = read_at(h, lba, seg)
                if back is None:
                    p('    %5.1f GiB  写成功但回读失败 err=%d' % (gb, e2))
                    results.append((gb, 'READBACK_ERR'))
                elif back == mark:
                    p('    %5.1f GiB  写入成功 + 回读一致  ✓' % gb)
                    results.append((gb, 'OK'))
                else:
                    p('    %5.1f GiB  写入成功但回读不一致 ✗  <- 数据丢失，典型扩容卡' % gb)
                    results.append((gb, 'FAKE'))
                write_at(h, lba, orig)
        p('')
        p('[3] 汇总')
        oks = [r for r in results if r[1] == 'OK']
        fakes = [r for r in results if r[1] == 'FAKE']
        denies = [r for r in results if r[1] == 'DENIED']
        p('    真实可写点: %d    假区(数据丢失): %d    拒绝: %d' % (len(oks), len(fakes), len(denies)))
        if fakes:
            p('    >>> 判定：扩容卡确认（写入被接受但数据无法保持）')
        elif denies and oks:
            p('    >>> 判定：部分容量不可写（真实容量 ≈ %.1f GiB）' % max(r[0] for r in oks))
        elif oks and len(oks) == len(results):
            p('    >>> 判定：写入通道正常。**结论：不是扩容卡**')
            p('        目录里的伪造内容另有原因（主控固件缺陷 / 改卡工具残留 / 批次不良品）')
    finally:
        k32.CloseHandle(h)

    # 4. 恢复引导区 + 重新挂载
    p('')
    p('[4] 恢复引导区并重新挂载 D:')
    if os.path.exists(BK):
        data = open(BK, 'rb').read()
        h = k32.CreateFileW(r'\\.\PhysicalDrive%d' % disk, GEN_RW, 0, None, OPEN_EXISTING, NO_BUFFERING, None)
        if h and h != ctypes.c_void_p(-1).value:
            write_at(h, 0, data)
            k32.CloseHandle(h)
            p('    已恢复 MBR+引导区')
    time.sleep(2)
    r2 = subprocess.run(['mountvol', 'D:', 'D:\\'], capture_output=True, text=True,
                        encoding='utf-8', errors='replace')
    p('    mountvol 重新挂载 ret=%s out=%s err=%s' % (r2.returncode, r2.stdout.strip()[:120], r2.stderr.strip()[:120]))

    with open(OUT, 'w', encoding='utf-8') as f:
        f.write('\n'.join(lines))


if __name__ == '__main__':
    main()
