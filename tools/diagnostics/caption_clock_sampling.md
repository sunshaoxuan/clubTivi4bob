# Local caption clock sampler

Run from the BobTV checkout on macOS. This entry runs Flutter offscreen tests.
It never starts a native BobTV app or an audio output device. Inputs are local
decoded files. Network lookup, ASR recalibration, video decoding performance and
live advert detection are outside this measurement.

For the existing synthetic wiring fixture, run

```sh
python3 tools/diagnostics/sample_caption_clock.py \
  --fixture-root /tmp/bobtv-caption-clock.4NwdDy \
  --output /tmp/bobtv-caption-sampler-run
```

The fixture directory must contain its existing `clock-fixture.json` and
`fixture-clock.wav`. The sampler reuses the recorded three-cue calibration.
It adds a synthetic image, samples PCM from the WAV, passes aligned captions
through `LiveSubtitleTimeline` and `VideoSubtitleViewport`, and checks that
the caption changes actual raster pixels. The held-out cues never enter fitting.

For an acquired local capture, run

```sh
python3 tools/diagnostics/sample_caption_clock.py \
  --capture /absolute/capture/capture.json \
  --output /tmp/bobtv-caption-capture-run
```

Use the following input shape. All file paths are relative to the capture folder.
Video frame PTS, PCM origin, advert boundaries, caption intervals and observed
speech onsets must already share a documented media clock. Do not independently
zero audio and video. Retain original frame PTS and the media timebase evidence
when preparing decoded input. The sampler displays the latest decoded frame at
each sampling point. The real source frame rate limits picture precision.

```json
{
  "pcmFile": "decoded.wav",
  "pcmOrigin": 0,
  "frames": [
    {"pts": 0, "path": "frames/000000.png"},
    {"pts": 0.0333667, "path": "frames/000001.png"}
  ],
  "duration": 120,
  "stepHz": 60,
  "adStart": 20,
  "movieReturn": 50,
  "availableAt": 65,
  "fitCueIds": [1, 2, 3],
  "heldOutCueIds": [4],
  "pcmOnsetMethod": "document the independent onset measurement",
  "pcmOnsetResolutionSeconds": 0.01,
  "cues": [
    {"id": 4, "start": 70, "end": 72, "text": "已有简体字幕", "pcmOnset": 69.9}
  ]
}
```

The example omits the remaining frame and cue records. Supply the entire
continuous interval. WAV must be mono signed 16-bit PCM. `availableAt` is the
recorded time the verified subtitle timeline became available. Supply actual
captured timings for real replay, including disjoint calibration and held-out
cue IDs. The sampler does not infer availability or independent speech onsets.

Outputs include input hashes in `capture.json`, per-step frame PTS and PCM sample
ranges in `samples.jsonl`, raster PNGs at first caption appearances, `result.json`
and `exit-status.json`. Positive signed delta means the caption paints after the
measured speech onset. Report frame-step quantization, source frame intervals and
speech-onset resolution separately. Stepped offscreen time measures replay
wiring and raster output. Native window presentation latency and actual live
recovery require a further instrumented QA playback.

As of the 2026-11-28 local check, the inspected MyTime QA folders contain runtime
logs without a continuous corresponding decoded video/PCM capture. The required
real interval starts before an advert and extends beyond the first recovered
caption and one independent later utterance. Real recovery and signed error
remain unaccepted until that material is available. EPG full inventory rotation
also remains unmeasured.

## Recorded wiring run

The final 2026-11-28 command used output folder
`/tmp/bobtv-caption-sampler-20261128-final` and exited 0. The existing fixture
produced 2,040 sample records. The first simplified caption painted at 23.550 s,
13.550 s after its synthetic advert. Independent cue 5 painted at 28.250 s
against PCM onset 28.100 s, giving +0.150 s. The sample grid was 1/60 s, PCM
samples were 1/16000 s, and onset judgement used 0.010 s bins. The synthetic
picture is static, so this run establishes no source video frame precision.
Its 600 advert samples contained zero captions. Raster differences at cue 4 and
cue 5 were 8,736 and 8,112 pixels against the identical predecoded base frame.
These values verify the reusable wiring, with the existing synthetic calibration
and preset timeline availability. They do not establish real MyTime timings.
