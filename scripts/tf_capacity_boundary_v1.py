# -*- coding: utf-8 -*-
"""
tf_capacity_boundary_v1.py — 扩容卡边界探测

思路：若卡是扩容卡（真实容量 N < 标称 M），则：
  - 盘尾区（偏移接近 M）写入会被主控拒绝（ACCESS_DENIED）或静默丢弃
  - 早期区写入正常
逐段从盘尾往回探测，找到「最后一个可写位置」，即可推断真实容量。

方法：对每段 4MB 区域尝试写入一个唯一标记，然后回读校验。
      - WriteFile 失败（err=5/1117）-> 该段不可写
      - WriteFile 成功但回读不一致 -> 该段是假区（数据丢失）
      - WriteFile 成功且回读一致 -> 该段真实可写
测完恢复原内容。
"""
import ctypes, os, sys, time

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

OUT = r'C:\zq\AI-OPC\workbuddy\usb_fix\cap_boundary_out.txt'
lines = []


def p(s):
    lines.append(str(s))
    print(s)


def rw(h, lba, nbytes, data=None):
    """data=None -> 读; 否则写"""
    buf = ctypes.create_string_buffer(data, len(data)) if data is not None else ctypes.create_string_buffer(nbytes)
    moved = ctypes.c_int64(0)
    if not k32.SetFilePointerEx(h, ctypes.c_int64(lba * SECTOR), ctypes.byref(moved), 0):
        return None, ctypes.get_last_error()
    if data is not None:
        wr = ctypes.c_uint32(0)
        ctypes.set_last_error(0)
        if not k32.WriteFile(h, buf, len(data), ctypes.byref(wr), None):
            return None, ctypes.get_last_error()
        if wr.value != len(data):
            return None, 1117
        k32.FlushFileBuffers(h)
        return b'OK', 0
    got = ctypes.c_uint32(0)
    if not k32.ReadFile(h, buf, nbytes, ctypes.byref(got), None):
        return None, ctypes.get_last_error()
    if got.value != nbytes:
        return None, 1117
    return buf.raw[:nbytes], 0


def main():
    disk = 1
    part_start = 16
    total_sectors = 61030366
    seg_mb = 4
    seg = seg_mb * 1024 * 1024
    nsect = seg // SECTOR
    end_sector = part_start + total_sectors

    h = k32.CreateFileW(r'\\.\PhysicalDrive%d' % disk, GEN_RW, 0, None, OPEN_EXISTING, NO_BUFFERING, None)
    if not h or h == ctypes.c_void_p(-1).value:
        p('open fail err=%d' % ctypes.get_last_error())
        with open(OUT, 'w', encoding='utf-8') as f:
            f.write('\n'.join(lines))
        return
    try:
        p('=' * 72)
        p('  扩容卡真实容量边界探测  |  块 %d MB  |  盘总 %.2f GiB' % (seg_mb, total_sectors * SECTOR / 2 ** 30))
        p('=' * 72)
        p('  探针：从盘尾每 256 MB 往回，测该段能否真正写入并回读一致')
        p('')

        step = 256 * 1024 * 1024 // SECTOR      # 256 MB 步长
        results = []
        # 从尾到头，最多测 60 段（15 GB），覆盖大部分容量
        lba = end_sector - nsect - 16
        tested = 0
        while lba > part_start and tested < 60:
            # 读原内容
            orig, e = rw(h, lba, seg)
            if orig is None:
                p('  LBA %-10d (%.2f GiB)  读失败 err=%d' % (lba, lba * SECTOR / 2 ** 30, e))
                results.append((lba, 'READ_ERR', e))
                lba -= step
                tested += 1
                continue
            # 写标记
            mark = b'WBCAPMARK' + bytes(bytearray(((i * 53 + 3) & 0xFF) for i in range(seg - 8)))
            w, e = rw(h, lba, seg, mark)
            if w is None:
                p('  LBA %-10d (%.2f GiB)  写入被拒 err=%d  %s'
                  % (lba, lba * SECTOR / 2 ** 30, e,
                     {5: '<- ACCESS_DENIED', 1117: '<- IO_DEVICE', 19: '<- 介质受写保护'}.get(e, '')))
                results.append((lba, 'DENIED', e))
                # 恢复原内容（虽然写失败，但可能部分写入）
                rw(h, lba, seg, orig)
            else:
                back, e2 = rw(h, lba, seg)
                if back is None:
                    p('  LBA %-10d (%.2f GiB)  写成功但回读失败 err=%d' % (lba, lba * SECTOR / 2 ** 30, e2))
                    results.append((lba, 'READBACK_ERR', e2))
                elif back == mark:
                    p('  LBA %-10d (%.2f GiB)  写入成功 + 回读一致  ✓ 真实可写' % (lba, lba * SECTOR / 2 ** 30))
                    results.append((lba, 'OK', 0))
                else:
                    p('  LBA %-10d (%.2f GiB)  写入成功但回读不一致 ✗ 假区（数据丢失）' % (lba, lba * SECTOR / 2 ** 30))
                    results.append((lba, 'FAKE', 0))
                # 恢复
                rw(h, lba, seg, orig)
            lba -= step
            tested += 1

        p('')
        p('=' * 72)
        p('  汇总')
        ok = [r for r in results if r[1] == 'OK']
        bad = [r for r in results if r[1] != 'OK']
        p('  真实可写段: %d / %d' % (len(ok), len(results)))
        if ok:
            maxok = max(r[0] for r in ok)
            p('  最靠后可写 LBA = %d (偏移 %.2f GiB)' % (maxok, maxok * SECTOR / 2 ** 30))
        if bad:
            minbad = min(r[0] for r in bad)
            p('  最靠前不可写 LBA = %d (偏移 %.2f GiB)' % (minbad, minbad * SECTOR / 2 ** 30))
            p('  >>> 真实可写容量上限 ≈ %.2f GiB（标称 %.2f GiB）'
              % (minbad * SECTOR / 2 ** 30, total_sectors * SECTOR / 2 ** 30))
        p('=' * 72)
    finally:
        k32.CloseHandle(h)

    with open(OUT, 'w', encoding='utf-8') as f:
        f.write('\n'.join(lines))


if __name__ == '__main__':
    main()
