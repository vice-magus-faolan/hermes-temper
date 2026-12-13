#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
set -euo pipefail

usage() {
    printf 'Usage: bash scripts/verify-docker.sh [--unit [test-name-pattern]]\n'
    printf 'No arguments: full pinned-stock verification of committed HEAD.\n'
    printf '%s\n' '--unit: unit tests only, using indexed files with current working bytes.'
    printf '%s\n' 'Reuses the local stock verifier image, or set TEMPER_UNIT_IMAGE to a trusted local sha256 image ID.'
}

unit=false
unit_args=()
if (( $# )); then
    case $1 in
        --help|-h) if (( $# == 1 )); then usage; exit 0; fi ;;
        --unit)
            if (( $# == 1 )); then
                unit=true
            elif (( $# == 2 )) && [[ -n $2 && $2 != -* ]]; then
                unit=true
                unit_args=(-k "$2")
            fi
            ;;
    esac
    if ! "$unit"; then usage >&2; exit 2; fi
fi

cd -P "$(git rev-parse --show-toplevel)"
repo_env=${RUNNER_TEMP:-${TMPDIR:?set TMPDIR to an owned scratch parent}}
stage=$(mktemp -d "$repo_env/temper-verify.XXXXXXXX")
name=${stage##*/}
label="org.hermes-temper.verify=$name"
image=hermes-temper-verifier:stock-v0.23.6

cleanup() {
    local product_rc=$? cleanup_rc=0 kind ids query_rc
    trap - EXIT
    # This verifier only allocates a container. No Compose stack, volumes or networks.
    if ids=$(docker container ls -aq --filter "label=$label"); then
        if [[ -n $ids ]]; then
            # At most the one container allocated by docker run below.
            docker container rm -f "$ids" || cleanup_rc=1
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
    printf 'verification_exit=%s cleanup_exit=%s\n' "$product_rc" "$cleanup_rc"
    if [[ $product_rc != 0 ]]; then exit "$product_rc"; fi
    exit "$cleanup_rc"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

docker_args=(--rm --pull=never --name "$name" --label "$label" --network none --read-only
    --user 65532:65532 --cap-drop ALL --security-opt no-new-privileges
    --tmpfs /scratch:rw,nosuid,nodev,noexec,size=64m,mode=1777)

run_unit() {
    local image_ref=${TEMPER_UNIT_IMAGE:-$image} info snapshot=$stage/inputs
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
    docker run "${docker_args[@]}" --mount "type=bind,source=$snapshot,target=/candidate,readonly" \
        --workdir /candidate --entrypoint python \
        --env PATH=/opt/runtime/bin:/usr/local/bin:/usr/bin:/bin --env PYTHONPATH=/candidate:/opt/hermes \
        --env HOME=/scratch --env TMPDIR=/scratch --env HERMES_HOME=/scratch/hermes \
        --env XDG_CACHE_HOME=/scratch/cache --env PYTHONDONTWRITEBYTECODE=1 \
        "$unit_image" -P -B -m unittest discover -s /candidate/tests -v "${unit_args[@]}"
}

head=$(git rev-parse --verify HEAD)
if "$unit"; then
    run_unit
    exit
fi

printf 'Testing committed checkout %s\n' "$head"
git -c tar.umask=0022 archive "$head" | tar -x -C "$stage"
# Reuse one repository-owned image tag; run by the ID returned by this build,
# so a concurrent verifier updating the tag cannot change our tested bytes.
docker build --iidfile "$stage/image-id" --tag "$image" --file "$stage/verification/Dockerfile" "$stage"
read -r built_image < "$stage/image-id" || [[ -n ${built_image:-} ]]
printf 'Running image %s\n' "$built_image"
docker run "${docker_args[@]}" "$built_image"
