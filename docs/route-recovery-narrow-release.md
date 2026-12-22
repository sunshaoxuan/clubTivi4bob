# Single-module route recovery release

The runtime archive contains exactly website/channel_route_recovery.py from a frozen main SHA. The opt-in route_recovery scope requires the exact reviewed baseline file. Default all and existing release groups stay unchanged. Source commit, envelope checksums, per-file before/after approval and the bobtv-production environment remain mandatory.

The existing native CLI now accepts the route group only when its exact commit also has a protected route_recovery policy. That policy pins service and timer hashes and the existing worker lock's owner, group, mode, device and inode. It does not grant another account access or change unit files, timer rules or credentials. The existing global activation lock serializes formal releases.

NativeRouteMaintenance persists the actual original timer active and enabled state in the existing root-only backend state directory before pausing the one timer. It waits up to 185 seconds for the current oneshot to finish, without stopping the service. It then locks and checks the existing worker lock and rechecks the pinned unit binding, loaded state and absence of drop-ins. Replacement and verification run under exclusion. The timer returns only to its recorded original active state, and its enabled state must stay identical. Website, subtitle and video processes are outside this control set.

This maintenance interval briefly pauses route rescue work, then restores the original runtime state. It does not change intervals or schedules in any unit file. Restarting an active timer can shift its next relative trigger. This operational effect must be recorded in the deployment receipt.

The protected native prestate survives process exit. The route byte journal separately preserves old/new source, hashes, metadata and progress. Fresh-process recovery verifies an external approved before/after direction, validates bounded private records and derives its one live target from fixed roots. It reacquires native exclusion before restoring old bytes and fsyncs the live parent. Unknown units, lock replacement, unknown state, denied exclusion, or different live bytes cause refusal. Unreconciled byte journals prevent a new activation. Completed recovery can repeat as a no-op.

This is a code-only compatible single-module change with no schema migration. A reboot may restart an enabled timer before an operator runs recovery. The journal therefore does not promise to undo any application database work performed by either approved module version. It restores code and recorded maintenance prestate, not business data.

Local tests include the existing archive/hash/approval guards, native timer active/inactive cases, in-flight drain and timeout, lock and unit drift, independent new-interpreter recovery, and the earlier process-exit cut points. These are controlled systemctl simulations plus actual temporary file locks and processes. They do not establish physical power-loss behavior. Production deployment must additionally match the approved production metadata and retain an independently verifiable source rollback artifact.

No installed validator, permission, unit, account or production file is changed by tests.

Transaction initialization uses a separate private .initializing namespace. Both byte images and the initial record are synced before an atomic rename publishes a transaction directory. Strictly bounded, owner-checked abandoned initialization directories are retained without being promoted or used as recovery authority. Native maintenance can still be reconciled when no published byte transaction exists.
