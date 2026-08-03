#!/usr/bin/env bash
set -euo pipefail

package_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
source_dir="$package_dir/libfprint-src"
patch_file="$package_dir/patches/libfprint-goodix5125.patch"
base_repository=https://github.com/rootd/libfprint.git
base_commit=c4eae8cf45b2c045759003c4b4a952ceac84a8f7

for command in git meson ninja pkg-config; do
  if ! command -v "$command" >/dev/null 2>&1; then
    echo "Missing build command: $command" >&2
    exit 1
  fi
done

if [[ ! -f "$patch_file" ]]; then
  echo "Driver patch not found: $patch_file" >&2
  exit 1
fi

if [[ ! -d "$source_dir/.git" ]]; then
  if [[ -e "$source_dir" ]]; then
    echo "$source_dir exists but is not a Git checkout; move it aside first." >&2
    exit 1
  fi
  git clone "$base_repository" "$source_dir"
fi

git -C "$source_dir" fetch origin "$base_commit"
git -C "$source_dir" switch --detach "$base_commit"

if git -C "$source_dir" apply --reverse --check "$patch_file" >/dev/null 2>&1; then
  echo "The Goodix 5125 patch is already applied."
elif git -C "$source_dir" apply --check "$patch_file"; then
  git -C "$source_dir" apply "$patch_file"
else
  echo "The libfprint checkout is not in a state where the patch can be applied." >&2
  exit 1
fi

if [[ -d "$source_dir/build/meson-private" ]]; then
  meson setup --reconfigure "$source_dir/build" "$source_dir" \
    -Ddrivers=goodix5125 \
    -Ddoc=false \
    -Dgtk-examples=false \
    -Dintrospection=false
else
  meson setup "$source_dir/build" "$source_dir" \
    -Ddrivers=goodix5125 \
    -Ddoc=false \
    -Dgtk-examples=false \
    -Dintrospection=false
fi

meson compile -C "$source_dir/build"

library="$source_dir/build/libfprint/libfprint-2.so.2.0.0"
if [[ ! -f "$library" ]]; then
  echo "Build finished without the expected library: $library" >&2
  exit 1
fi

echo "Built: $library"
sha256sum "$library"
