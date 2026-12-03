# card_full_scan_runner_v1.py — 用计划任务独立启动全盘扫描（解决父进程连坐问题）
#
# 坑（2026-12-03 实测踩到两次）：
#   提权助手 run_elev.py 用 WaitForSingleObject 等子进程。
#   父进程一旦超时/被杀，**Windows 会连带终止整个进程树**，
#   扫描在无收尾的情况下被硬截断 —— 表现为日志末尾既无 DONE 也无异常堆栈，
#   很容易误判成"设备问题"或"脚本崩了"，白白重跑。
#
# 解法：把扫描交给【计划任务（SYSTEM）】独立承载，父进程退出完全不影响它。
#       进度与结论全部落盘到文件，事后随时可查。
#
# 用法（需管理员，先用提权方式跑本脚本）：
#   python card_full_scan_runner_v1.py --disk 1
#
# 注意：本机沙箱可能拉黑 schtasks.exe（安全策略），
#       此时需由用户在「安全中心 → 命令安全 → 程序黑名单」中放行，
#       或改用管理员 PowerShell 手工建任务。
import argparse, os, subprocess, sys, time

OUTDIR = os.path.dirname(os.path.abspath(__file__))
TASK = "WB_CARD_FULLSCAN"


def schtasks(args):
    r = subprocess.run(["schtasks.exe"] + args, capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    return r.returncode, (r.stdout or "").strip(), (r.stderr or "").strip()


def main():
    ap = argparse.ArgumentParser(description="计划任务启动全盘扫描")
    ap.add_argument("--disk", type=int, default=1)
    ap.add_argument("--task", default=TASK)
    args = ap.parse_args()

    py = sys.executable
    script = os.path.join(OUTDIR, "card_full_scan_v1.py")
    console = os.path.join(OUTDIR, "card_full_scan_console.txt")

    # 清理旧任务
    schtasks(["/Delete", "/F", "/TN", args.task])

    cmdline = '"%s" "%s" --disk %d' % (py, script, args.disk)
    rc, out, err = schtasks([
        "/Create", "/TN", args.task, "/TR", cmdline,
        "/SC", "ONCE", "/ST", time.strftime("%H:%M"),
        "/RU", "SYSTEM", "/RL", "HIGHEST", "/F",
    ])
    print("create: rc=%d %s %s" % (rc, out, err))
    if rc != 0:
        print("!! 建任务失败。若提示权限/被拦截，需管理员权限运行，"
              "并确认 schtasks.exe 未被安全策略拉黑。")
        return 1

    rc, out, err = schtasks(["/Run", "/TN", args.task])
    print("run: rc=%d %s %s" % (rc, out, err))
    print("")
    print("扫描已在计划任务中独立运行，不受本进程退出影响。")
    print("进度文件 : %s" % console)
    print("日志文件 : %s" % os.path.join(OUTDIR, "card_full_scan_v1_log.txt"))
    print("预计耗时 : 约 30 分钟 / 29 GiB（视读速而定）")
    print("")
    print("完成后删除任务：schtasks /Delete /F /TN %s" % args.task)
    return 0


if __name__ == "__main__":
    sys.exit(main())
