#!/usr/bin/env bash
# Clean kbcli E2E Pods, KubeBlocks backups, clusters, and addons.
#
# The cleanup order is intentional:
#   0. After acquiring the cluster lock, remove Pods left by the previous run.
#   1. Delete every KubeBlocks Backup.
#   2. WipeOut and delete every KubeBlocks Cluster.
#   3. Disable every kb-addon-* addon with resource retention disabled.
set -u
set -o pipefail

WAIT_SECONDS="${WAIT_SECONDS:-600}"
KBCLI_VERSION="${KBCLI_VERSION:-v1.0.2}"
KBCLI_INSTALL_URL="${KBCLI_INSTALL_URL:-https://kubeblocks.io/installer/install_cli.sh}"

log() {
  printf '==> %s\n' "$*"
}

need() {
  command -v "$1" >/dev/null 2>&1 || {
    echo "missing $1" >&2
    exit 1
  }
}

ensure_kbcli() {
  local bin
  if ! command -v kbcli >/dev/null 2>&1; then
    log "install kbcli ${KBCLI_VERSION}"
    bin=$(mktemp -d "${RUNNER_TEMP:-${TMPDIR:-/tmp}}/kbcli.XXXXXXXX") || return 1
    export PATH="${bin}:${PATH}"
    curl -fsSL "$KBCLI_INSTALL_URL" | CLI_INSTALL_DIR="$bin" USE_SUDO=false bash -s -- "$KBCLI_VERSION" || return 1
    chmod u+x "$bin/kbcli" || return 1
    hash -r
  fi
  kbcli --help >/dev/null || {
    echo "kbcli cannot execute, aborting cleanup" >&2
    return 1
  }
}

# Helm 4 lists every status by default and removed the Helm 3 --all flag.
list_releases() {
  case "$helm_version" in
    v3.*) helm list -A --all --filter "$1" --no-headers ;;
    v4.*) helm list -A --filter "$1" --no-headers ;;
    *) return 1 ;;
  esac
}

# Keep kubectl warnings out of the object list. A missing CRD is expected
# on a fresh cluster, but discovery, authorization and network failures are fatal.
get_if_registered() {
  local error crds crd
  if error=$(kubectl get "$@" 2>&1 1>&3); then
    [ -z "$error" ] || printf '%s\n' "$error" >&2
    return 0
  fi
  case "$error" in
    "error: the server doesn't have a resource type "*) return 0 ;;
    'Error from server (NotFound): the server could not find the requested resource'*) return 0 ;;
    'Error from server (NotFound): Unable to list '*'.kubeblocks.io/'*'the server could not find the requested resource (get '*.kubeblocks.io')')
      # Cached discovery can outlive a CRD. Confirm absence against the API.
      crd=${error##*\(get }
      crd=${crd%\)}
      crds=$(kubectl get crd -o name) || return 1
      [[ $crds == *"/$crd"* ]] || return 0 ;;
  esac
  printf 'failed to query %s: %s\n' "$1" "$error" >&2
  return 1
} 3>&1

list_kind() {
  get_if_registered "$1" -n "$2" \
    -o jsonpath='{range .items[*]}{.metadata.name}{"\n"}{end}'
}

list_all() {
  get_if_registered "$1" -A \
    -o jsonpath='{range .items[*]}{.metadata.namespace}{" "}{.metadata.name}{"\n"}{end}'
}

wait_empty() {
  local kind=$1
  local namespace=$2
  local deadline=$((SECONDS + WAIT_SECONDS))
  local left

  while true; do
    left=$(list_kind "$kind" "$namespace") || return 1
    if [ -z "$left" ]; then
      log "$namespace/$kind gone"
      return 0
    fi
    if [ "$SECONDS" -ge "$deadline" ]; then
      echo "still present: $namespace/$kind" >&2
      printf '%s\n' "$left" >&2
      return 1
    fi
    sleep 10
  done
}

namespaces_with() {
  local kind=$1
  local rows

  rows=$(list_all "$kind") || return 1
  printf '%s\n' "$rows" | awk 'NF {print $1}' | sort -u
}

delete_test_pods() {
  local selector="app=kbcli-e2e-test"
  local left delete_failed=0

  # The slot lock excludes new runs. Include Pending and Running Pods too.
  if ! kubectl delete pods -A -l "$selector" --ignore-not-found \
      --wait=true --timeout="${WAIT_SECONDS}s" --request-timeout="${WAIT_SECONDS}s"; then
    echo "failed to delete kbcli E2E Pods or wait for termination" >&2
    delete_failed=1
  fi

  # Report stragglers even on timeout. An empty list cannot mask a delete error.
  if ! left=$(kubectl get pods -A -l "$selector" --request-timeout=30s --no-headers \
      -o custom-columns='NAMESPACE:.metadata.namespace,NAME:.metadata.name,PHASE:.status.phase,DELETING:.metadata.deletionTimestamp'); then
    echo "failed to verify kbcli E2E Pod removal" >&2
    return 1
  fi
  if [ -n "$left" ]; then
    echo "still present: kbcli E2E Pods (namespace name phase deletionTimestamp)" >&2
    printf '%s\n' "$left" >&2
    return 1
  fi
  [ "$delete_failed" -eq 0 ] || return 1
  log "no kbcli E2E Pods remain"
}

