enum SubtitlePhase {
  idle,
  searching,
  warming,
  synchronizing,
  unavailable,
  resourceUnavailable,
  channelUnsupported,
  clockUnavailable,
  serviceUnavailable,
  programmeUnavailable,
  suspended,
  connecting,
  ready,
  englishFallback,
}

extension SubtitlePhaseMessage on SubtitlePhase {
  String? get message => switch (this) {
    SubtitlePhase.idle || SubtitlePhase.ready => null,
    SubtitlePhase.searching => '正在查找字幕…',
    SubtitlePhase.warming => '字幕服务准备中…',
    SubtitlePhase.synchronizing => '正在同步字幕…',
    SubtitlePhase.resourceUnavailable => '已找到字幕候选，暂时无法下载',
    SubtitlePhase.unavailable => '暂未找到可用字幕',
    SubtitlePhase.channelUnsupported => '该频道尚未接入外部字幕',
    SubtitlePhase.clockUnavailable => '字幕时间基准暂未就绪',
    SubtitlePhase.serviceUnavailable => '字幕服务暂不可用',
    SubtitlePhase.programmeUnavailable => '暂未确认当前节目，稍后重试',
    SubtitlePhase.suspended => '插播期间暂停字幕',
    SubtitlePhase.connecting => '正在接入字幕…',
    SubtitlePhase.englishFallback => '正在使用英文字幕',
  };

  bool get busy => const {
    SubtitlePhase.searching,
    SubtitlePhase.warming,
    SubtitlePhase.synchronizing,
    SubtitlePhase.connecting,
    SubtitlePhase.clockUnavailable,
  }.contains(this);
}
