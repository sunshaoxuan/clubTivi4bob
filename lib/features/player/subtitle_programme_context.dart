import 'package:flutter/foundation.dart';

/// Programme facts are discovery hints. They never establish a subtitle offset.
typedef SubtitleProgrammeLookup =
    Future<Map<String, Object?>?> Function(String source);

class SubtitleProgrammeContext {
  // A notification only. Each waiting session must recheck its own route.
  static final revision = ValueNotifier<int>(0);
  static SubtitleProgrammeLookup? lookup;
}
