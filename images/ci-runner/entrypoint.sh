#!/usr/bin/env bash
# Entrypoint of the runner Pod. Runner Pods created by the listener start with the arg jit; see docs/spec/ci-runner.md, "One shared pool and the listener".
#
#   jit: the JIT config comes from the environment variable ACTIONS_RUNNER_INPUT_JITCONFIG (the listener puts it in a per-Pod Secret
#        and passes it in with secretKeyRef); no PVC and no registration token are needed; after one job the runner deregisters and exits. The JIT config is never printed,
#        and it is not put into the arguments of run.sh either: the command line is in /proc/<pid>/cmdline, readable by every process in the same PID namespace,
#        and a job step is one of them. When run.sh gets no arguments it reads this environment variable itself, which is how ARC's runner starts too.
set -euo pipefail

runner_dir=${RUNNER_DIR:-/home/runner}

jit() {
  : "${ACTIONS_RUNNER_INPUT_JITCONFIG:?ACTIONS_RUNNER_INPUT_JITCONFIG is not set or is empty (the listener passes it in from a Secret)}"
  # .env and .path are the runner's environment variables, regenerated from this container's environment
  ./env.sh >/dev/null
  exec ./run.sh
}

cd "$runner_dir"
case "${1:-}" in
  jit) jit ;;
  *)
    echo "Usage: ci-runner-entrypoint.sh jit" >&2
    exit 2
    ;;
esac
