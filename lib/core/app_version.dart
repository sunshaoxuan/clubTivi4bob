/// Native build identity retained for compatibility with installed updaters.
const bobTvVersion = '1.4.14+18';

/// Public version shown throughout BobTV.
const bobTvDisplayVersion = '1.4.14';

String displayBobTvVersion(String value) =>
    value.replaceAll(RegExp(r'(?<=\d)\+\d+'), '');
