#!/bin/bash
MANIFESTS_FILE=${1:-""}
ADD_CHART=${2:-"true"}


add_chart_repo() {
    echo "helm repo add ${KB_REPO_NAME}  ${KB_REPO_URL}"
    helm repo add ${KB_REPO_NAME} ${KB_REPO_URL}
    helm repo update ${KB_REPO_NAME}

    helm repo remove ${KB_ENT_REPO_NAME}
    echo "helm repo add ${KB_ENT_REPO_NAME} --username *** --password *** ${KB_ENT_REPO_URL}"
    helm repo add ${KB_ENT_REPO_NAME} --username ${JIHULAB_ACCESS_USER} --password ${JIHULAB_ACCESS_TOKEN} ${KB_ENT_REPO_URL}
    helm repo update ${KB_ENT_REPO_NAME}
}

HELM_RETRY_ATTEMPTS="${HELM_RETRY_ATTEMPTS:-5}"
HELM_RETRY_DELAY="${HELM_RETRY_DELAY:-5}"
HELM_UPGRADE_RETRY_ATTEMPTS="${HELM_UPGRADE_RETRY_ATTEMPTS:-3}"
KUBECTL_REQUEST_TIMEOUT="${KUBECTL_REQUEST_TIMEOUT:-15s}"

# Run one helm command with retries against transient apiserver timeouts.
# Successful output is printed on stdout so callers may capture it; failures of
# intermediate attempts go to stderr. Returns non-zero only after every attempt
# fails, so callers can distinguish a failed command from an empty result.
retry_helm_operation() {
    local description="$1"
    shift
    local max_attempts="$1"
    shift
    local retry=1
    local output=""
    local delay=0
    while [[ $retry -le $max_attempts ]]; do
        if output=$(helm "$@" 2>&1); then
            echo "${output}"
            return 0
        fi
        if [[ $retry -lt $max_attempts ]]; then
            delay=$((HELM_RETRY_DELAY * retry))
            echo "${description} failed (attempt ${retry}/${max_attempts}), retry in ${delay}s..." >&2
            echo "${output}" >&2
            sleep "${delay}"
        fi
        retry=$((retry + 1))
    done
    echo "$(tput -T xterm setaf 1)::error title=${description} failed after ${max_attempts} attempts $(tput -T xterm sgr0)" >&2
    echo "${output}" >&2
    return 1
}

retry_kubectl_operation() {
    local description="$1"
    shift
    local retry=1
    while [[ $retry -le $HELM_RETRY_ATTEMPTS ]]; do
        if kubectl --request-timeout="${KUBECTL_REQUEST_TIMEOUT}" "$@"; then
            return 0
        fi
        if [[ $retry -lt $HELM_RETRY_ATTEMPTS ]]; then
            echo "${description} failed (attempt ${retry}/${HELM_RETRY_ATTEMPTS}), retry..." >&2
            sleep $((HELM_RETRY_DELAY * retry))
        fi
        retry=$((retry + 1))
    done
    echo "$(tput -T xterm setaf 1)::error title=${description} failed after ${HELM_RETRY_ATTEMPTS} attempts $(tput -T xterm sgr0)" >&2
    return 1
}

helm_list_with_retry() {
    # helm list occasionally fails with transient stream errors (e.g. timeout
    # when reading response body). Retry a few times and return non-zero if all
    # attempts fail, so callers never treat a failed query as an empty list.
    retry_helm_operation "helm list" "$HELM_RETRY_ATTEMPTS" list -n kb-system --all "$@"
}

helm_get_with_retry() {
    retry_helm_operation "helm get" "$HELM_RETRY_ATTEMPTS" get "$@"
}

helm_upgrade_with_retry() {
    retry_helm_operation "helm upgrade" "$HELM_UPGRADE_RETRY_ATTEMPTS" upgrade "$@"
}

get_helm_release_status() {
    local release_name=$1
    local list_output=""
    if ! list_output=$(helm_list_with_retry --filter "^${release_name}$" --output json); then
        echo "unknown"
        return 1
    fi
    echo "${list_output}" | yq e '.[0].status // "unknown"' -
}

