#!/bin/zsh
# Build MixLens Bouncer, test it on a pretend Mixer, and put it in ~/Applications.
# Signed with your own certificate when there is one, so macOS keeps the Accessibility permission across rebuilds.
set -e
cd "${0:h}"
out=$(mktemp -d); app="$out/MixLens Bouncer.app"
mkdir -p "$app/Contents/MacOS"
swiftc -O -parse-as-library -module-name MixLensBouncer -target arm64-apple-macos14 -o "$app/Contents/MacOS/MixLensBouncer" *.swift
cat > "$app/Contents/Info.plist" <<'PLIST'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
<key>CFBundleIdentifier</key><string>local.mixlens.bouncer</string>
<key>CFBundleName</key><string>MixLens Bouncer</string>
<key>CFBundleExecutable</key><string>MixLensBouncer</string>
<key>CFBundlePackageType</key><string>APPL</string>
<key>CFBundleShortVersionString</key><string>1.0</string>
<key>LSMinimumSystemVersion</key><string>14.0</string>
<key>NSHighResolutionCapable</key><true/>
</dict></plist>
PLIST
id=$(security find-identity -v -p codesigning | awk '/Apple Development/ {print $2; exit}')
codesign --force --sign "${id:--}" "$app"
"$app/Contents/MacOS/MixLensBouncer" --self-test
mkdir -p ~/Applications
rm -rf ~/Applications/"MixLens Bouncer.app"
mv "$app" ~/Applications/
echo "Installed in ~/Applications."
