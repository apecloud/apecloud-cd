#!/usr/bin/env bash
# Run the full cleanup sequence with shell functions in place of cluster tools.
set -euo pipefail
script=$(dirname "$0")/../utils/kubeblocks_destroy.sh

kbcli() {
  if [[ $scenario == kbcli-denied ]]; then return 126; fi
  echo "kbcli $*" >&2
  if [[ $scenario == addon-cr-gone && $1 == addon ]]; then printf gone > "$released"; fi
}
sleep() { :; }
helm() {
  echo "helm $*" >&5
  if [[ $1 == version ]]; then
    case $scenario in
      helm4|addon-purge-*) echo v4.3.3 ;;
      *) echo v3.18.6 ;;
    esac
    return 0
  fi
  if [[ $1 == list ]]; then
    if [[ $scenario == addon-purge-query-error && -s $released ]]; then fail_request; return 1; fi
    if [[ $helm_version == v4.* && " $* " == *' --all '* ]]; then
      echo 'Error: unknown flag: --all' >&2
      return 1
    elif [[ $helm_version != v4.* && " $* " != *' --all '* ]]; then
      echo 'Helm 3 must include all release states' >&2
      return 1
    fi
  fi
  if [[ $1 == list && $* == *kb-addon-* && $scenario == addon-* && ! -s $released ]]; then
    echo 'kb-addon-demo default'
  elif [[ $1 == uninstall ]]; then
    if [[ $scenario == addon-forbidden ]]; then
      printf gone > "$released"
      echo 'Error: forbidden' >&2
      return 1
    fi
    if [[ $scenario == addon-purge-* ]]; then
      if [[ $scenario == addon-purge-gone || $scenario == addon-purge-query-error ]]; then printf gone > "$released"; fi
      echo 'Error: uninstallation completed with 1 error(s): uninstall: Failed to purge the release: release: not found' >&2
      return 1
    fi
    printf gone > "$released"
  fi
}
fail_request() { echo 'mock API failure' >&2; return 1; }
kubectl() {
  echo "kubectl $*" >&5
  case "$*" in
    'config current-context') echo mock ;;
    'delete pods -A -l app=kbcli-e2e-test '* )
      [[ $* == *'--ignore-not-found --wait=true --timeout=15s --request-timeout=15s' ]] || return 1
      case $scenario in
        pod-error) fail_request ;;
        pod-timeout) echo 'timed out waiting for deletion' >&2; return 1 ;;
      esac ;;
    'get pods -A -l app=kbcli-e2e-test '* )
      [[ $* == *'--request-timeout=30s'* && $* == *'PHASE:.status.phase'* ]] || return 1
      case $scenario in
        pod-query-error) fail_request ;;
        pod-left) echo 'default old-test Pending <none>' ;;
        pod-timeout) echo 'other old-test Running 2026-12-22T00:00:00Z' ;;
      esac ;;
    'get backup '* )
      if [[ $scenario == fresh ]]; then
        echo "error: the server doesn't have a resource type \"backup\"" >&2
        return 1
      elif [[ $scenario == backup-* ]] && read -r _ <&4; then
        if [[ $3 == -A ]]; then echo 'default demo'; else echo demo; fi
      fi ;;
    'delete backup demo '*--ignore-not-found*)
      if [[ $scenario == backup-delete-error ]]; then fail_request; fi ;;
    'patch backup demo '*)
      if [[ $scenario == backup-patch-error ]]; then fail_request; return 1; fi
      if [[ $scenario == backup-race ]]; then
        echo 'Error from server (NotFound): backups.dataprotection.kubeblocks.io "demo" not found' >&2
        return 1
      fi ;;
    'get cluster '*) : ;;
    'get addons.extensions.kubeblocks.io demo --ignore-not-found -o name')
      case $scenario in
        addon-error) fail_request ;;
        addon-present|addon-cr-gone|addon-purge-*) echo 'addons.extensions.kubeblocks.io/demo' ;;
        addon-absent) echo 'warning: deprecated API' >&2 ;;
      esac ;;
    'api-resources '*--namespaced=true*) echo configmaps ;;
    'api-resources '*--namespaced=false*) echo clusterroles ;;
    'get configmaps '*|'get clusterroles '*)
      if [[ $scenario == "$2-error" ]]; then fail_request; fi ;;
    *) echo "unexpected kubectl invocation: $*" >&2; return 1 ;;
  esac
}

check() (
  scenario=$1
  local output status=0 released
  # Helm invocations run in separate command substitutions, like external processes.
  released=$(mktemp /tmp/kb-destroy-test.XXXXXXXX)
  trap '[[ $released == /tmp/kb-destroy-test.???????? ]] && rm -f "${released:?}"' EXIT
  # Three Backup reads find the object: initial inventory, delete, then patch.
  export WAIT_SECONDS=15
  # shellcheck disable=SC1090
  source "$script"
  output=$(main 4<<<$'one\ntwo\nthree' 5>&1 2>&1) || status=$?
  if [[ $status != "$2" || $output != *"$3"* || $output == *"$4"* || ( $scenario != kbcli-denied && $output != *'delete pods -A -l app=kbcli-e2e-test'* ) ]]; then
    printf 'FAIL %s (exit %s)\n%s\n' "$scenario" "$status" "$output" >&2
    exit 1
  fi
  echo "PASS $scenario"
)
check kbcli-denied 1 'kbcli cannot execute' 'delete pods'
check helm4 0 '==> done' 'unknown flag: --all'
check fresh 0 '==> done' 'mock API failure'
check fresh 0 $'no kbcli E2E Pods remain\n==> 1. delete backups' 'mock API failure'
check pod-timeout 1 'other old-test Running' 'get backup'
check pod-query-error 1 'failed to verify' 'get backup'
check pod-error 1 'mock API failure' 'get backup'
check pod-left 1 'still present' 'get backup'
check backup-delete-error 1 'mock API failure' 'patch backup'
check backup-patch-error 1 'mock API failure' 'wipe clusters'
check backup-race 0 '==> done' 'failed to patch'
check addon-error 1 'mock API failure' 'helm uninstall'
check addon-absent 0 'helm uninstall' 'kbcli addon uninstall'
check addon-present 0 'kbcli addon uninstall demo' 'mock API failure'
check configmaps-error 1 'mock API failure' 'uninstall KubeBlocks'
check clusterroles-error 1 'mock API failure' 'uninstall KubeBlocks'
check addon-purge-gone 0 '==> done' 'mock API failure'
check addon-purge-present 1 'Failed to purge the release' '==> done'
check addon-cr-gone 0 'kbcli addon uninstall demo' 'helm uninstall'
check addon-forbidden 1 'Error: forbidden' '==> done'
check addon-purge-query-error 1 'mock API failure' '==> done'
