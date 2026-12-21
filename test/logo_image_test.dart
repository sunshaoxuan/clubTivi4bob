import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'package:clubtivi/core/logo_image.dart';
import 'package:flutter/painting.dart';
import 'package:flutter_test/flutter_test.dart';

final _png = base64Decode(
  'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==',
);

void main() {
  final binding = TestWidgetsFlutterBinding.ensureInitialized();
  late Directory folder;
  late HttpServer server;
  late String url;
  late DateTime clock;
  var requests = 0;
  var status = 200;
  var body = _png;

  setUp(() async {
    HttpOverrides.global = null;
    requests = 0;
    status = 200;
    body = _png;
    clock = DateTime.now();
    folder = await Directory.systemTemp.createTemp('bobtv-logo-test-');
    LogoStore.instance = LogoStore(
      Directory('${folder.path}/logos'),
      now: () => clock,
    );
    server = await HttpServer.bind(InternetAddress.loopbackIPv4, 0);
    server.listen((request) async {
      requests++;
      request.response.statusCode = status;
      request.response.add(body);
      await request.response.close();
    });
    url = 'http://127.0.0.1:${server.port}/logo';
  });
  tearDown(() async {
    LogoStore.instance = null;
    binding.imageCache.clear();
    await server.close(force: true);
    await folder.delete(recursive: true);
  });

  Future<bool> show() {
    // As after a restart: nothing is left in memory.
    binding.imageCache
      ..clear()
      ..clearLiveImages();
    final done = Completer<bool>();
    LogoImage(url)
        .resolve(ImageConfiguration.empty)
        .addListener(
          ImageStreamListener(
            (_, _) => done.isCompleted ? null : done.complete(true),
            onError: (_, _) => done.isCompleted ? null : done.complete(false),
          ),
        );
    return done.future;
  }

  Future<void> until(FutureOr<bool> Function() condition) async {
    for (var i = 0; i < 200 && !await condition(); i++) {
      await Future<void>.delayed(const Duration(milliseconds: 10));
    }
    expect(await condition(), isTrue);
  }

  Future<bool> stored() async =>
      await LogoStore.instance!.read(url) != null;

  test('a loaded logo is not requested again, even offline', () async {
    expect(await show(), isTrue);
    await until(stored);
    await server.close(force: true);
    expect(await show(), isTrue);
    expect(requests, 1);
  });

  test('an old logo is shown at once and renewed behind it', () async {
    expect(await show(), isTrue);
    await until(stored);
    clock = clock.add(const Duration(days: 31));
    expect(await show(), isTrue);
    await until(() => requests == 2);
    await until(
      () async => !(await LogoStore.instance!.read(url))!.expired,
    );
  });

  test('errors and pages in place of images are not kept', () async {
    status = 503;
    expect(await show(), isFalse);
    status = 200;
    body = utf8.encode('<html>');
    expect(await show(), isFalse);
    expect(await stored(), isFalse);
    body = _png;
    expect(await show(), isTrue);
    expect(requests, 3);
  });

  test('a damaged file is replaced', () async {
    await LogoStore.instance!.write(url, utf8.encode('broken'));
    expect(await show(), isTrue);
    expect(requests, 1);
    await until(
      () async => (await LogoStore.instance!.read(url))?.bytes.length == _png.length,
    );
  });

  test('the folder is held to its size, oldest first', () async {
    final store = LogoStore(
      Directory('${folder.path}/small'),
      now: () => clock,
      maxBytes: 1000,
    );
    for (var i = 0; i < 5; i++) {
      clock = clock.add(const Duration(minutes: 1));
      await store.write('$i', utf8.encode('x' * 300));
    }
    await File('${folder.path}/small/left.part').writeAsString('x');
    await store.prune();
    expect(await store.read('0'), isNull);
    expect(await store.read('4'), isNotNull);
    expect(await store.directory.list().length, 2);
  });
}
