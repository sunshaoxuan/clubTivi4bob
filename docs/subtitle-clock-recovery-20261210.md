# Subtitle clock recovery candidate

Runtime candidate: `98ad43874b4db742bec3e5049162d1a2e5550804`, based on
`62a8b3d5520412297afc4995a8218c4c8be35b44`. PR: #27.

## Change and verification

`LiveSubtitleSession.mediaClockUnavailable` previously disabled local sampling
without scheduling recovery. On the active player it now starts the existing
progress-driven recovery. Recovery waits for decoded forward progress, permits
one warm candidate, and retains the current player until the candidate has
verified captions. A candidate without a recovery callback still fails closed.

The new `clock failure recovers after decoded playback advances` regression
failed against the original implementation (expected one recovery, actual zero)
and passed against this candidate. The discovery/recovery test files passed all
12 tests. PR checks on the runtime candidate passed, including 1,613 backend
tests. CI stage and activate were skipped; this is not a deployment receipt.

The backend changes preserve shared upstream backoff for HTTP 5xx failures while
classifying them separately from an unverified proxy protocol. Retry-After is
respected. Subtitle title normalization preserves Unicode letters and numbers;
year and title identity checks remain in place. No production coverage increase
has been measured from these changes.

## Mac build and acceptance boundary

`flutter build macos --release --no-pub` completed with exit 0 using Flutter
3.44.6, isolated CocoaPods 1.16.2 and CMake 3.31.6. Both Mac architectures and
their ASR/remux helpers were built. The resulting app was 195.2 MB.

A separately signed QA copy used bundle ID `com.briconbric.bobtv.clockqa` and a
separate application-support directory. The source catalogue database was
opened read-only and copied using SQLite backup. No preferences or update state
were copied. QA logs confirmed application startup, player readiness and the
channel-browser first frame at 2026-12-09 16:31:28 UTC (December 10 JST).

Native UI access timed out when reading this window, including after startup.
The QA application was stopped without selecting media. The installed player
was left running and its own volume control was verified at 0% before QA began.
No forced mute test flag or system-volume change was used.

The planned isolated remux-component failure/recovery test was **not executed**.
Continuous sampling, alignment, actual subtitle rendering and synchronization
after recovery remain unaccepted on the Mac candidate. No all-platform release
or production backend deployment has been performed for this candidate.

The installed 1.4.11 client's retained log separately contains a subtitle-session
HTTP 502 and observation TimeoutException events. These demonstrate client-side
failures; they do not identify the server-side cause or verify the candidate.

## Next acceptance

With the existing Mac UI access working, open the isolated QA copy, confirm its
own volume is zero before selecting Action Movies, and temporarily withhold only
the QA copy's remux helper. After the clock failure and continued decoded video
progress are logged, restore the helper. Require actual fresh sampling, alignment
and readable subtitles on the screen before the authorized all-platform release.
Record failure, retry, first successful alignment and first displayed caption
times. Do not replace these observations with the unit-test results.

## Mac acceptance on 2026-12-11

An independent Intel Mac QA window used an authored local HLS fixture, with the
first manifest request returning HTTP 503 so playback continued on the original
decoder while the subtitle clock started again. The fixture used the production
video widget, player recovery, on-device speech recognizer and TextHub alignment.
The QA entry point supplied only the local source, programme and cached captions.

The warm candidate needed a Flutter frame to finish initialization. Scheduling
that frame let it open in the background. Recognition also needed to catch up
when its most recent matched window was already behind playback.

After the failure, the first reliable recognition arrived in 23.992 s, the
first acoustic match in 31.135 s, player handoff in 32.098 s and the first
caption state in 33.310 s. The first caption was 0.468 s early against the
authored fixture, with 0.1 s playback position resolution. A later caption
was visible in the QA window after automatic realignment and its onset was
0.332 s late against the authored fixture. Player volume was zero throughout
the measured playback. The sample used local material and a startup clock fault.
