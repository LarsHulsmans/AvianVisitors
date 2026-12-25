#!/usr/bin/env bash
# Download the BirdNET+ V3.0 model, which is too large to ship in this repository.
# Selecting it afterwards: set MODEL=BirdNET_GLOBAL_12K_V3.0_Model_FP16 in
# /etc/birdnet/birdnet.conf and restart birdnet_analysis.
set -euo pipefail

model_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/../model" && pwd)"
target="$model_dir/BirdNET_GLOBAL_12K_V3.0_Model_FP16.tflite"
url='https://zenodo.org/api/records/24362980/files/BirdNET+_V3.0_Global_12K_FP16.tflite/content'
md5='f6e0ac4777fe9cb9f3fc20bb325e89fe'

checksum() {
  if command -v md5sum >/dev/null; then md5sum "$1" | cut -d' ' -f1; else md5 -q "$1"; fi
}

if [ -f "$target" ] && [ "$(checksum "$target")" = "$md5" ]; then
  echo "BirdNET+ V3.0 is already installed."
  exit 0
fi

echo "Downloading BirdNET+ V3.0 (172 MB)..."
curl -fL --retry 3 -o "$target.part" "$url"
if [ "$(checksum "$target.part")" != "$md5" ]; then
  rm -f "$target.part"
  echo "The download does not have the expected checksum." >&2
  exit 1
fi
mv "$target.part" "$target"
echo "Installed $target"
