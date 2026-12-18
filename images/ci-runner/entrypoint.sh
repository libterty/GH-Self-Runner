#!/usr/bin/env bash
# runner Pod 的進入點。listener 建的 runner Pod 以 args jit 啟動，規格見 docs/spec/ci-runner.md〈共用一池與 listener〉。
#
#   jit：JIT 設定從環境變數 ACTIONS_RUNNER_INPUT_JITCONFIG 來（listener 放在每個 Pod 一個的 Secret，
#        以 secretKeyRef 交進來），不需要 PVC 與註冊 token；跑完一個 job 就註銷、結束。JIT 設定不印出來。
#        也不放進 run.sh 的參數：命令列在 /proc/<pid>/cmdline，同一個 PID namespace 的程序都讀得到，
#        job 的步驟就是其中之一。run.sh 不帶參數時會自己讀這個環境變數，ARC 的 runner 也是這樣啟動。
set -euo pipefail

runner_dir=${RUNNER_DIR:-/home/runner}

jit() {
  : "${ACTIONS_RUNNER_INPUT_JITCONFIG:?ACTIONS_RUNNER_INPUT_JITCONFIG 沒有設定或是空的（listener 從 Secret 帶進來）}"
  # .env 與 .path 是 runner 的環境變數，依這個容器的環境重新產生
  ./env.sh >/dev/null
  exec ./run.sh
}

cd "$runner_dir"
case "${1:-}" in
  jit) jit ;;
  *)
    echo "用法：ci-runner-entrypoint.sh jit" >&2
    exit 2
    ;;
esac
