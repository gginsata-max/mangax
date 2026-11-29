#!/usr/bin/env bash
# Kullanim: build_native_packages.sh <x86_64|aarch64|riscv64> <surum>
# Saf-Python paket: DEB / RPM / Arch / APK uretir; riscv64 haric tum dagitimlarda kurulum dogrulamasi yapar.
set -euo pipefail

ARCH="${1:-x86_64}"
VERSION="${2:-2.0.0}"

case "${ARCH}" in
  x86_64|amd64)  ARCH=x86_64;  PLATFORM=linux/amd64;   DEB_ARCH=amd64 ;;
  aarch64|arm64) ARCH=aarch64; PLATFORM=linux/arm64;   DEB_ARCH=arm64 ;;
  riscv64)       ARCH=riscv64; PLATFORM=linux/riscv64; DEB_ARCH=riscv64 ;;
  *) echo "[!] Desteklenmeyen mimari: ${ARCH}" >&2; exit 1 ;;
esac

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
DIST_DIR="${ROOT_DIR}/dist"
BUILD_DIR="${ROOT_DIR}/build"
STAGE="${BUILD_DIR}/stage-${ARCH}"
HOST_UID="$(id -u)"; HOST_GID="$(id -g)"
ALPINE_DIR="${SCRIPT_DIR}/alpine"

mkdir -p "${DIST_DIR}" "${BUILD_DIR}"
rm -rf "${STAGE}"
install -d "${STAGE}/usr/bin" "${STAGE}/usr/share/manga-reader/mobile_app" "${STAGE}/usr/share/applications" \
  "${STAGE}/usr/share/icons/hicolor/scalable/apps" "${STAGE}/usr/share/metainfo" "${STAGE}/usr/share/doc/manga-reader"
install -m644 "${ROOT_DIR}"/mobile_app/*.py "${STAGE}/usr/share/manga-reader/mobile_app/"
install -m644 "${ROOT_DIR}/mobile_app/README.md" "${STAGE}/usr/share/doc/manga-reader/README.md"
install -m644 "${ALPINE_DIR}/dev.hobi.MangaReader.desktop" "${STAGE}/usr/share/applications/"
install -m644 "${ALPINE_DIR}/dev.hobi.MangaReader.svg" "${STAGE}/usr/share/icons/hicolor/scalable/apps/"
install -m644 "${ALPINE_DIR}/dev.hobi.MangaReader.metainfo.xml" "${STAGE}/usr/share/metainfo/"
cat > "${STAGE}/usr/bin/manga-reader" <<'WRAP'
#!/bin/sh
PYTHONPATH=/usr/share/manga-reader exec python3 -m mobile_app.reader "$@"
WRAP
chmod 0755 "${STAGE}/usr/bin/manga-reader"

if find "${STAGE}" \( -name ".env" -o -name "*.db" -o -name "*.pem" -o -name "*.key" -o -name "*.pdf" \) | grep -q .; then
  echo "[!] HATA: staging icinde gizli/veritabani/PDF dosyasi bulundu" >&2; exit 1
fi

pkg() { # <format> <nfpm-arch>
  sed -e "s/__ARCH__/$2/g" -e "s/__VERSION__/${VERSION}/g" "${SCRIPT_DIR}/nfpm/nfpm.yaml" > "${BUILD_DIR}/nfpm-$1-${ARCH}.yaml"
  docker run --rm --user "${HOST_UID}:${HOST_GID}" -v "${ROOT_DIR}:/work" -v "${STAGE}:/stage:ro" -w /work \
    ghcr.io/goreleaser/nfpm:latest package -f "/work/build/nfpm-$1-${ARCH}.yaml" -p "$1" -t /work/dist/
}
pkg deb "${DEB_ARCH}"
pkg rpm "${ARCH}"
pkg apk "${ARCH}"
pkg archlinux "${ARCH}"

DEB_PKG="$(basename "$(ls -1 "${DIST_DIR}"/manga-reader*"${VERSION}"*_"${DEB_ARCH}".deb | head -n1)")"
RPM_PKG="$(basename "$(ls -1 "${DIST_DIR}"/manga-reader*"${VERSION}"*."${ARCH}".rpm | head -n1)")"
APK_PKG="$(basename "$(ls -1 "${DIST_DIR}"/manga-reader*"${VERSION}"*_"${ARCH}".apk | head -n1)")"
ARCH_PKG="$(basename "$(ls -1 "${DIST_DIR}"/manga-reader*"${VERSION}"*-"${ARCH}".pkg.tar.zst | head -n1)")"

CHECK='manga-reader --help | grep -q -- "--resume" && echo INSTALL_OK'

echo "--- Debian (${DEB_ARCH}) kurulum testi ---"
docker run --rm --platform "${PLATFORM}" -v "${DIST_DIR}:/dist:ro" debian:trixie-slim \
  bash -euo pipefail -c "apt-get update -qq && apt-get install -y -qq /dist/${DEB_PKG} >/dev/null && ${CHECK}"

echo "--- Alpine (${ARCH}) kurulum testi ---"
docker run --rm --platform "${PLATFORM}" -v "${DIST_DIR}:/dist:ro" alpine:3.21 \
  sh -eu -c "apk add --no-cache --allow-untrusted /dist/${APK_PKG} >/dev/null && ${CHECK}"

if [ "${ARCH}" != "riscv64" ]; then
  echo "--- Fedora (${ARCH}) kurulum testi ---"
  docker run --rm --platform "${PLATFORM}" -v "${DIST_DIR}:/dist:ro" fedora:41 \
    bash -euo pipefail -c "dnf install -y -q /dist/${RPM_PKG} >/dev/null && ${CHECK}"
fi
if [ "${ARCH}" = "x86_64" ]; then
  echo "--- Arch Linux (x86_64) kurulum testi ---"
  docker run --rm --platform linux/amd64 -v "${DIST_DIR}:/dist:ro" archlinux:latest \
    bash -euo pipefail -c "pacman -Sy --noconfirm >/dev/null && pacman -U --noconfirm /dist/${ARCH_PKG} >/dev/null && ${CHECK}"
else
  echo "--- Arch (${ARCH}) arsiv dogrulamasi ---"
  tar --zstd -tf "${DIST_DIR}/${ARCH_PKG}" | grep -q 'usr/bin/manga-reader' && echo ARCH_TAR_OK
fi
ls -lh "${DIST_DIR}/"*"${VERSION}"*"${ARCH}"* "${DIST_DIR}/"*"${VERSION}"*"${DEB_ARCH}"* 2>/dev/null || true
