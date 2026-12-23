/// A short-lived performance hint, never a subtitle or identity proof.
/// Only two distinct, clear automatic English results permit two hinted calls.
class EnglishAudioEvidence {
  Object? _owner;
  double? _automaticStart, _automaticEnd;
  int _confirmations = 0, _uses = 0;

  static bool metadataUnspecified(String? value) {
    final tag = value?.trim().toLowerCase();
    return tag == null ||
        tag.isEmpty ||
        const {'und', 'unknown', 'auto'}.contains(tag);
  }

  void reset() {
    _owner = null;
    _automaticStart = _automaticEnd = null;
    _confirmations = _uses = 0;
  }

  void _bind(Object owner) {
    if (_owner == owner) return;
    reset();
    _owner = owner;
  }

  String? takeHint(
    Object owner,
    double start,
    double end, {
    String? streamLanguage,
  }) {
    if (!metadataUnspecified(streamLanguage)) {
      reset();
      return null;
    }
    _bind(owner);
    if (!start.isFinite || !end.isFinite || start < 0 || end <= start) {
      reset();
      return null;
    }
    final previous = _automaticEnd;
    if (previous == null) return null;
    if (start - previous > 32 || end - previous > 48) {
      reset();
      _owner = owner;
      return null;
    }
    if (_confirmations < 2 ||
        _uses >= 2 ||
        end <= previous ||
        start < _automaticStart!) {
      return null;
    }
    _uses++;
    return 'en';
  }

  void record(
    Object owner, {
    required bool automatic,
    required String? detectedLanguage,
    required int reliableWords,
    required double reliableSpan,
    required double start,
    required double end,
  }) {
    if (_owner != owner) return;
    if (!start.isFinite || !end.isFinite || start < 0 || end <= start) {
      reset();
      return;
    }
    // Late or replayed automatic results cannot renew or confirm a hint.
    if (automatic &&
        _automaticEnd != null &&
        (end <= _automaticEnd! || start < _automaticStart!)) {
      return;
    }
    final clearEnglish =
        detectedLanguage == 'en' &&
        reliableWords >= 8 &&
        reliableSpan.isFinite &&
        reliableSpan >= 3 &&
        reliableSpan <= end - start + 1e-6;
    if (!clearEnglish) {
      reset();
      return;
    }
    // Hinted recognition cannot corroborate its own forced language.
    if (!automatic) return;
    if (_automaticEnd != null && end - _automaticEnd! < 4) return;
    _confirmations = _confirmations < 2 ? _confirmations + 1 : 2;
    _automaticStart = start;
    _automaticEnd = end;
    _uses = 0;
  }
}
