# Guarded Intel Mac speech acceleration

The existing Intel worker uses the portable CPU implementation. The pinned GGML build treats the explicit Darwin target as cross-compilation, leaving vector extensions disabled. The stored public 1.4.17 worker also reports no compiled AVX2 support in its CPU feature function.

Build an optional AVX2 worker alongside the unchanged portable worker. Probe hardware and OS vector-state support through the portable executable before selecting it. Unsupported CPUs, missing files, malformed probes and probe failures retain portable recognition. ARM never selects the Intel optimization. Universal optimized helpers carry the portable ARM slice so existing release thinning remains valid. Both workers retain the same model, full audio context, decoding and timestamp rules; no Metal, model, permission or signing-policy change is introduced.

Controlled same-input Intel measurements: 16-second line audio took 12.7126 seconds automatically on the portable worker and 3.8076 seconds on the optimized worker. With an English hint it took 7.8520 and 2.2433 seconds. Words and timestamps were identical. The synthetic fixture retained all 16 words; silence stayed empty. An effects fixture retained the same words with at most 0.06 seconds of timestamp change. These measurements are not live acceptance or native ARM validation.

Validation includes real pinned-library compilation and capability execution, model hash equality, four offline packaging contracts, and runtime selection/fallback tests. Full live muted QA, universal package compilation, signatures and previous-release upgrades remain release gates.