delete_backups() {
  local namespace=$1
  local names
  local name
  local output

  names=$(list_kind backup "$namespace") || return 1
  if [ -z "$names" ]; then
    log "skip $namespace backups, none"
    return 0
  fi

  while IFS= read -r name; do
    [ -n "$name" ] || continue
    log "delete backup $namespace/$name"
    kubectl delete backup "$name" -n "$namespace" \
      --force --grace-period=0 --wait=false --ignore-not-found || return 1
  done <<< "$names"

  sleep 2
  names=$(list_kind backup "$namespace") || return 1
  while IFS= read -r name; do
    [ -n "$name" ] || continue
    log "strip backup finalizers $namespace/$name"
    # The controller may finish deleting the Backup between list and patch.
    if ! output=$(kubectl patch backup "$name" -n "$namespace" --type=merge \
      -p '{"metadata":{"finalizers":[]}}' 2>&1); then
      case "$output" in
        'Error from server (NotFound): backup'*"\"$name\" not found") continue ;;
      esac
      printf 'failed to patch backup %s/%s: %s\n' "$namespace" "$name" "$output" >&2
      return 1
    fi
    printf '%s\n' "$output"
  done <<< "$names"

  wait_empty backup "$namespace"
}

delete_all_backups() {
  local namespace
  local namespaces

  namespaces=$(namespaces_with backup) || return 1
  if [ -z "$namespaces" ]; then
    log "skip backups, none"
    return 0
  fi

  while IFS= read -r namespace; do
    [ -n "$namespace" ] || continue
    delete_backups "$namespace" || return 1
  done <<< "$namespaces"
}

wipe_clusters() {
  local namespace=$1
  local names
  local name

  names=$(list_kind cluster "$namespace") || return 1
  if [ -z "$names" ]; then
    log "skip $namespace clusters, none"
    return 0
  fi

  while IFS= read -r name; do
    [ -n "$name" ] || continue
    log "WipeOut $namespace/$name"
    kbcli cluster update --termination-policy=WipeOut -n "$namespace" "$name" || return 1
    kbcli cluster delete -n "$namespace" "$name" --auto-approve || return 1
  done <<< "$names"

  wait_empty cluster "$namespace"
}

wipe_all_clusters() {
  local namespace
  local namespaces

  namespaces=$(namespaces_with cluster) || return 1
  if [ -z "$namespaces" ]; then
    log "skip clusters, none"
    return 0
  fi

  while IFS= read -r namespace; do
    [ -n "$namespace" ] || continue
    wipe_clusters "$namespace" || return 1
  done <<< "$namespaces"
}

ensure_cluster_resources_cleared() {
  local kind
  local left

  for kind in backup cluster; do
    left=$(list_all "$kind") || return 1
    if [ -n "$left" ]; then
      echo "still present: $kind" >&2
      printf '%s\n' "$left" >&2
      return 1
    fi
    log "$kind gone"
  done
}

delete_addon_resources() {
  local namespaced
  local resources
  local resource
  local objects
  local instance
  local namespace
  local object_name
  local selector="app.kubernetes.io/managed-by=Helm"

  for namespaced in true false; do
    resources=$(kubectl api-resources --verbs=list --namespaced="$namespaced" -o name) || return 1
    while IFS= read -r resource; do
      [ -n "$resource" ] || continue
      # Never remove cluster infrastructure, even if a release label was copied.
      case "$resource" in namespaces|nodes) continue ;; esac
      if [ "$namespaced" = true ]; then
        objects=$(get_if_registered "$resource" -A -l "$selector" --no-headers \
          -o custom-columns='INSTANCE:.metadata.labels.app\.kubernetes\.io/instance,NAMESPACE:.metadata.namespace,NAME:.metadata.name') || return 1
        while read -r instance namespace object_name; do
          if [ -z "$instance" ] || [ -z "$namespace" ] || [ -z "$object_name" ]; then
            continue
          fi
          case "$instance" in
            kb-addon-*)
              log "delete addon resource $resource $namespace/$object_name"
              kubectl delete "$resource" "$object_name" -n "$namespace" --ignore-not-found || return 1
              ;;
          esac
        done <<< "$objects"
      else
        objects=$(get_if_registered "$resource" -l "$selector" --no-headers \
          -o custom-columns='INSTANCE:.metadata.labels.app\.kubernetes\.io/instance,NAME:.metadata.name') || return 1
        while read -r instance object_name; do
          if [ -z "$instance" ] || [ -z "$object_name" ]; then
            continue
          fi
          case "$instance" in
            kb-addon-*)
              log "delete addon resource $resource $object_name"
              kubectl delete "$resource" "$object_name" --ignore-not-found || return 1
              ;;
          esac
        done <<< "$objects"
      fi
    done <<< "$resources"
  done
}