rollback_abnormal_release() {
    local release_name=$1
    local release_status
    if ! release_status=$(get_helm_release_status "${release_name}"); then
        echo "$(tput -T xterm setaf 1)::error title=failed to query release ${release_name} status, skip rollback to avoid rolling back a healthy release $(tput -T xterm sgr0)"
        return 1
    fi
    if [[ -z "${release_status}" || "${release_status}" == "deployed" || "${release_status}" == "unknown" ]]; then
        return 0
    fi

    echo "release ${release_name} status is ${release_status}, rollback to previous revision before upgrade"
    if ! retry_helm_operation "helm rollback ${release_name}" "$HELM_RETRY_ATTEMPTS" rollback -n kb-system "${release_name}" >/dev/null; then
        echo "$(tput -T xterm setaf 1)::error title=failed to rollback release ${release_name}, skip upgrade to avoid upgrading over a broken release $(tput -T xterm sgr0)"
        return 1
    fi
    local retry=0
    local max_retry=60
    while [[ $retry -lt $max_retry ]]; do
        sleep 2
        release_status=$(get_helm_release_status "${release_name}")
        if [[ "${release_status}" == "deployed" ]]; then
            echo "release ${release_name} rollback success, status: deployed"
            return 0
        fi
        retry=$((retry + 1))
    done
    echo "$(tput -T xterm setaf 1)::error title=release ${release_name} rollback timeout, current status: ${release_status} $(tput -T xterm sgr0)"
    return 1
}

