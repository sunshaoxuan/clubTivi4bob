import 'package:clubtivi/data/datasources/remote/xtream_client.dart';
import 'package:dio/dio.dart';
import 'package:flutter_test/flutter_test.dart';

void main() {
  test('Xtream short guide drops only matching rows', () async {
    final dio = Dio()
      ..interceptors.add(
        InterceptorsWrapper(
          onRequest: (options, handler) => handler.resolve(
            Response(
              requestOptions: options,
              data: <String, dynamic>{
                'epg_listings': [
                  for (final title in [
                    'Movies - TBA',
                    'Movies - Late Night',
                    'Movies - Early Morning',
                    'Movies -  Overnight Re-run',
                    'Late Night',
                    'Movies - A Film',
                  ])
                    <String, dynamic>{'title': title},
                ],
              },
            ),
          ),
        ),
      );
    final client = XtreamClient(
      baseUrl: 'https://example.test',
      username: 'test',
      password: 'test',
      dio: dio,
    );
    final rows = await client.getShortEpg('1');
    expect(rows.map((row) => row.title), ['Late Night', 'Movies - A Film']);
  });
}
