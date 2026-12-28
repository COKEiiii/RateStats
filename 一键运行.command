#!/bin/bash # 告诉操作系统使用 Bash 来执行这个文件
set -e # 让脚本在命令执行失败时通常立即停止，避免在前置步骤失败的情况下继续执行后续任务
ROOT="$(cd "$(dirname "$0")" && pwd)"
# 获取当前脚本所在的目录路径，并将其存储在变量 ROOT 中。它通过 cd 命令进入脚本所在的目录，然后使用 pwd 命令获取绝对路径。
cd "$ROOT"
# 将当前工作目录切换到脚本所在的目录，确保后续命令在正确的目录下执行。
exec .venv/bin/python -m scripts.run_macos run
# 通过 exec 命令替换当前 shell 进程，执行虚拟环境中的 Python 解释器，并运行 scripts.run_macos 模块