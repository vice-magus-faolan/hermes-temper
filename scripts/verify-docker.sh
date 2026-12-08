#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
set -euo pipefail
cd "$(git rev-parse --show-toplevel)"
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

# Never mount the checkout or untracked/ignored artifacts. Sources are baked read-only.
printf 'Testing committed checkout %s\n' "$(git rev-parse HEAD)"
git -c tar.umask=0022 archive HEAD | tar -x -C "$stage"
# Reuse one repository-owned image tag; run by the ID returned by this build,
# so a concurrent verifier updating the tag cannot change our tested bytes.
docker build --iidfile "$stage/image-id" --tag "$image" --file "$stage/verification/Dockerfile" "$stage"
read -r built_image < "$stage/image-id" || [[ -n ${built_image:-} ]]
docker run --rm --pull=never --name "$name" --label "$label" --network none --read-only \
    --user 65532:65532 --cap-drop ALL --security-opt no-new-privileges \
    --tmpfs /scratch:rw,nosuid,nodev,noexec,size=64m,mode=1777 "$built_image"
