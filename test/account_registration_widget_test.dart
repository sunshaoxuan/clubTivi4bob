import 'dart:convert';

import 'package:clubtivi/features/account/account_button.dart';
import 'package:clubtivi/features/account/account_service.dart';
import 'package:flutter/material.dart';
import 'package:flutter_secure_storage/flutter_secure_storage.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';

void main() {
  testWidgets('verified registration displays only the package sync status', (
    tester,
  ) async {
    FlutterSecureStorage.setMockInitialValues({});
    var approvalCompleted = false;
    var verifyCalls = 0;
    const email = 'viewer@example.com';
    Map<String, dynamic> user() => {
      'id': 'viewer',
      'email': email,
      'verified': true,
      'packageSync': approvalCompleted ? 'no_packages' : 'waiting',
    };
    final account = AccountService(
      client: MockClient((request) async {
        Map<String, dynamic> result;
        switch (request.url.path) {
          case '/api/v1/account/config':
            result = {'email': true};
          case '/api/v1/account/email/verify':
            expect(jsonDecode(request.body), {
              'email': email,
              'code': '123456',
            });
            verifyCalls++;
            result = {'token': 'local-fixture-token', 'user': user()};
          case '/api/v1/account/me':
            result = user();
          default:
            throw StateError('Unexpected account route');
        }
        return http.Response(jsonEncode(result), 200);
      }),
    );
    addTearDown(account.dispose);
    await tester.pumpWidget(
      MaterialApp(
        home: Scaffold(body: AccountButton(account: account)),
      ),
    );
    await tester.tap(find.byKey(const ValueKey('account-entry')));
    await tester.pumpAndSettle();
    await tester.enterText(find.byType(TextField).at(0), email);
    await tester.enterText(find.byType(TextField).at(1), '123456');
    final submit = find.text('验证并登录 / 注册');
    await tester.ensureVisible(submit);
    await tester.tap(submit);
    await tester.pumpAndSettle();
    expect(verifyCalls, 1);
    expect(find.text('已注册成功，等待数据包同步'), findsOneWidget);
    expect(find.textContaining('审批'), findsNothing);
    expect(find.byKey(const ValueKey('regional-catalog-entry')), findsNothing);

    approvalCompleted = true;
    await account.refresh();
    await tester.pumpAndSettle();
    expect(find.text('暂无可同步的数据包'), findsOneWidget);
    expect(find.textContaining('批准'), findsNothing);
  });
}
