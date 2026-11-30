import 'dart:async';

import 'package:flutter/foundation.dart';
import 'package:flutter/services.dart';
import 'package:flutter/widgets.dart';

import '../features/providers/add_provider_dialog.dart';

/// An app-local keyboard entry with no visible button, menu, or account gate.
class ResourcePackageImportShortcut extends StatefulWidget {
  const ResourcePackageImportShortcut({
    super.key,
    required this.navigatorKey,
    required this.child,
  });

  final GlobalKey<NavigatorState> navigatorKey;
  final Widget child;

  @override
  State<ResourcePackageImportShortcut> createState() =>
      _ResourcePackageImportShortcutState();
}

class _ResourcePackageImportShortcutState
    extends State<ResourcePackageImportShortcut> {
  bool _opening = false;

  @override
  void initState() {
    super.initState();
    FocusManager.instance.addEarlyKeyEventHandler(_handleKey);
  }

  @override
  void dispose() {
    FocusManager.instance.removeEarlyKeyEventHandler(_handleKey);
    super.dispose();
  }

  bool get _enabled =>
      !kIsWeb &&
      !const bool.fromEnvironment('BOBTV_APP_STORE') &&
      const {
        TargetPlatform.windows,
        TargetPlatform.macOS,
        TargetPlatform.android,
      }.contains(defaultTargetPlatform);

  KeyEventResult _handleKey(KeyEvent event) {
    if (!_enabled) return KeyEventResult.ignored;
    final mac = defaultTargetPlatform == TargetPlatform.macOS;
    final shortcut = SingleActivator(
      LogicalKeyboardKey.keyI,
      control: !mac,
      meta: mac,
      shift: true,
    );
    if (!shortcut.accepts(event, HardwareKeyboard.instance)) {
      return KeyEventResult.ignored;
    }
    // Handle this before player and text-field bindings can consume the chord.
    if (event is KeyDownEvent && !_opening) {
      final navigator = widget.navigatorKey.currentState;
      if (navigator != null) unawaited(_open(navigator));
    }
    return KeyEventResult.handled;
  }

  Future<void> _open(NavigatorState navigator) async {
    _opening = true;
    try {
      await showResourcePackageImport(navigator);
    } finally {
      _opening = false;
    }
  }

  @override
  Widget build(BuildContext context) => widget.child;
}
