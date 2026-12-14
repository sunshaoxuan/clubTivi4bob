# Route backend live compatibility

This server-only change preserves installed market review guards when updating the four route modules. It does not install or alter the guard module, source policies, timers, access rules or client packages.

The inventory transaction refreshes installed holds before allowing caller writes. Setup commits before callers acquire their explicit immediate transaction. A valid manual classify invokes the installed override and writes its audit in the same transaction as the category update. Duplicate receipts do not repeat overrides. A missing optional module is allowed only in a standalone database without persisted holds. Missing internal dependencies, missing hooks and hook failures abort the write. ValueError and TypeError from guards are not mistaken for rejected client input.

The live hashes below were supplied by the project's existing read-only production inspection on 2026-12-14. Re-read all four immediately before activation. They are not inferred from Git.

| Runtime module | Inspected live SHA256 |
| --- | --- |
| catalog_inventory.py | a715504f6cb7b03a7c8f8807197e25ca84b9fd4a029952ae27e0bfba8fd18a52 |
| network_routes.py | a059d179a4dd139a7978408038005ad842731129e2c778e3ce768de75eacba14 |
| channel_route_recovery.py | 12c0d66a718ef809ae7f0ebd59043283519d5c82d074f3b14e9d1f2f270f0a23 |
| route_recovery_search.py | c67b5da1a01590c130f05ee91edb24b73ce945fa01d0ab4a5b697ce4a5ac81ac |

The production/catalog implementation supplies the refresh and manual override contracts. The historical live search divergence is not imported. Main's credential-bearing URL rejection remains intact.

Validation uses synthetic SQLite and the real checked-in market review module, plus controlled failure hooks. Run `python -m pytest -q website/tests/test_inventory_market_hold_compat.py website/tests/test_channel_inventory.py website/tests/test_channel_route_recovery.py website/tests/test_network_routes.py`. Authoritative complete CI runs with Python 3.12.

Production acceptance must bind the final main SHA to the exact four-file archive, validate live before and candidate after hashes, quiesce existing consumers and recovery worker through the approved release mechanism, and restore prior service/timer states. Read back all runtime hashes, check existing service health and naturally occurring worker records. Do not generate fake failures, start a full scan or admit unlicensed channels. Until those observations exist this document records compatibility validation, not production activation or actual route replacement.
