#!/usr/bin/env bash
# Install the pinned Relate CLI v1.5.0 matching pyproject.toml's relate-db==1.5.0
# (snapshot format v8). Verifies the official v1.5.0 release SHA-256 digest.
# Usage: bash scripts/install-relate-1.5.0.sh [install_dir]
set -euo pipefail

VERSION="1.5.0"
INSTALL_DIR="${1:-${HOME}/.local/bin}"
BASE_URL="https://github.com/relatedb/relate/releases/download/v${VERSION}"

OS="$(uname -s | tr '[:upper:]' '[:lower:]')"
ARCH="$(uname -m)"
case "${OS}:${ARCH}" in
  darwin:arm64|darwin:aarch64)
    ASSET="relate-darwin-arm64"
    EXPECTED_SHA="1f005bd8d1b7167446d6c95e4269905a331fa16197df86cb1476344fa1f03e5b"
    ;;
  darwin:x86_64|darwin:amd64)
    ASSET="relate-darwin-amd64"
    EXPECTED_SHA="eb2df5b75b48c0983ac075242bdfa94f986bea63a621bf4ee9b24c65fc18e855"
    ;;
  linux:x86_64|linux:amd64)
    ASSET="relate-linux-amd64"
    EXPECTED_SHA="fc4eec69a6bd1d6ece7a08fb058171d932aeee0ab4c53b6b8be194263a59dd1c"
    ;;
  linux:aarch64|linux:arm64)
    ASSET="relate-linux-arm64"
    EXPECTED_SHA="37a104fa1a8e0b2fe5cb92c6e9e3a44631c44afe2edf94f1765888d53493e9d9"
    ;;
  *)
    echo "install-relate-1.5.0.sh: unsupported platform ${OS}/${ARCH}" >&2
    exit 1
    ;;
esac

mkdir -p "$INSTALL_DIR"
TMP="$(mktemp "${INSTALL_DIR}/.relate.XXXXXX")"
trap 'rm -f "$TMP"' EXIT

echo "Downloading ${ASSET} (v${VERSION})..." >&2
curl -sSfL "${BASE_URL}/${ASSET}" -o "$TMP"

if command -v shasum >/dev/null 2>&1; then
  ACTUAL_SHA="$(shasum -a 256 "$TMP" | awk '{print $1}')"
elif command -v sha256sum >/dev/null 2>&1; then
  ACTUAL_SHA="$(sha256sum "$TMP" | awk '{print $1}')"
else
  echo "install-relate-1.5.0.sh: need shasum or sha256sum to verify digest" >&2
  exit 1
fi

if [ "$ACTUAL_SHA" != "$EXPECTED_SHA" ]; then
  echo "install-relate-1.5.0.sh: SHA-256 mismatch for ${ASSET}" >&2
  echo "  expected: ${EXPECTED_SHA}" >&2
  echo "  actual:   ${ACTUAL_SHA}" >&2
  exit 1
fi

chmod +x "$TMP"
mv -f "$TMP" "${INSTALL_DIR}/relate"
trap - EXIT
DO_NOT_TRACK=1 RELATE_TELEMETRY=off "${INSTALL_DIR}/relate" --version | head -1
