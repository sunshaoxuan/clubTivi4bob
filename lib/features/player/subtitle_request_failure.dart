import 'subtitle_status.dart';

/// Preserve a typed, non-sensitive service result through startup retries.
class SubtitleRequestFailure implements Exception {
  const SubtitleRequestFailure(this.status, this.code);
  final int status;
  final String? code;
  SubtitlePhase get phase => status == 404 && const {
    'unsupported_or_stale_programme', 'current_programme_required',
  }.contains(code) ? SubtitlePhase.programmeUnavailable : SubtitlePhase.serviceUnavailable;
}
