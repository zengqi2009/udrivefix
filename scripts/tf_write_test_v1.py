# -*- coding: utf-8 -*-
"""
tf_write_test_v1.py — 写入能力测试（文件系统层 + 裸盘层），捕获真实错误码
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
CREATE_ALWAYS = 2

OUT = r'C:\zq\AI-OPC\workbuddy\usb_fix\write_test_out.txt'
lines = []


def p(s):
    lines.append(str(s))
    print(s)


# ============ 1. 文件系统层写入（最贴近真实使用） ============
p('=' * 68)
p('  写入能力测试')
p('=' * 68)
p('[1] 文件系统层：D:\\ 写-回读一致性')
try:
    path = r'D:\WB_write_probe.bin'
    data = bytearray()
    for i in range(4 * 1024 * 1024):          # 4 MiB
        data.append((i * 31 + 7) & 0xFF)
    data = bytes(data)
    t0 = time.time()
    with open(path, 'wb') as f:
        n = f.write(data)
        f.flush()
        os.fsync(f.fileno())
    p('    写入 %d 字节 耗时 %.1fs' % (n, time.time() - t0))
    with open(path, 'rb') as f:
        back = f.read()
    p('    回读 %d 字节  一致=%s' % (len(back), back == data))
    if back != data:
        for i in range(min(len(back), len(data))):
            if back[i] != data[i]:
                p('    首个差异 @ 偏移 %d (%.1f KB): 期望 %02X 实得 %02X'
                  % (i, i / 1024, data[i], back[i]))
                break
    # 清理
    os.remove(path)
    p('    已删除测试文件')
except Exception as e:
    p('    !! 文件系统层写入失败: %s' % e)
p('')

# ============ 2. 裸盘层写入（捕获错误码） ============
p('[2] 裸盘层：PhysicalDrive1 分区尾部写入')
h = k32.CreateFileW(r'\\.\PhysicalDrive1', GEN_RW, 0, None, OPEN_EXISTING, NO_BUFFERING, None)
if not h or h == ctypes.c_void_p(-1).value:
    p('    !! 打开失败 err=%d' % ctypes.get_last_error())
else:
    # 找盘尾空闲区：分区起始16，总扇区61030366，取最后 8MB
    tail_lba = 16 + 61030366 - 16 * 1024     # 8MB 区域起点
    nbytes = 4 * 1024 * 1024
    # 先读原内容
    buf0 = ctypes.create_string_buffer(nbytes)
    moved = ctypes.c_int64(0)
    k32.SetFilePointerEx(h, ctypes.c_int64(tail_lba * SECTOR), ctypes.byref(moved), 0)
    got = ctypes.c_uint32(0)
    ok0 = k32.ReadFile(h, buf0, nbytes, ctypes.byref(got), None)
    p('    读盘尾原内容: ok=%s 读入=%d err=%d' % (bool(ok0), got.value, ctypes.get_last_error()))
    orig = buf0.raw[:nbytes] if ok0 else b''

    # 写唯一标记
    mark = b'WB_WRITE_PROBE_2026' + bytes(bytearray(((i * 97 + 11) & 0xFF) for i in range(nbytes - 20)))
    cbuf = ctypes.create_string_buffer(mark, nbytes)
    k32.SetFilePointerEx(h, ctypes.c_int64(tail_lba * SECTOR), ctypes.byref(moved), 0)
    wr = ctypes.c_uint32(0)
    ctypes.set_last_error(0)
    okw = k32.WriteFile(h, cbuf, nbytes, ctypes.byref(wr), None)
    werr = ctypes.get_last_error()
    p('    写入盘尾 %d 字节: WriteFile=%s 实际=%d err=%d' % (nbytes, bool(okw), wr.value, werr))
    if okw:
        k32.FlushFileBuffers(h)
        # 回读
        buf1 = ctypes.create_string_buffer(nbytes)
        k32.SetFilePointerEx(h, ctypes.c_int64(tail_lba * SECTOR), ctypes.byref(moved), 0)
        got1 = ctypes.c_uint32(0)
        ok1 = k32.ReadFile(h, buf1, nbytes, ctypes.byref(got1), None)
        back = buf1.raw[:nbytes] if ok1 else b''
        p('    盘尾回读一致 = %s' % (back == mark))
        # 关键：在盘头附近搜标记
        ctypes.set_last_error(0)
        buf2 = ctypes.create_string_buffer(8 * 1024 * 1024)
        k32.SetFilePointerEx(h, ctypes.c_int64(0), ctypes.byref(moved), 0)
        got2 = ctypes.c_uint32(0)
        k32.ReadFile(h, buf2, 8 * 1024 * 1024, ctypes.byref(got2), None)
        head = buf2.raw[:got2.value]
        MAGIC = b'WB_WRITE_PROBE_2026'
        idx = head.find(MAGIC)
        p('    >>> 盘头 8MB 内搜索标记: %s' % ('命中 @ 偏移 %d (%.2f MiB)  <<< 容量造假!' % (idx, idx / 1048576) if idx >= 0 else '未命中'))
        # 恢复
        if orig:
            cbuf2 = ctypes.create_string_buffer(orig, nbytes)
            k32.SetFilePointerEx(h, ctypes.c_int64(tail_lba * SECTOR), ctypes.byref(moved), 0)
            wr2 = ctypes.c_uint32(0)
            k32.WriteFile(h, cbuf2, nbytes, ctypes.byref(wr2), None)
            k32.FlushFileBuffers(h)
            p('    已恢复盘尾原内容 (写 %d 字节)' % wr2.value)
    k32.CloseHandle(h)

with open(OUT, 'w', encoding='utf-8') as f:
    f.write('\n'.join(lines))
p('')
p('输出已写入 %s' % OUT)
