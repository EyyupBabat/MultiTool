#!/bin/bash
# MultiTool'u ~/Applications altına küçük bir uygulama olarak ekler (Launchpad ve Spotlight bulur).
# Yalnızca kullanıcı hesabına yazar; sudo gerekmez.
set -euo pipefail
PROJECT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
APP="${MULTITOOL_APP_DIR:-$HOME/Applications}/MultiTool.app"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"
cat >"$APP/Contents/Info.plist" <<'PLIST'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>CFBundleName</key><string>MultiTool</string>
  <key>CFBundleIdentifier</key><string>local.multitool.app</string>
  <key>CFBundleExecutable</key><string>MultiTool</string>
  <key>CFBundleIconFile</key><string>MultiTool</string>
  <key>CFBundlePackageType</key><string>APPL</string>
</dict></plist>
PLIST
{ printf '#!/bin/bash\nexec bash '; printf '%q' "$PROJECT_DIR/start.sh"; printf ' "$@"\n'; } >"$APP/Contents/MacOS/MultiTool"
chmod 755 "$APP/Contents/MacOS/MultiTool"
if command -v iconutil >/dev/null && command -v sips >/dev/null; then
  ICONS="$(mktemp -d)/MultiTool.iconset"
  mkdir -p "$ICONS"
  for size in 16 32 128 256; do
    sips -z "$size" "$size" "$PROJECT_DIR/assets/multitool-256.png" --out "$ICONS/icon_${size}x${size}.png" >/dev/null
  done
  iconutil -c icns "$ICONS" -o "$APP/Contents/Resources/MultiTool.icns" || true
fi
printf 'MultiTool uygulaması eklendi: %s\n' "$APP"