ensure_addons_cleared() {
  local output

  output=$(list_releases '^kb-addon-') || return 1
  if [ -n "$output" ]; then
    echo "still installed: kb-addon-* Helm releases" >&2
    printf '%s\n' "$output" >&2
    return 1
  fi

  # The explicit resource pass handles old releases whose charts used
  # helm.sh/resource-policy=keep and therefore survived helm uninstall.
  delete_addon_resources || return 1

  output=$(list_releases '^kb-addon-') || return 1
  [ -z "$output" ] || {
    echo "still installed: kb-addon-* Helm releases" >&2
    printf '%s\n' "$output" >&2
    return 1
  }
  log "kb-addon-* releases and resources gone"
}

uninstall_kubeblocks() {
  local output
  local namespace

  output=$(list_releases '^kubeblocks$') || return 1
  if [ -z "$output" ]; then
    log "skip kubeblocks, release not installed"
    return 0
  fi

  namespace=$(printf '%s\n' "$output" | awk '$1 == "kubeblocks" {print $2; exit}')
  if [ -z "$namespace" ]; then
    echo "cannot determine kubeblocks release namespace" >&2
    printf '%s\n' "$output" >&2
    return 1
  fi

  log "uninstall KubeBlocks $namespace/kubeblocks"
  kbcli kubeblocks uninstall \
    --auto-approve=true \
    --namespace="$namespace" \
    --remove-namespace=false \
    --remove-pvcs=true \
    --remove-pvs=true \
    --timeout=10m0s \
    --wait=true || return 1

  output=$(list_releases '^kubeblocks$') || return 1
  if [ -n "$output" ]; then
    echo "still installed: kubeblocks Helm release" >&2
    printf '%s\n' "$output" >&2
    return 1
  fi
  log "KubeBlocks Helm release gone"
}

