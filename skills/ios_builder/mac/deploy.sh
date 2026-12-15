#!/bin/bash
# Push the Mac-side iOS pipeline files to the Mac mini's ~/atlas-ios.
set -euo pipefail
cd "$(dirname "$0")"
set -a; . ../../../.env; set +a
DEST="${MAC_MINI_USER}@${MAC_MINI_HOST}"
ssh -o BatchMode=yes "$DEST" 'mkdir -p ~/atlas-ios/bin ~/atlas-ios/fastlane ~/atlas-ios/apps ~/atlas-ios/jobs'
scp -q atlas-job atlas-ctl atlas-preview "$DEST:atlas-ios/bin/"
scp -q Fastfile "$DEST:atlas-ios/fastlane/Fastfile"
scp -q apps-CLAUDE.md "$DEST:atlas-ios/apps/CLAUDE.md"
ssh -o BatchMode=yes "$DEST" 'rm -rf ~/atlas-ios/template && mkdir -p ~/atlas-ios/template'
scp -q -r template/. "$DEST:atlas-ios/template/"
ssh -o BatchMode=yes "$DEST" 'chmod +x ~/atlas-ios/bin/atlas-job ~/atlas-ios/bin/atlas-ctl ~/atlas-ios/bin/atlas-preview && echo deployed'
