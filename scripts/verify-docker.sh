#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
set -euo pipefail

# Tested stock Hermes releases: version and full upstream commit of its v-tag.
# The first entry is the default image for --unit. The hosted matrix reads this
# table through --list, so adding a release is one line here (see README).
pins=(
    "0.23.6 a6d60eda2aa6d0bf59189a79647ca8e35600a141"
    "1.0.7 364f6582025d4c9c85690e1030924699f175b02d"
    "1.0.8 a6a705983d77be85fa50121eb5f7768f4f6c321d"
)

usage() {
    printf 'Usage: bash scripts/verify-docker.sh [--hermes VERSION | --list | --unit [test-name-pattern]]\n'
    printf 'No arguments: full stock verification of committed HEAD on every tested release.\n'
    printf '%s\n' '--hermes VERSION: full verification on one tested release.'
    printf '%s\n' '--list: print the tested release versions, one per line.'
    printf '%s\n' '--unit: unit tests only, using indexed files with current working bytes.'
    printf '%s\n' 'Reuses the local stock verifier image, or set TEMPER_UNIT_IMAGE to a trusted local sha256 image ID.'
    printf 'Tested releases:'
    printf ' %s' "${pins[@]%% *}"
    printf '\n'
}

pin_commit() {
    local entry
    for entry in "${pins[@]}"; do
        if [[ ${entry%% *} == "$1" ]]; then printf '%s\n' "${entry#* }"; return 0; fi
    done
    return 1
}

