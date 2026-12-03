# -*- coding: utf-8 -*-
"""
kill_hard_v1.py — 提权强制终止：schtasks 删除任务 + taskkill /F /T 杀进程树
"""
import ctypes, subprocess, sys, time

OUT = r'C:\zq\AI-OPC\workbuddy\usb_fix\kill_hard_result.txt'
lines = []


def p(s):
    lines.append(str(s))
    print(s)


TASK = 'WB_TF_CAP_V1'
pids = [int(a) for a in sys.argv[1:]] or [16456]
r = subprocess.run(['schtasks', '/Delete', '/TN', TASK, '/F'],
                   capture_output=True, text=True, encoding='utf-8', errors='replace')
p('schtasks delete ret=%s %s' % (r.returncode, r.stderr.strip()[:200]))

for pid in pids:
    r2 = subprocess.run(['taskkill', '/F', '/T', '/PID', str(pid)],
                        capture_output=True, text=True, encoding='utf-8', errors='replace')
    p('taskkill %d ret=%s | %s | %s' % (pid, r2.returncode, r2.stdout.strip()[:200], r2.stderr.strip()[:200]))

time.sleep(3)

k32 = ctypes.WinDLL('kernel32', use_last_error=True)
k32.CreateFileW.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32,
                             ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p]
k32.CreateFileW.restype = ctypes.c_void_p
k32.CloseHandle.argtypes = [ctypes.c_void_p]

for flags, tag in ((0x20000000, 'NO_BUFFERING'), (0, '普通')):
    h = k32.CreateFileW(r'\\.\PhysicalDrive1', 0x80000000 | 0x40000000, 0, None, 3, flags, None)
    if h and h != ctypes.c_void_p(-1).value:
        k32.CloseHandle(h)
        p('OK(%s): PhysicalDrive1 可独占打开' % tag)
    else:
        p('FAIL(%s): 仍被占用 err=%d' % (tag, ctypes.get_last_error()))

with open(OUT, 'w', encoding='utf-8') as f:
    f.write('\n'.join(lines))
