#!/usr/bin/env bash
# Kullanim: build_flatpak.sh <x86_64|aarch64> <surum>
set -euo pipefail
ARCH="${1:-x86_64}"
VERSION="${2:-2.0.0}"
case "${ARCH}" in x86_64|aarch64) ;; *) echo "[!] Flatpak mimarisi desteklenmiyor: ${ARCH} (GNOME runtime yalnizca x86_64/aarch64)" >&2; exit 1 ;; esac
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(cd "${SCRIPT_DIR}/../.." && pwd)"
BUILD_ROOT="${ROOT_DIR}/build"
REPO_DIR="${BUILD_ROOT}/flatpak-repo-${ARCH}"
BUNDLE_OUT="${ROOT_DIR}/dist/manga-reader-${VERSION}-${ARCH}.flatpak"
mkdir -p "${ROOT_DIR}/dist" "${REPO_DIR}"
flatpak-builder --arch="${ARCH}" --force-clean --disable-rofiles-fuse --repo="${REPO_DIR}" \
  "${BUILD_ROOT}/flatpak-build-${ARCH}" "${SCRIPT_DIR}/dev.hobi.MangaReader.yml"
flatpak build-bundle --arch="${ARCH}" "${REPO_DIR}" "${BUNDLE_OUT}" dev.hobi.MangaReader
rm -rf "${BUILD_ROOT}/flatpak-build-${ARCH}"
ls -lh "${BUNDLE_OUT}"