unit=false
unit_args=()
selected=("${pins[@]%% *}")
if (( $# )); then
    valid=false
    case $1 in
        --help|-h) if (( $# == 1 )); then usage; exit 0; fi ;;
        --list) if (( $# == 1 )); then printf '%s\n' "${pins[@]%% *}"; exit 0; fi ;;
        --hermes)
            if (( $# == 2 )) && pin_commit "$2" >/dev/null; then
                valid=true
                selected=("$2")
            fi
            ;;
        --unit)
            if (( $# == 1 )); then
                valid=true
            elif (( $# == 2 )) && [[ -n $2 && $2 != -* ]]; then
                valid=true
                unit_args=(-k "$2")
            fi
            unit=$valid
            ;;
    esac
    if ! "$valid"; then usage >&2; exit 2; fi
fi

cd -P "$(git rev-parse --show-toplevel)"
repo_env=${RUNNER_TEMP:-${TMPDIR:?set TMPDIR to an owned scratch parent}}
stage=$(mktemp -d "$repo_env/temper-verify.XXXXXXXX")
name=${stage##*/}
label="org.hermes-temper.verify=$name"
image_repo=hermes-temper-verifier
outcomes=()

cleanup() {
    local product_rc=$? cleanup_rc=0 kind ids query_rc outcome
    trap - EXIT
    # This verifier only allocates containers, one at a time. No Compose stack, volumes or networks.
    if ids=$(docker container ls -aq --filter "label=$label"); then
        if [[ -n $ids ]]; then
            # shellcheck disable=SC2086  # IDs are whitespace-separated hex.
            docker container rm -f $ids || cleanup_rc=1
        fi
    else
        cleanup_rc=1
    fi
    for kind in container volume network; do
        query_rc=0
        if [[ $kind == container ]]; then
            ids=$(docker container ls -aq --filter "label=$label") || query_rc=$?
        else
            ids=$(docker "$kind" ls -q --filter "label=$label") || query_rc=$?
        fi
        printf 'cleanup %s query_exit=%s remaining=%s\n' "$kind" "$query_rc" "${ids:-none}"
        if [[ $query_rc != 0 || -n $ids ]]; then cleanup_rc=1; fi
    done
    rm -rf -- "$stage" || cleanup_rc=1
    for outcome in "${outcomes[@]}"; do printf 'hermes_outcome %s\n' "$outcome"; done
    printf 'verification_exit=%s cleanup_exit=%s\n' "$product_rc" "$cleanup_rc"
    if [[ $product_rc != 0 ]]; then exit "$product_rc"; fi
    exit "$cleanup_rc"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

docker_args=(--rm --pull=never --label "$label" --network none --read-only
    --user 65532:65532 --cap-drop ALL --security-opt no-new-privileges
    --tmpfs /scratch:rw,nosuid,nodev,noexec,size=64m,mode=1777)

run_unit() {
    local image_ref=${TEMPER_UNIT_IMAGE:-$image_repo:stock-v${pins[0]%% *}} info snapshot=$stage/inputs
    if [[ -n ${TEMPER_UNIT_IMAGE:-} && ! $image_ref =~ ^sha256:[0-9a-f]{64}$ ]]; then
        printf 'TEMPER_UNIT_IMAGE must be a full local sha256 image ID.\n' >&2
        return 2
    fi
    # Docker's --mount argument is a CSV record.
    if [[ $snapshot != /* || $snapshot == *,* || $snapshot == *\"* || $snapshot == *$'\n'* ]]; then
        printf 'Unit verification needs an absolute scratch path without commas, double quotes or newlines.\n' >&2
        return 2
    fi
    if ! info=$(docker image inspect --format '{{.Id}}{{with index .Config "Volumes"}} volumes{{end}}' "$image_ref"); then
        printf 'No usable local unit image: %s. Select a compatible local image or run the full verifier to build one.\n' "$image_ref" >&2
        return 1
    fi
    if [[ ! $info =~ ^sha256:[0-9a-f]{64}$ ]]; then
        printf 'Unit verification requires a local image with no declared volumes.\n' >&2
        return 1
    fi
    local unit_image=$info

    printf 'Testing indexed working inputs at base HEAD %s (unit tests only; native checks skipped)\n' "$head"
    if (( ${#unit_args[@]} )); then printf 'Test name filter: %q\n' "${unit_args[1]}"; fi
    # Only this readable child is mounted; its parent remains private (0700).
    mkdir -m 755 -- "$snapshot"
    (umask 022; python3 -I scripts/stage_unit_candidate.py "$snapshot")
    printf 'Running image %s\n' "$unit_image"
    # Mask any image-baked checkout. Keep only the snapshot and stock Hermes source
    # on PYTHONPATH; the CLI comparison tests use the pinned Hermes parser.
    docker run "${docker_args[@]}" --name "$name-unit" \
        --mount "type=bind,source=$snapshot,target=/candidate,readonly" \
        --workdir /candidate --entrypoint python \
        --env PATH=/opt/runtime/bin:/usr/local/bin:/usr/bin:/bin --env PYTHONPATH=/candidate:/opt/hermes \
        --env HOME=/scratch --env TMPDIR=/scratch --env HERMES_HOME=/scratch/hermes \
        --env XDG_CACHE_HOME=/scratch/cache --env PYTHONDONTWRITEBYTECODE=1 \
        "$unit_image" -P -B -m unittest discover -s /candidate/tests -v "${unit_args[@]}"
}

target_env() {
    target=(--env "TEMPER_EXPECTED_HERMES_VERSION=$1" --env "TEMPER_EXPECTED_HERMES_COMMIT=$2")
}

# Called from an || list, where errexit is off: every step returns its own failure.
verify_release() {
    local version=$1 commit built_image='' entry wrong rc target
    commit=$(pin_commit "$version") || return
    printf 'Verifying on stock Hermes v%s (%s)\n' "$version" "$commit"
    # Reuse one repository-owned tag per release; run by the ID returned by this build,
    # so a concurrent verifier updating the tag cannot change our tested bytes.
    docker build --iidfile "$stage/image-id-$version" --tag "$image_repo:stock-v$version" \
        --build-arg "HERMES_VERSION=$version" --build-arg "HERMES_COMMIT=$commit" \
        --file "$stage/src/verification/Dockerfile" "$stage/src" || return
    read -r built_image < "$stage/image-id-$version" || [[ -n $built_image ]] || return
    [[ $built_image =~ ^sha256:[0-9a-f]{64}$ ]] || return
    printf 'Running image %s for v%s\n' "$built_image" "$version"
    # The offline verifier must refuse every other expected release before testing this one.
    for entry in "${pins[@]}" "0.0.0 0000000000000000000000000000000000000000"; do
        wrong=${entry%% *}
        if [[ $wrong == "$version" ]]; then continue; fi
        target_env "$wrong" "${entry#* }"
        rc=0
        docker run "${docker_args[@]}" --name "$name-$version-reject-$wrong" "${target[@]}" \
            --entrypoint python "$built_image" scripts/native_verify.py --check-target || rc=$?
        if [[ $rc != 3 ]]; then
            printf 'Expected wrong-release rejection (exit 3) for v%s on v%s, got exit %s\n' "$wrong" "$version" "$rc" >&2
            return 1
        fi
        printf 'Rejected wrong expected release v%s on v%s\n' "$wrong" "$version"
    done
    target_env "$version" "$commit"
    docker run "${docker_args[@]}" --name "$name-$version" "${target[@]}" "$built_image"
}

head=$(git rev-parse --verify HEAD)
if "$unit"; then
    run_unit
    exit
fi

printf 'Testing committed checkout %s on Hermes %s\n' "$head" "${selected[*]}"
mkdir -- "$stage/src"
git -c tar.umask=0022 archive "$head" | tar -x -C "$stage/src"
failed=0
for version in "${selected[@]}"; do
    rc=0
    verify_release "$version" || rc=$?
    outcomes+=("v$version exit=$rc")
    printf 'Hermes v%s verification_exit=%s\n' "$version" "$rc"
    if [[ $rc != 0 ]]; then failed=1; fi
done
exit "$failed"
