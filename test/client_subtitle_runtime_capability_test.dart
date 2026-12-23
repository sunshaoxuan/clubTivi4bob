import 'dart:async';
import 'dart:io';
import 'package:flutter_test/flutter_test.dart';
import 'package:clubtivi/features/player/client_subtitle_runtime.dart';

void main() {
  test('missing optimization keeps portable code without probing', () async {
    var probes = 0;
    final worker = await compatibleMacAsrWorker(
      'portable',
      'optimized',
      exists: (_) async => false,
      probe: (_, _) async {
        probes++;
        return ProcessResult(1, 0, '{"avx2":true}', '');
      },
    );
    expect(worker, 'portable');
    expect(probes, 0);
  });
  test(
    'only the portable executable is used to establish CPU support',
    () async {
      final calls = <String>[];
      final worker = await compatibleMacAsrWorker(
        'portable',
        'optimized',
        exists: (path) async {
          expect(path, 'optimized');
          return true;
        },
        probe: (path, args) async {
          calls.add(path);
          expect(args, ['--capabilities']);
          return ProcessResult(1, 0, '{"avx2":true}', '');
        },
      );
      expect(worker, 'optimized');
      expect(calls, ['portable']);
    },
  );
  test(
    'unsupported CPUs and malformed capability results keep portable code',
    () async {
      for (final value in [
        '{"avx2":false}',
        '{"avx2":"true"}',
        '[]',
        'not json',
        '{"other":true}',
        List.filled(4097, 'x').join(),
      ]) {
        expect(
          await compatibleMacAsrWorker(
            'portable',
            'optimized',
            exists: (_) async => true,
            probe: (_, _) async => ProcessResult(1, 0, value, ''),
          ),
          'portable',
        );
      }
    },
  );
  test('a failed probe cannot authorize optimized code', () async {
    expect(
      await compatibleMacAsrWorker(
        'portable',
        'optimized',
        exists: (_) async => true,
        probe: (_, _) async => ProcessResult(1, 1, '{"avx2":true}', ''),
      ),
      'portable',
    );
  });
  test(
    'probe timeout or launch failure preserves subtitle availability',
    () async {
      for (final error in [
        TimeoutException('fixture'),
        const FileSystemException('fixture'),
      ]) {
        expect(
          await compatibleMacAsrWorker(
            'portable',
            'optimized',
            exists: (_) async => true,
            probe: (_, _) async => throw error,
          ),
          'portable',
        );
      }
    },
  );
  test(
    'optional file-access failure also preserves the portable worker',
    () async {
      expect(
        await compatibleMacAsrWorker(
          'portable',
          'optimized',
          exists: (_) async => throw const FileSystemException('fixture'),
          probe: (_, _) async => throw StateError('must not run'),
        ),
        'portable',
      );
    },
  );
}
