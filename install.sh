#!/bin/sh
# Install the latest deye-cli into ~/.local/share/deye-cli and link it from
# ~/.local/bin (override the link location with DEYE_BIN_DIR).
set -eu

repo=MIt9/deye-cli
asset="deye-cli-$(uname -s)-$(uname -m).tar.gz"
bin="${DEYE_BIN_DIR:-$HOME/.local/bin}"
lib="$HOME/.local/share/deye-cli"

tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
echo "Downloading $asset..."
if ! curl -fL --progress-bar -o "$tmp/$asset" "https://github.com/$repo/releases/latest/download/$asset"; then
  echo "Could not download $asset. See https://github.com/$repo/releases" >&2
  exit 1
fi
echo "Unpacking..."
tar -xzf "$tmp/$asset" -C "$tmp"

mkdir -p "$bin" "$(dirname "$lib")"
rm -rf "$lib"
mv "$tmp/deye-cli" "$lib"
ln -sf "$lib/deye-cli" "$bin/deye-cli"
echo "First start, macOS checks the new files, this can take a while..."
version=$("$bin/deye-cli" version)
echo "Installed $version at $bin/deye-cli"

case ":$PATH:" in
  *":$bin:"*) ;;
  *) echo "Add $bin to your PATH." ;;
esac
