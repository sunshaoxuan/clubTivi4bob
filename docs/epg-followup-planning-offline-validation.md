# EPG partial-review search planning candidate

Baseline: `b08522b81102d66c7d6af49c766ff0d0972d87db`.

The authored same-name cross-country fixtures reproduced 2 passing and 4 failing
assertions before the patch. All original six pass after the patch. The full
related isolated suite passed 428 tests (exit 0, 2.72 seconds).

Only exact checked-page quotations for fullName and operator become provisional
search clues. They remain bound to the current target identity, evidence packet,
page digest and freshness, and are rechecked before use. They cannot approve an
identity or supply country/feed facts. Unchecked, stale or cross-identity clues
are excluded. No database schema migration is needed; old packets have no clues.

Missing-field constraints survive multi-route focus and independent-index query
planning. Existing publication/identity gates, request admission, deduplication,
retry/shared budgets and engine fallback decisions are unchanged.

Run from this checkout with existing dependencies, without installation:

```sh
/usr/bin/sandbox-exec -p '(version 1) (allow default) (deny network*)' /tmp/bobtv-epg-model-testenv/bin/python -m pytest -q website/tests/test_epg_followup_planning.py website/tests/test_epg_evidence_review.py website/tests/test_epg_auto_search.py website/tests/test_epg_channel_research.py website/tests/test_epg_channel_research_worker.py website/tests/test_epg_identity_search.py website/tests/test_epg_reviewed_identity_pages.py website/tests/test_epg_rotation_observation.py website/tests/test_epg_publisher_admit.py -o cache_dir=/tmp/bobtv-followup-final-cache --junitxml=/tmp/bobtv-followup-final.xml
```

Tests use only authored fixtures and temporary SQLite databases. The process
sandbox denies network access. No production access, model requests, real cache
reads, remote push, merge or deployment occurred. This result does not prove any
production programme search, fresh programme rows or additional public coverage.
