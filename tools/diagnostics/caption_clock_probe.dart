// Offscreen decoded-media replay. No native windows, audio output or network.
import 'dart:convert';
import 'dart:io';
import 'dart:typed_data';
import 'dart:ui' as ui;
import 'package:clubtivi/features/player/live_subtitle_timeline.dart';
import 'package:flutter/material.dart';
import 'package:flutter/rendering.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:media_kit_video/media_kit_video.dart';

class CapturePlatform extends Fake implements PlatformVideoController {
  @override
  final rect = ValueNotifier<Rect?>(const Rect.fromLTWH(0, 0, 1280, 720));
}

class CaptureVideo extends Fake implements VideoController {
  CaptureVideo(PlatformVideoController platform)
    : notifier = ValueNotifier<PlatformVideoController?>(platform);
  @override
  final ValueNotifier<PlatformVideoController?> notifier;
}

void main() {
  testWidgets('sample decoded frame PCM and painted caption on media clock', (
    tester,
  ) async {
    final input = File(Platform.environment['BOBTV_CAPTION_CAPTURE']!);
    final root = input.parent;
    final data = jsonDecode(input.readAsStringSync()) as Map;
    final cues = (data['cues'] as List).cast<Map>();
    final frames = (data['frames'] as List).cast<Map>();
    final pcm = File(data['pcmRaw']).readAsBytesSync();
    final rate = data['sampleRate'] as int;
    final hz = data['stepHz'] as num;
    final duration = (data['duration'] as num).toDouble();
    final returned = (data['movieReturn'] as num).toDouble();
    final available = (data['availableAt'] as num).toDouble();
    final timeline = LiveSubtitleTimeline.decode(
      {
        'session': 'capture',
        'source': 'local-capture',
        'windows': [
          {
            'start': available,
            'end': duration,
            'state': 'LOCKED',
            'program': 'local-capture',
            'asset': 'decoded-capture',
            'tracks': [
              {'language': 'zh-CN', 'verified': true, 'cues': cues},
            ],
          },
        ],
      },
      session: 'capture',
      source: 'local-capture',
    );
    final font = FontLoader('CaptureHan')
      ..addFont(
        Future.value(
          ByteData.sublistView(
            File('/System/Library/Fonts/STHeiti Medium.ttc').readAsBytesSync(),
          ),
        ),
      );
    await tester.runAsync(font.load);
    final platform = CapturePlatform();
    final controller = CaptureVideo(platform);
    final boundary = GlobalKey();
    final caption = ValueNotifier('');
    final decodedFrames = <ui.Image>[];
    await tester.runAsync(() async {
      for (final frame in frames) {
        final codec = await ui.instantiateImageCodec(
          File(frame['path']).readAsBytesSync(),
        );
        decodedFrames.add((await codec.getNextFrame()).image);
        codec.dispose();
      }
    });
    final image = ValueNotifier<ui.Image>(decodedFrames.first);
    await tester.pumpWidget(
      MaterialApp(
        home: Center(
          child: RepaintBoundary(
            key: boundary,
            child: SizedBox(
              width: 640,
              height: 360,
              child: Stack(
                fit: StackFit.expand,
                children: [
                  ValueListenableBuilder<ui.Image>(
                    valueListenable: image,
                    builder: (_, bytes, _) =>
                        RawImage(image: bytes, fit: BoxFit.contain),
                  ),
                  VideoSubtitleViewport(
                    controller: controller,
                    child: ValueListenableBuilder<String>(
                      valueListenable: caption,
                      builder: (_, text, _) => Align(
                        alignment: Alignment.bottomCenter,
                        child: Padding(
                          padding: const EdgeInsets.only(bottom: 14),
                          child: Text(
                            text,
                            style: const TextStyle(
                              fontFamily: 'CaptureHan',
                              fontSize: 24,
                              color: Colors.white,
                              backgroundColor: Color(0xaa000000),
                            ),
                          ),
                        ),
                      ),
                    ),
                  ),
                ],
              ),
            ),
          ),
        ),
      ),
    );
    Future<Uint8List> raster(String? save) async {
      return (await tester.runAsync(() async {
        final render =
            boundary.currentContext!.findRenderObject()!
                as RenderRepaintBoundary;
        final frame = await render.toImage();
        final bytes = (await frame.toByteData(
          format: ui.ImageByteFormat.rawRgba,
        ))!.buffer.asUint8List();
        if (save != null) {
          final png = (await frame.toByteData(format: ui.ImageByteFormat.png))!;
          File('${root.path}/$save').writeAsBytesSync(png.buffer.asUint8List());
        }
        frame.dispose();
        return bytes;
      }))!;
    }

    final samples = StringBuffer();
    final first = <int, Map<String, Object?>>{};
    final pcmData = ByteData.sublistView(pcm);
    var frameIndex = 0;
    var adSamples = 0;
    var captionLeaks = 0;
    for (var tick = 0; tick < (duration * hz).ceil(); tick++) {
      final t = tick / hz;
      while (frameIndex + 1 < frames.length &&
          (frames[frameIndex + 1]['pts'] as num) <= t) {
        frameIndex++;
        image.value = decodedFrames[frameIndex];
      }
      final advert = t >= data['adStart'] && t < returned;
      final text = advert ? '' : timeline.textAt(t, 'zh-CN');
      caption.value = text;
      await tester.pump(Duration(microseconds: (1e6 / hz).round()));
      final sampleStart = ((t - data['pcmOrigin']) * rate).floor();
      final sampleEnd = (((t + 1 / hz - data['pcmOrigin']) * rate).floor())
          .clamp(sampleStart, pcm.length ~/ 2);
      var peak = 0;
      for (var i = sampleStart; i < sampleEnd; i++) {
        final value = pcmData.getInt16(i * 2, Endian.little).abs();
        if (value > peak) peak = value;
      }
      if (advert) {
        adSamples++;
        if (text.isNotEmpty) captionLeaks++;
      }
      final cue = cues.where((c) => c['text'] == text).firstOrNull;
      var painted = false;
      if (cue != null && !first.containsKey(cue['id'])) {
        final visible = await raster('cue-${cue['id']}.png');
        caption.value = '';
        await tester.pump();
        final bare = await raster(null);
        var changed = 0;
        for (var i = 0; i < visible.length; i += 4) {
          if (visible[i] != bare[i] ||
              visible[i + 1] != bare[i + 1] ||
              visible[i + 2] != bare[i + 2])
            changed++;
        }
        expect(
          changed,
          greaterThan(0),
          reason: 'Caption must paint actual pixels',
        );
        caption.value = text;
        await tester.pump();
        painted = true;
        first[cue['id'] as int] = {
          'cueId': cue['id'],
          'mediaTime': t,
          'framePts': frames[frameIndex]['pts'],
          'pcmStartSample': sampleStart,
          'paintedPixels': changed,
        };
      }
      samples.writeln(
        jsonEncode({
          'mediaTime': t,
          'framePts': frames[frameIndex]['pts'],
          'pcmStartSample': sampleStart,
          'pcmEndSample': sampleEnd,
          'pcmPeak': peak,
          'captionCueId': cue?['id'],
          'firstRasterVerified': painted,
          'advert': advert,
        }),
      );
    }
    File('${root.path}/samples.jsonl').writeAsStringSync(samples.toString());
    expect(captionLeaks, 0);
    final heldout = [
      for (final cue in cues)
        if ((data['heldOutCueIds'] as List).contains(cue['id']) &&
            first.containsKey(cue['id']))
          {
            ...first[cue['id']]!,
            'pcmOnset': cue['pcmOnset'],
            'signedDeltaSeconds':
                (first[cue['id']]!['mediaTime'] as num) - cue['pcmOnset'],
          },
    ];
    expect(heldout, isNotEmpty);
    final firstCaption = first.values.first;
    final result = {
      'scope': data['scope'],
      'liveAccepted': false,
      'firstSimplified': firstCaption,
      'fixtureOrReplayResumeSeconds':
          (firstCaption['mediaTime'] as num) - returned,
      'heldOut': heldout,
      'calibrationCueIds': data['fitCueIds'],
      'frameStepSeconds': 1 / hz,
      'pcmSampleSeconds': 1 / rate,
      'pcmOnsetResolutionSeconds': data['pcmOnsetResolutionSeconds'],
      'adSamples': adSamples,
      'captionLeaks': captionLeaks,
      'measurement':
          'stepped media clock, offscreen raster, decoded PCM samples',
    };
    File(
      '${root.path}/result.json',
    ).writeAsStringSync(const JsonEncoder.withIndent('  ').convert(result));
    print(jsonEncode(result));
    await tester.pumpWidget(const SizedBox());
    platform.rect.dispose();
    controller.notifier.dispose();
    caption.dispose();
    image.dispose();
    for (final frame in decodedFrames) {
      frame.dispose();
    }
  });
}
