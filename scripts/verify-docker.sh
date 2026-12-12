#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
set -euo pipefail

usage() {
    printf 'Usage: bash scripts/verify-docker.sh [--unit [test-name-pattern]]\n'
    printf 'No arguments: full pinned-stock verification of committed HEAD.\n'
    printf '%s\n' '--unit: unit tests only, using indexed files with current working bytes.'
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

# Never mount the checkout. Both modes bake their snapshot into the image.
head=$(git rev-parse --verify HEAD)
run_args=()
if "$unit"; then
    printf 'Testing working inputs at base HEAD %s (unit tests only; native checks skipped)\n' "$head"
    if (( ${#unit_args[@]} )); then printf 'Test name filter: %q\n' "${unit_args[1]}"; fi
    # The private stage root stays mode 0700; normalize the context below it
    # so Docker COPY stays readable to the non-root runner under a private umask.
    (umask 022; python3 -I scripts/stage_unit_candidate.py "$stage")
    run_args=(python -m unittest discover -s tests -v "${unit_args[@]}")
    # The unit runner needs writable scratch, not the native verifier's Hermes home setup.
    unit_env=(--env TMPDIR=/scratch)
else
    printf 'Testing committed checkout %s\n' "$head"
    git -c tar.umask=0022 archive "$head" | tar -x -C "$stage"
    unit_env=()
fi
# Reuse one repository-owned image tag; run by the ID returned by this build,
# so a concurrent verifier updating the tag cannot change our tested bytes.
docker build --iidfile "$stage/image-id" --tag "$image" --file "$stage/verification/Dockerfile" "$stage"
read -r built_image < "$stage/image-id" || [[ -n ${built_image:-} ]]
printf 'Running image %s\n' "$built_image"
docker run --rm --pull=never --name "$name" --label "$label" --network none --read-only \
    --user 65532:65532 --cap-drop ALL --security-opt no-new-privileges \
    --tmpfs /scratch:rw,nosuid,nodev,noexec,size=64m,mode=1777 "${unit_env[@]}" "$built_image" "${run_args[@]}"
