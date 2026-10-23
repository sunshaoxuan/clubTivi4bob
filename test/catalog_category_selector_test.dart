import 'package:clubtivi/features/channels/catalog_category_selector.dart';
import 'package:clubtivi/features/channels/channel_category_picker.dart';
import 'package:clubtivi/data/services/manual_channel_category.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

void main() {
  testWidgets('full paths distinguish identical leaves and long menu items', (tester) async {
    tester.view.physicalSize = const Size(390, 844);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.resetPhysicalSize);
    addTearDown(tester.view.resetDevicePixelRatio);
    final longPath = '网络直播 / ${'最长分类文字' * 10}甲乙丙丁';
    final groups = ['轮播 / 电影', '点播 / 电影', longPath];
    var selection = groups.first;
    await tester.pumpWidget(MaterialApp(home: Scaffold(body: StatefulBuilder(
      builder: (context, setState) => Padding(
        padding: const EdgeInsets.all(24),
        child: CatalogCategorySelector(groups: groups, selected: selection,
          onChanged: (value) => setState(() => selection = value)),
      ),
    ))));
    await tester.tap(find.byType(DropdownButton<String>));
    await tester.pumpAndSettle();
    await tester.tap(find.text('点播 / 电影').last);
    await tester.pumpAndSettle();
    expect(selection, '点播 / 电影');
    await tester.tap(find.byType(DropdownButton<String>));
    await tester.pumpAndSettle();
    await tester.tap(find.text(longPath).last);
    await tester.pumpAndSettle();
    expect(selection, longPath);
    expect(tester.takeException(), isNull);
  });

  testWidgets('dynamic picker preserves long paths at narrow width', (tester) async {
    tester.view.physicalSize = const Size(390, 844);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.resetPhysicalSize);
    addTearDown(tester.view.resetDevicePixelRatio);
    final leaf = '${'最长分类文字' * 10}甲乙丙丁';
    ChannelCategoryDestination? result;
    await tester.pumpWidget(MaterialApp(home: Scaffold(body: Builder(
      builder: (context) => TextButton(onPressed: () async {
        result = await showDialog<ChannelCategoryDestination>(context: context,
          builder: (_) => ChannelCategoryPicker(channelName: ('最长频道名称' * 24).substring(0, 128),
            groups: ['网络直播 / $leaf', '国际 / Romania / 电影']));
      }, child: const Text('打开')),
    ))));
    await tester.tap(find.text('打开'));
    await tester.pumpAndSettle();
    await tester.enterText(find.byType(TextField), '不存在的分类');
    await tester.pumpAndSettle();
    expect(find.text('没有匹配的分类'), findsOneWidget);
    await tester.enterText(find.byType(TextField), '网络直播');
    await tester.pumpAndSettle();
    await tester.tap(find.widgetWithText(OutlinedButton, '网络直播'));
    await tester.pumpAndSettle();
    await tester.ensureVisible(find.text(leaf));
    await tester.pumpAndSettle();
    await tester.tap(find.text(leaf));
    await tester.pumpAndSettle();
    expect(tester.takeException(), isNull);
    await tester.tap(find.text('应用分类'));
    await tester.pumpAndSettle();
    expect(result?.group, '网络直播 / $leaf');
    expect(tester.takeException(), isNull);
  });
}
