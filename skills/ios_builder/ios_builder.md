# iOS App Builder

## Description
Build iPhone/iPad apps for the user and deliver them through TestFlight. Claude Code running on the user's Mac mini writes the SwiftUI code, then the app is compiled, signed and uploaded to TestFlight automatically. Can also change apps built earlier.

## Usage
Use when the user asks to make, build, create or change an iOS / iPhone / iPad app, or asks about an app build in progress.
- New app or change: `ios_build_app` with the app name and the user's full request. Jobs take ~5-20 minutes and run in the background; tell the user the job started, that Atlas will message them on Telegram when it's done, and that they can ask for status anytime.
- Supported: SwiftUI apps with local storage, HealthKit, local notifications, camera/photos/location. Not supported: iCloud/CloudKit sync and App Groups (so no widgets sharing data) - say so up front if asked.
- For a NEW app, the result includes App Store Connect record details (name, bundle ID, SKU). Relay them: the user must create that record by hand once (Apple's API can't), ideally while the code is being written.
- Progress: `ios_job_status`. Summarize state, current step and Claude Code's summary in plain words; don't dump raw activity.
- State `needs_app_record`: give the record details again; when the user says it's created, call `ios_ship_app`.
- State `failed`: explain the error briefly; offer to retry with `ios_build_app` (it continues from the existing code) or `ios_ship_app` if only the upload failed.
- One job runs at a time. `ios_list_apps` lists built apps; `ios_cancel_job` stops a job.

## Examples
- Make me an iPhone app that tracks my daily water intake
- Build a simple workout timer app and put it on TestFlight
- Add dark mode and a settings screen to Habit Tracker
- How's the app build going?
- I created the app record, ship it
