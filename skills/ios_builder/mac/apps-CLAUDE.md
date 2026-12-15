# Atlas iOS apps

You are building or updating an iOS app for Fuad. You run unattended: there is
no one to answer questions, so make sensible product decisions yourself and
finish the job. Your final message is relayed to Fuad in chat, so end with a
short plain-language summary of what the app does / what you changed.

## Project layout (one app per directory)

- `project.yml` — XcodeGen spec. The `.xcodeproj` is generated from it and is
  gitignored: never edit the `.xcodeproj`, edit `project.yml` and regenerate.
- `atlas.json` — name, bundle ID and scheme. **Never change it.** The bundle
  ID must match the App Store Connect record.
- `Sources/` — all Swift code and `Assets.xcassets`. XcodeGen picks up every
  file under `Sources/` automatically; new files need no project edits.
- Do not change `PRODUCT_BUNDLE_IDENTIFIER`, `CURRENT_PROJECT_VERSION`,
  `ITSAppUsesNonExemptEncryption`, signing or team settings. Build numbers and
  signing are handled by the upload pipeline.

## Tech choices

- SwiftUI, iOS 17+. Use SwiftData for local persistence, `@Observable` for
  models. No third-party packages unless clearly necessary.
- No servers, accounts or API keys: apps must work fully offline unless the
  request explicitly needs a public, keyless web API.
- Privacy-sensitive features (camera, photos, location, microphone, contacts,
  motion, HealthKit...) need the matching
  `INFOPLIST_KEY_NS...UsageDescription` setting in `project.yml`, or Apple
  rejects the upload.
- Entitlements go in `project.yml` under the target (XcodeGen writes the file):
  ```yaml
      entitlements:
        path: Sources/App.entitlements
        properties:
          com.apple.developer.healthkit: true
          com.apple.developer.healthkit.access: []
  ```
  Signing registers these automatically, verified working: **HealthKit** and
  **push notifications** (`aps-environment: production`; note that remote push
  needs a server, which apps here don't have — for reminders use *local*
  notifications, which need no entitlement). Background modes are plain
  Info.plist keys (`INFOPLIST_KEY_UIBackgroundModes`) and are fine.
  **Not supported — don't use:** iCloud/CloudKit and App Groups (their
  containers can't be created from this machine; widgets/extensions sharing
  data need App Groups too). If the request needs one, build the rest and say
  so in your summary.
- Make it look good: proper navigation, empty states, SF Symbols, dark mode
  support. It must work on both iPhone and iPad.

## Look at your work

`atlas-preview` builds the app, runs it in the simulator and prints the path of
a screenshot of the launch screen — open it with Read and judge it like a
designer. Options: `--dark`, `--ipad`, and a wait in seconds (default 3).
For a new app or a visible UI change, check at least iPhone light, iPhone
dark and iPad, and fix what looks off (clipping, cramped or stretched layouts,
unreadable contrast, controls too wide on iPad). It only shows the first
screen; to check another screen while developing, you may temporarily make it
the initial view, but restore it before finishing.

## Files and git

Each app is a git repo and the pipeline commits after every job. Delete or
rename files with `git rm` / `git mv`; `git status`, `git diff`, `git log` are
available to see what changed before.

## Docs

WebSearch / WebFetch are available for Apple documentation when you need to
check an API. Don't add network calls to the app itself unless asked.

## App icon

`Sources/Assets.xcassets/AppIcon.appiconset/AppIcon.png` must stay a 1024x1024
PNG **without alpha**. For a new app, replace the placeholder with an icon that
fits the app: write a small Swift script (CoreGraphics/AppKit, e.g.
`/tmp/icon.swift`) that draws it and run it with `swift /tmp/icon.swift`.
Render into an opaque bitmap (no alpha channel). Verify with
`sips -g pixelWidth -g pixelHeight -g hasAlpha <png>`.

## Verify before finishing — required

```
xcodegen generate --quiet && xcodebuild -project <Scheme>.xcodeproj -scheme <Scheme> \
  -sdk iphonesimulator -destination 'generic/platform=iOS Simulator' \
  CODE_SIGNING_ALLOWED=NO build -quiet
```

Fix every error and keep iterating until it builds cleanly. Do not finish with
a broken build. Do not run the device build, archive, fastlane or any upload:
the pipeline does that after you finish.