upgrade_charts_addon() {
    if [[ ! -f "${MANIFESTS_FILE}" ]]; then
        echo "$(tput -T xterm setaf 1)::error title=Not found manifests file:${MANIFESTS_FILE} $(tput -T xterm sgr0)"
        return
    fi

    upgrade_flag=0
    local upgrade_failed=0
    local list_output=""
    if ! list_output=$(helm_list_with_retry); then
        echo "$(tput -T xterm setaf 1)::error title=failed to list deployed addons, abort upgrade to avoid silently skipping all addons $(tput -T xterm sgr0)"
        exit 1
    fi
    deploy_addons=$(echo "${list_output}" | (grep "kb-addon-" || true) | awk '$8 != "uninstalled" && $8 != "superseded" {print $1}')
    charts_name=$(yq e "to_entries|map(.key)|.[]"  ${MANIFESTS_FILE})
    kubeblocks_version="$(helm_get_with_retry metadata -n kb-system kubeblocks | (grep "VERSION:" | grep -v "APP_VERSION:" || true ) | awk '{print $2}')"
    for chart_name in $(echo "$charts_name"); do
        # check engine type
        chart_type=$(yq e "."${chart_name}"[0].type"  ${MANIFESTS_FILE})
        if [[ "$chart_type" != "engine" ]]; then
            continue
        fi

        # check deploy addon
        deploy_flag=0
        deploy_addon_tmp=""
        for deploy_addon in $(echo "$deploy_addons"); do
            if [[ "kb-addon-${chart_name}" == "${deploy_addon}" ]]; then
                deploy_flag=1
                deploy_addon_tmp="${deploy_addon}"
                break
            fi
        done

        if [[ $deploy_flag -eq 0 || -z "${deploy_addon_tmp}" ]]; then
            continue
        fi
        # rollback abnormal release before upgrade
        if ! rollback_abnormal_release "${deploy_addon_tmp}"; then
            echo "$(tput -T xterm setaf 1)::error title=skip upgrade addon ${chart_name} due to abnormal release:${deploy_addon_tmp} $(tput -T xterm sgr0)"
            continue
        fi

        # check deploy addon commit id
        deploy_addon_commit_id=""
        deploy_chart_version=""
        if [[ -n "${deploy_addon_tmp}" ]]; then
            deploy_addon_commit_id="$(helm_get_with_retry notes -n kb-system ${deploy_addon_tmp} | (grep "Commit ID:" || true) | awk '{print $3}')"
            deploy_chart_version=$(helm_get_with_retry metadata -n kb-system ${deploy_addon_tmp} | (grep "VERSION:" | grep -v "APP_VERSION:" || true ) | awk '{print $2}')
        fi

        is_enterprise=$(yq e "."${chart_name}"[0].isEnterprise"  ${MANIFESTS_FILE})
        chart_version_list=$(yq e "."${chart_name}"[].version"  ${MANIFESTS_FILE})
        chart_version=""
        chart_index=0
        # compare same version
        for chartVersion in $(echo "$chart_version_list"); do
            if [[ "$chartVersion" == "$deploy_chart_version" ]]; then
                chart_version="$chartVersion"
                is_enterprise=$(yq e "."${chart_name}"[${chart_index}].isEnterprise"  ${MANIFESTS_FILE})
                break
            fi
            chart_index=$(( $chart_index + 1 ))
        done

        # compare same head version
        if [[ -z "$chart_version" ]]; then
            chart_index=0
            for chart_version_tmp in $(echo "$chart_version_list"); do
                chart_version_compare=${chart_version_tmp%-*}
                deploy_chart_version_tmp=${deploy_chart_version%-*}
                if [[ "$chart_version_compare" == "$deploy_chart_version_tmp" ]]; then
                    chart_version="$chart_version_tmp"
                    is_enterprise=$(yq e "."${chart_name}"[${chart_index}].isEnterprise"  ${MANIFESTS_FILE})
                    break
                fi
                chart_index=$(( $chart_index + 1 ))
            done
        fi

        # compare same head2 version
        if [[ -z "$chart_version" ]]; then
            chart_index=0
            for chart_version_tmp in $(echo "$chart_version_list"); do
                chart_version_compare=${chart_version_tmp%-*}
                chart_version_compare=${chart_version_compare%.*}
                deploy_chart_version_tmp=${deploy_chart_version%-*}
                deploy_chart_version_tmp=${deploy_chart_version_tmp%.*}
                if [[ "$chart_version_compare" == "$deploy_chart_version_tmp" ]]; then
                    chart_version="$chart_version_tmp"
                    is_enterprise=$(yq e "."${chart_name}"[${chart_index}].isEnterprise"  ${MANIFESTS_FILE})
                    break
                fi
                chart_index=$(( $chart_index + 1 ))
            done
        fi

        # compare with kubeblocks same head2 version
        if [[ -z "$chart_version" ]]; then
            chart_index=0
            for chart_version_tmp in $(echo "$chart_version_list"); do
                chart_version_compare=${chart_version_tmp%-*}
                chart_version_compare=${chart_version_compare%.*}
                kubeblocks_version_tmp=${kubeblocks_version%-*}
                kubeblocks_version_tmp=${kubeblocks_version_tmp%.*}
                if [[ "$chart_version_compare" == "$kubeblocks_version_tmp" ]]; then
                    chart_version="$chart_version_tmp"
                    is_enterprise=$(yq e "."${chart_name}"[${chart_index}].isEnterprise"  ${MANIFESTS_FILE})
                    break
                fi
                chart_index=$(( $chart_index + 1 ))
            done
        fi

        helm_chart_repo_tmp="${KB_REPO_NAME}"
        if [[ "$is_enterprise" == "true" ]]; then
            helm_chart_repo_tmp="${KB_ENT_REPO_NAME}"
        fi
        if ! retry_helm_operation "helm pull ${chart_name}" "$HELM_RETRY_ATTEMPTS" pull ${helm_chart_repo_tmp}/${chart_name} --version ${chart_version} --untar >/dev/null; then
            upgrade_failed=1
            echo "$(tput -T xterm setaf 1)::error title=skip upgrade addon ${chart_name}: failed to pull chart $(tput -T xterm sgr0)"
            echo ""
            continue
        fi
        release_addon_commit_id=""
        release_addon_note_path="${chart_name}/templates/NOTES.txt"
        if [[ -f "${release_addon_note_path}" ]]; then
            release_addon_commit_id=$(cat "${release_addon_note_path}" | (grep "Commit ID:" || true) | awk '{print $3}')
        fi

        rm -rf ./${chart_name}
        if [[ -n "$deploy_addon_commit_id" && -n "$release_addon_commit_id" && "$deploy_addon_commit_id" == "$release_addon_commit_id" ]]; then
            echo "$(tput -T xterm setaf 3)skip upgrade addon ${chart_name} ${chart_version} with the same commit id$(tput -T xterm sgr0)"
            echo ""
            continue
        fi

        upgrade_flag=1
        echo "deploy addon commit id:  ${deploy_addon_commit_id}"
        echo "release addon commit id: ${release_addon_commit_id}"
        echo "helm upgrade -n kb-system ${deploy_addon_tmp} ${helm_chart_repo_tmp}/${chart_name} --version ${chart_version} --reset-then-reuse-values"
        if ! helm_upgrade_with_retry -n kb-system "${deploy_addon_tmp}" "${helm_chart_repo_tmp}/${chart_name}" --version "${chart_version}" --reset-then-reuse-values; then
            upgrade_failed=1
            echo "$(tput -T xterm setaf 1)::error title=upgrade addon ${chart_name} ${chart_version} failed $(tput -T xterm sgr0)" >&2
            echo ""
            continue
        fi
        echo "$(tput -T xterm setaf 2)upgrade addon ${chart_name} ${chart_version} success $(tput -T xterm sgr0)"
        echo ""
    done

    if [[ $upgrade_failed -ne 0 ]]; then
        echo "$(tput -T xterm setaf 1)::error title=one or more addons failed to upgrade $(tput -T xterm sgr0)" >&2
        return 1
    fi

    if [[ $upgrade_flag -eq 0 ]]; then
        return
    fi

    case $chart_name in
        damengdb|goldendb|kingbase|oceanbase|tdsql)
            patch_cmpd_image_pull_secrets "$chart_name"
        ;;
    esac

    echo "annotate unavailable componentDefinition"
    unavailable_cmpds=$(retry_kubectl_operation "get componentDefinitions" get componentDefinition | (grep "Unavailable" || true) | awk '{print $1}')
    if [[ -n "${unavailable_cmpds}" ]]; then
        for unavailable_cmpd in $(echo "$unavailable_cmpds"); do
            retry_kubectl_operation "annotate componentDefinition ${unavailable_cmpd}" annotate componentDefinition $unavailable_cmpd apps.kubeblocks.io/skip-immutable-check=true --overwrite=true || true
        done
    fi
}

