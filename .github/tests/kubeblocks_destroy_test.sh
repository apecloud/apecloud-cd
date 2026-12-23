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
      helm4|addon-purge-*|addon-delete-*) echo v4.3.3 ;;
      *) echo v3.18.6 ;;
    esac
    return 0
  fi
  if [[ $1 == list ]]; then
    if [[ $scenario == addon-purge-query-error && -s $released ]]; then fail_request; return 1; fi
    # main sets helm_version in the calling scope.
    # shellcheck disable=SC2154
    if [[ $helm_version == v4.* && " $* " == *' --all '* ]]; then
      echo 'Error: unknown flag: --all' >&2
      return 1
    elif [[ $helm_version != v4.* && " $* " != *' --all '* ]]; then
      echo 'Helm 3 must include all release states' >&2
      return 1
    fi
  fi
  if [[ $scenario == addon-delete-* && $* == *kb-addon-* ]]; then
    local state=installed
    if [[ -s $released ]]; then state=$(<"$released"); fi
    if [[ $1 == list ]]; then
      if [[ $scenario == addon-delete-query-error && $state == attempted ]]; then fail_request; return 1; fi
      if [[ $state != gone ]]; then echo 'kb-addon-mogdb kb-system'; fi
      if [[ $scenario == addon-delete-multiple && $* != *'mogdb$'* ]]; then echo 'kb-addon-yashandb kb-system'; fi
      return 0
    fi
    if [[ $1 == uninstall && $* == *kb-addon-yashandb* ]]; then return 0; fi
    if [[ $1 == get && $2 == hooks ]]; then return 0; fi
    if [[ $1 == get && $2 == manifest ]]; then
      printf '%s\n' 'apiVersion: apps.kubeblocks.io/v1' 'kind: ComponentDefinition' 'metadata: {name: mogdb}' '---' 'apiVersion: v1' 'kind: ConfigMap' 'metadata: {name: mogdb-scripts-tpl}'
      if [[ $scenario == addon-delete-unsupported ]]; then printf '%s\n' '---' 'apiVersion: v1' 'kind: Secret'; fi
      return 0
    fi
    if [[ $scenario == addon-delete-retry && $state == attempted ]]; then
      printf gone > "$released"
      return 0
    fi
    printf attempted > "$released"
    if [[ $scenario == addon-delete-gone ]]; then printf gone > "$released"; fi
    echo 'Error: failed to delete release: kb-addon-mogdb' >&2
    return 1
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
    'get crd -o name')
      case $scenario in
        addon-delete-orphan|addon-delete-unsupported|addon-delete-foreign|stale) : ;;
        *) echo 'customresourcedefinition.apiextensions.k8s.io/backups.dataprotection.kubeblocks.io' ;;
      esac ;;
    'get configmap mogdb-scripts-tpl -n kb-system '*)
      if [[ $scenario == addon-delete-foreign ]]; then echo 'other kb-system'; else echo 'kb-addon-mogdb kb-system'; fi ;;
    'delete configmap mogdb-scripts-tpl -n kb-system '*) printf cleaned > "$released" ;;
    'get secrets -n kb-system -l owner=helm,name=kb-addon-mogdb --field-selector=type=helm.sh/release.v1 -o name') echo secret/sh.helm.release.v1.kb-addon-mogdb.v1 ;;
    'delete secret/sh.helm.release.v1.kb-addon-mogdb.v1 -n kb-system '*)
      [[ $(<"$released") == cleaned ]] || return 1
      printf gone > "$released" ;;
    'get backup '* )
      if [[ $scenario == stale* ]]; then
        echo 'Error from server (NotFound): Unable to list "dataprotection.kubeblocks.io/v1alpha1, Resource=backups": the server could not find the requested resource (get backups.dataprotection.kubeblocks.io)' >&2
        return 1
      fi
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
    'get addons.extensions.kubeblocks.io mogdb --ignore-not-found -o name'|'get addons.extensions.kubeblocks.io yashandb --ignore-not-found -o name') : ;;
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
  if [[ $scenario == addon-delete-orphan ]]; then
    output=$(main 5>&1 2>&1)
    [[ $output == *'==> done'* && $output != *'helm uninstall'* && $output != *'delete secret/'* ]]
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
check stale 0 '==> done' 'failed to query backup'
check stale-registered 1 'failed to query backup' 'wipe clusters'
check addon-delete-orphan 0 '==> done' 'mock API failure'
check addon-delete-unsupported 1 'unsupported' 'delete secret/'
check addon-delete-foreign 1 'ownership' 'delete configmap'
check addon-delete-gone 0 '==> done' 'retry uninstall'
check addon-delete-retry 0 'retry uninstall' 'mock API failure'
check addon-delete-present 1 'still installed: kb-system/kb-addon-mogdb' 'uninstall KubeBlocks'
check addon-delete-query-error 1 'mock API failure' 'retry uninstall'
check addon-delete-multiple 1 'helm uninstall -n kb-system kb-addon-yashandb' 'uninstall KubeBlocks'
