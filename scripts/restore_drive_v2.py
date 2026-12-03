# -*- coding: utf-8 -*-
"""
restore_drive_v2.py — 提权恢复 D: 盘符（多种方式依次尝试）
"""
import os, subprocess, time

OUT = r'C:\zq\AI-OPC\workbuddy\usb_fix\restore_drive_out2.txt'
lines = []


def p(s):
    lines.append(str(s))
    print(s)


def flush():
    with open(OUT, 'w', encoding='utf-8') as f:
        f.write('\n'.join(lines))


def check():
    r = subprocess.run(['powershell', '-NoProfile', '-Command',
                        "Get-Volume -DriveLetter D -ErrorAction SilentlyContinue | "
                        "Select-Object DriveLetter,FileSystem,OperationalStatus,"
                        "@{n='SizeGB';e={[math]::Round($_.Size/1GB,2)}} | Format-List"],
                       capture_output=True, text=True, encoding='utf-8', errors='replace')
    out = (r.stdout or '').strip()
    return out


# 先看卷 GUID 列表
r = subprocess.run(['mountvol'], capture_output=True, text=True,
                   encoding='utf-8', errors='replace')
p('mountvol list:')
for l in (r.stdout or '').splitlines():
    p('   ' + l.strip())
flush()

# 方式 1：diskpart assign
p('')
p('[1] diskpart assign letter=D')
dp = 'select disk 1\nselect partition 1\nassign letter=D\nexit\n'
r = subprocess.run(['diskpart'], input=dp, capture_output=True, text=True,
                   encoding='utf-8', errors='replace', timeout=90)
p('ret=%s' % r.returncode)
for l in (r.stdout or '').splitlines()[-14:]:
    p('   ' + l.strip())
flush()

time.sleep(3)
out = check()
p('')
p('[2] 检查 D: -> %s' % (out[:250] if out else '(未挂载)'))
flush()

# 方式 2：mountvol assign（若 diskpart 不行）
if not out:
    p('')
    p('[3] mountvol D: <guid>')
    r2 = subprocess.run(['mountvol', 'D:'], capture_output=True, text=True,
                        encoding='utf-8', errors='replace')
    p('mountvol D: ret=%s out=%s err=%s' % (r2.returncode, r2.stdout.strip()[:150], r2.stderr.strip()[:150]))
    time.sleep(3)
    out = check()
    p('检查 D: -> %s' % (out[:250] if out else '(未挂载)'))

flush()