patch_cmpd_image_pull_secrets() {
    resource_cd_tmp=${1-""}
    if [[ -z "${resource_cd_tmp}" ]]; then
        return
    fi
    echo "patch ${resource_cd_tmp} componentDefinition imagePullSecrets"
    patch_resource_lists=$(retry_kubectl_operation "get componentDefinitions for ${resource_cd_tmp}" get componentDefinition -l app.kubernetes.io/instance=kb-addon-${resource_cd_tmp} | awk 'NR>1{print $1}')
    for patch_resource in $(echo "${patch_resource_lists}"); do
        retry_kubectl_operation "patch componentDefinition ${patch_resource}" patch --type json -p '[{"op": "replace", "path": "/spec/runtime/imagePullSecrets", "value": [{"name":"aliyun-cn"}]}]' componentDefinition ${patch_resource} || true
    done
}


main() {
    local KB_REPO_NAME="kb-charts"
    local KB_REPO_URL="https://apecloud.github.io/helm-charts"
    local KB_ENT_REPO_NAME="kb-ent-charts"
    local KB_ENT_REPO_URL="https://jihulab.com/api/v4/projects/${CHART_PROJECT_ID}/packages/helm/stable"
    if [[ "${ADD_CHART}" == "true" ]]; then
        add_chart_repo
    else
        KB_REPO_NAME="kubeblocks-addons"
        KB_REPO_URL="https://jihulab.com/api/v4/projects/150246/packages/helm/stable"
    fi

    upgrade_charts_addon
}

main "$@"
