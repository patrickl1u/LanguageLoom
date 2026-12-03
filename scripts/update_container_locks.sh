#!/usr/bin/env bash
set -euo pipefail

readonly REQUIRED_UV_VERSION="0.11.23"
readonly LOCK_EXCLUDE_NEWER="2026-08-16T00:00:00Z"
readonly TARGET_PLATFORM="x86_64-manylinux_2_28"
readonly SUPPORTED_PYTHON_VERSIONS=("3.11")
readonly CUSTOM_COMMAND="bash scripts/update_container_locks.sh"
readonly PROVENANCE_SCHEMA="anki-builder-container-lock-provenance-v1"

mode="${1:---check}"
if [[ "$mode" != "--check" && "$mode" != "--update" ]]; then
  echo "usage: $0 [--check|--update]" >&2
  exit 2
fi

uv_bin="${ANKI_BUILDER_UV_BIN:-uv}"
actual_uv_version="$("$uv_bin" --version | awk '{print $2}')"
if [[ "$actual_uv_version" != "$REQUIRED_UV_VERSION" ]]; then
  echo "uv ${REQUIRED_UV_VERSION} is required; found ${actual_uv_version:-unknown}" >&2
  exit 1
fi

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
generated_dir="$(mktemp -d)"
trap 'rm -rf "$generated_dir"' EXIT
cd "$repo_root"

common_args=(
  --python-platform "$TARGET_PLATFORM"
  --generate-hashes
  --emit-index-url
  --annotation-style line
  --exclude-newer "$LOCK_EXCLUDE_NEWER"
  --custom-compile-command "$CUSTOM_COMMAND"
  --no-config
  --no-progress
  --quiet
)

lock_provenance() {
  local identity="$1"
  shift
  {
    printf '%s\0%s\0' "$PROVENANCE_SCHEMA" "$identity"
    local relative_path byte_count
    for relative_path in "$@"; do
      byte_count="$(wc -c < "$repo_root/$relative_path" | tr -d '[:space:]')"
      printf '%s\0%s\0' "$relative_path" "$byte_count"
      command cat "$repo_root/$relative_path"
      printf '\0'
    done
  } | sha256sum | cut -d ' ' -f 1
}

stamp_lock() {
  local lock_path="$1"
  local identity="$2"
  shift 2
  local provenance stamped_path
  provenance="$(lock_provenance "$identity" "$@")"
  stamped_path="${lock_path}.stamped"
  {
    printf '# anki-builder-lock-target: %s\n' "$identity"
    printf '# anki-builder-lock-provenance: sha256:%s\n' "$provenance"
    command cat "$lock_path"
  } > "$stamped_path"
  mv "$stamped_path" "$lock_path"
}

script_input="scripts/update_container_locks.sh"
build_input="requirements-container-build.txt"

for python_version in "${SUPPORTED_PYTHON_VERSIONS[@]}"; do
  version_suffix="py${python_version/./}"
  build_lock="requirements-container-build-${version_suffix}.lock"
  app_lock="requirements-container-${version_suffix}.lock"
  test_lock="requirements-container-test-${version_suffix}.lock"

  build_identity="build|python=${python_version}|platform=${TARGET_PLATFORM}|index=pypi|uv=${REQUIRED_UV_VERSION}|exclude-newer=${LOCK_EXCLUDE_NEWER}"
  "$uv_bin" pip compile \
    "$build_input" \
    --python-version "$python_version" \
    --only-binary :all: \
    "${common_args[@]}" \
    --output-file "$generated_dir/$build_lock"
  stamp_lock \
    "$generated_dir/$build_lock" \
    "$build_identity" \
    "$script_input" \
    "$build_input"

  app_identity="app|python=${python_version}|platform=${TARGET_PLATFORM}|index=pypi+torch-cpu-routing|uv=${REQUIRED_UV_VERSION}|exclude-newer=${LOCK_EXCLUDE_NEWER}"
  "$uv_bin" pip compile \
    requirements-container.txt \
    --python-version "$python_version" \
    --torch-backend cpu \
    --build-constraints "$generated_dir/$build_lock" \
    "${common_args[@]}" \
    --output-file "$generated_dir/$app_lock"
  stamp_lock \
    "$generated_dir/$app_lock" \
    "$app_identity" \
    "$script_input" \
    "$build_input" \
    requirements-container.txt

  test_identity="test|python=${python_version}|platform=${TARGET_PLATFORM}|index=pypi|app-constraint=${app_lock}|uv=${REQUIRED_UV_VERSION}|exclude-newer=${LOCK_EXCLUDE_NEWER}"
  "$uv_bin" pip compile \
    requirements-container-test.txt \
    --python-version "$python_version" \
    --constraints "$generated_dir/$app_lock" \
    --build-constraints "$generated_dir/$build_lock" \
    --no-annotate \
    "${common_args[@]}" \
    --output-file "$generated_dir/$test_lock"
  stamp_lock \
    "$generated_dir/$test_lock" \
    "$test_identity" \
    "$script_input" \
    "$build_input" \
    requirements-container.txt \
    requirements-container-test.txt
done

runtime_identity="runtime|python=3.11|platform=${TARGET_PLATFORM}|indexes=pytorch-cu128,pypi|source=indextts-full-sha|uv=${REQUIRED_UV_VERSION}|exclude-newer=${LOCK_EXCLUDE_NEWER}"
"$uv_bin" pip compile \
  requirements-container-runtime.txt \
  requirements-indextts.txt \
  requirements-indextts-source.txt \
  --python-version 3.11 \
  --torch-backend cu128 \
  --default-index https://download.pytorch.org/whl/cu128 \
  --index https://pypi.org/simple \
  --no-emit-package indextts \
  --build-constraints "$generated_dir/requirements-container-build-py311.lock" \
  "${common_args[@]}" \
  --output-file "$generated_dir/requirements-container-runtime.lock"
stamp_lock \
  "$generated_dir/requirements-container-runtime.lock" \
  "$runtime_identity" \
  "$script_input" \
  "$build_input" \
  requirements-container-runtime.txt \
  requirements-indextts.txt \
  requirements-indextts-source.txt

lock_names=(
  requirements-container-build-py311.lock
  requirements-container-runtime.lock
  requirements-container-py311.lock
  requirements-container-test-py311.lock
)

if [[ "$mode" == "--update" ]]; then
  for lock_name in "${lock_names[@]}"; do
    install -m 0644 "$generated_dir/$lock_name" "$repo_root/$lock_name"
  done
  echo "Updated ${#lock_names[@]} container lock files."
  exit 0
fi

stale=0
for lock_name in "${lock_names[@]}"; do
  if ! cmp -s "$generated_dir/$lock_name" "$repo_root/$lock_name"; then
    echo "$lock_name is stale; run $CUSTOM_COMMAND --update" >&2
    stale=1
  fi
done
exit "$stale"
