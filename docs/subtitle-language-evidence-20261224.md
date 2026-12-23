# Bounded reuse of automatically recognized English

For a controlled 16-second sample from the isolated movie QA player's own line audio, the unchanged native worker took 10.2925 seconds with automatic language detection and 7.0303 seconds with an English hint. Words and word timestamps were identical. This is a single-input comparison, not a live acceptance result or a general device performance claim.

Reuse is limited to the multilingual Whisper fallback when stream metadata provides no language. Two distinct automatic English results, each containing at least eight reliable words spanning three seconds inside the captured window, permit at most two hinted calls. Hinted results never confirm their own language or renew the time limit. Automatic detection resumes after that budget; stale source times, weak results, errors, disposal or an epoch, track, raw metadata or model change invalidate the hint. A cached hint can extend at most 48 seconds beyond the last automatic window. Explicit stream metadata, system recognition, legacy English-only workers and the CJK QA model retain their existing behavior. Subtitle UI language is never an input to the policy.

The policy retains counts and timing only. It adds no network request, persisted preference, audio capture source or model. Existing timestamped observations, subtitle matching and transport proof gates are unchanged. Diagnostics add only a fixed language-mode enum, not track IDs, words, addresses or model paths.

The shorter-encoder-context experiments were rejected because they changed recognized words. The existing full context, weights and native worker remain unchanged by this patch.

Local validation covers bounded reuse, periodic automatic detection, weak/effects-only speech, non-English detection, replay and late results, source gaps, invalid timing, epoch/track/model changes, reset and quality spans outside a captured window. The current targeted suites pass 40 cases; the existing player/session suites pass eight. Real muted movie QA is still required before release acceptance.
