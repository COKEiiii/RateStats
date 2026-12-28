"""Dispatch the daily macOS launchers."""
import argparse
import json
import subprocess
import sys
from pathlib import Path
from scripts.platform_runtime import prepare_environment

ROOT=Path(__file__).resolve().parents[1]
# 获取当前脚本所在的目录路径，并将其存储在变量 ROOT 中。

def main():
    p=argparse.ArgumentParser() # 创建一个 ArgumentParser 对象，用于解析命令行参数。p是用来接受命令行参数的对象。
    p.add_argument("action") # 添加一个位置参数 action，用于指定要执行的操作。
    args=p.parse_args() # 参数解析，将命令行参数解析为一个命名空间对象 args，其中包含了 action 参数的值。类似于一个字典，可以通过 args.action 来访问 action 参数的值。
    py=sys.executable # 获取当前 Python 解释器的路径，并将其存储在变量 py 中
    actions={
        "email-settings":[py,"-m","scripts.email_settings"],
        "send-email":[py,"-m","scripts.send_report_email","--gui"],
        "run":[py,"-m","scripts.run_all","--mail-gui"],
        "rebuild":[py,"-m","scripts.run_all","--mode","rebuild","--mail-gui"],
        "check":[py,"-m","scripts.run_all","--check"],
        "sgd-rebuild":[py,"-m","scripts.run_market_workflow","--mode","rebuild"],
        "review":[py,"-m","scripts.review_server"],
        "board-review":[py,"-m","scripts.review_server","--dataset","board","--port","8766"],
        "fx-review":[py,"-m","scripts.review_server","--dataset","fx","--port","8767"],
        "show-repair":[py,"-m","scripts.show_repair_report"],
        "format":[py,"-m","scripts.format_research_report","--wizard"],
        "select":[py,"-m","scripts.select_workbooks_macos"],
        "confirm":[py,"-m","scripts.confirm_weekly_macos"],
        "fx-rebuild":[py,"-m","scripts.run_fx_promo"],
    }
    if args.action=="resume":
        env = prepare_environment()
        # Tk must exit before the long-running workflow takes over the terminal.
        picker = subprocess.run([py, "-m", "scripts.resume_gui"], cwd=ROOT, env=env,
                                stdout=subprocess.PIPE, encoding="utf-8", check=True)
        work = json.loads(picker.stdout)
        if work is None:
            return 0
        cmd = [py, "-m", "scripts.run_all", "--resume", work, "--resume-only", "--mail-gui"]
        return subprocess.run(cmd, cwd=ROOT, env=env).returncode
    if args.action not in actions:
        raise ValueError("Unknown Mac action: "+args.action)
    cmd=actions[args.action]
    if args.action in {'run','rebuild','check'}:
        return subprocess.run(
            cmd,
            cwd=ROOT, # 指定子进程的工作目录为 ROOT，即当前脚本所在的目录。
            env=prepare_environment() # prepare_environment() 是项目中定义的函数，用来准备子进程所需要的运行环境
            ).returncode
    subprocess.run(cmd,cwd=ROOT,check=True,env=prepare_environment())
    return 0

if __name__=="__main__":raise SystemExit(main()) # SystemExit 将执行结果作为退出状态交还给操作系统