# Once KubeBlocks CRDs are gone Helm cannot map the old chart for deletion.
# Only recover charts whose remaining objects we can account for completely.
remove_orphan_addon() {
  local namespace=$1 release=$2 crds hooks maps name owner records record
  [[ $release == kb-addon-?* && ${HELM_DRIVER:-secret} == secret ]] || return 1
  crds=$(kubectl get crd -o name) || return 1
  [[ $crds != *'.kubeblocks.io'* ]] || return 1
  hooks=$(helm get hooks "$release" -n "$namespace") || return 1
  [[ -z $hooks ]] || return 1
  maps=$(helm get manifest "$release" -n "$namespace" |
    yq -o=json -I=0 'select(. != null) | [.apiVersion,.kind,.metadata.name,.metadata.namespace]' |
    jq -rs --arg ns "$namespace" '
      def kb: .[0] | test("^[a-z0-9-]+\\.kubeblocks\\.io/v[0-9]+((alpha|beta)[0-9]+)?$");
      def cm: .[0] == "v1" and .[1] == "ConfigMap" and (.[3] // $ns) == $ns
              and (.[2] | test("^[a-z0-9][a-z0-9.-]*$"));
      if any(.[]; kb) and all(.[]; kb or cm) then .[] | select(cm) | .[2]
      else error("unsupported orphan addon manifest") end') || return 1

  records=$(kubectl get secrets -n "$namespace" -l "owner=helm,name=$release" \
    --field-selector=type=helm.sh/release.v1 -o name) || return 1
  while IFS= read -r record; do
    [[ ${record%.*} == "secret/sh.helm.release.v1.$release" && ${record##*.} =~ ^v[0-9]+$ ]] || return 1
  done <<< "$records"

  log "remove orphan addon $namespace/$release (KubeBlocks CRDs absent)"
  while IFS= read -r name; do
    [ -n "$name" ] || continue
    owner=$(kubectl get configmap "$name" -n "$namespace" --ignore-not-found \
      -o jsonpath='{.metadata.annotations.meta\.helm\.sh/release-name}{" "}{.metadata.annotations.meta\.helm\.sh/release-namespace}') || return 1
    [ -n "$owner" ] || continue
    if [[ $owner != "$release $namespace" ]]; then
      echo "unexpected ownership of ConfigMap $namespace/$name" >&2
      return 1
    fi
    kubectl delete configmap "$name" -n "$namespace" --ignore-not-found --timeout="${WAIT_SECONDS}s" || return 1
  done <<< "$maps"
  # Keep the release available for a rerun until its objects are gone.
  while IFS= read -r record; do
    kubectl delete "$record" -n "$namespace" --ignore-not-found || return 1
  done <<< "$records"
}

uninstall_addon_release() {
  local namespace=$1 release=$2
  local output remaining attempt
  for attempt in 1 2; do
    if [ "$attempt" = 1 ]; then
      log "uninstall Helm release $namespace/$release"
      set -- --ignore-not-found
    else
      log "retry uninstall Helm release $namespace/$release"
      sleep 2
      set -- --ignore-not-found --debug
    fi
    if output=$(helm uninstall -n "$namespace" "$release" "$@" 2>&1); then
      [ -z "$output" ] || printf '%s\n' "$output"
      return 0
    fi
    printf '%s\n' "$output" >&2
    # A concurrent uninstall can remove the release during deletion or purge.
    # Recheck only these errors. Authorization and other errors remain fatal.
    case "$output" in
      *"Error: failed to delete release: $release"*|*'resource mapping not found'*'.kubeblocks.io/'*|*'Failed to purge the release: release: not found'*) ;;
      *) return 1 ;;
    esac
    remaining=$(list_releases "^${release}$") || return 1
    remaining=$(awk -v name="$release" -v ns="$namespace" '$1 == name && $2 == ns' <<< "$remaining") || return 1
    if [ -z "$remaining" ]; then
      log "verified Helm release $namespace/$release already removed"
      return 0
    fi
  done
  if [[ $output != *'Failed to purge the release:'* ]] && remove_orphan_addon "$namespace" "$release"; then
    return 0
  fi
  printf 'still installed: %s/%s\n%s\n' "$namespace" "$release" "$remaining" >&2
  return 1
}

disable_addons() {
  local output
  local addon
  local namespace
  local release
  local addons
  local addon_cr failed=0

  output=$(list_releases '^kb-addon-') || return 1
  addons=$(printf '%s\n' "$output" | awk '$1 ~ /^kb-addon-/ {sub(/^kb-addon-/, "", $1); print $1}' | sort -u)
  if [ -z "$addons" ]; then
    log "skip kb-addon-* releases, none"
    return 0
  fi

  while IFS= read -r addon; do
    [ -n "$addon" ] || continue
    release="kb-addon-${addon}"

    if ! addon_cr=$(get_if_registered addons.extensions.kubeblocks.io "$addon" --ignore-not-found -o name); then
      failed=1
      continue
    fi
    if [ -n "$addon_cr" ]; then
      # Uninstall the Addon CR directly. Do not re-enable it to change chart
      # values because an old chart may no longer be available in the repo.
      log "uninstall addon CR $addon"
      if ! kbcli addon uninstall "$addon" --auto-approve; then
        # Another cleanup may have removed the CR after our initial read.
        if ! addon_cr=$(get_if_registered addons.extensions.kubeblocks.io "$addon" --ignore-not-found -o name) || [ -n "$addon_cr" ]; then
          failed=1
          continue
        fi
      fi
      # The controller may already have removed the release listed above.
      output=$(list_releases '^kb-addon-') || return 1
    fi

    # Direct Helm installs have no Addon CR. Uninstall the release by its
    # actual namespace after the CR-based path has had a chance to run.
    while read -r namespace; do
      [ -n "$namespace" ] || continue
      uninstall_addon_release "$namespace" "$release" || failed=1
    done < <(printf '%s\n' "$output" | awk -v release="$release" '$1 == release {print $2}')
  done <<< "$addons"
  return "$failed"
}

main() {
  local helm_version
  need kubectl
  need helm
  need curl
  helm_version=$(helm version --template '{{.Version}}') || exit 1
  case "$helm_version" in
    v3.*|v4.*) log "Helm $helm_version" ;;
    *) echo "Unsupported Helm version: $helm_version" >&2; exit 1 ;;
  esac
  ensure_kbcli || exit 1

  log "context $(kubectl config current-context)"

  log "0. stop kbcli E2E test Pods"
  delete_test_pods || exit 1

  log "1. delete backups"
  delete_all_backups || exit 1

  log "2. wipe clusters"
  wipe_all_clusters || exit 1

  log "3. verify KubeBlocks cluster resources"
  ensure_cluster_resources_cleared || exit 1

  log "4. disable KubeBlocks addons"
  disable_addons || exit 1

  log "5. verify addon releases and resources"
  ensure_addons_cleared || exit 1

  log "6. uninstall KubeBlocks"
  uninstall_kubeblocks || exit 1

  log "done"
}

if [[ ${BASH_SOURCE[0]} == "$0" ]]; then
  main "$@"
fi
