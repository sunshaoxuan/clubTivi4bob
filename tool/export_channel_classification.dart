import 'dart:convert';
import 'dart:io';
import 'package:clubtivi/data/services/channel_category_classifier.dart';

void main() {
  stdout.writeln(
    jsonEncode({
      'schemaVersion': 1,
      'countries': ChannelCategoryClassifier.internationalCountryNames,
      'provinces': {
        for (final province in ChannelCategoryClassifier.provinceCategories)
          province: ChannelCategoryClassifier.candidateTermsForCategory(
            province,
          ),
      },
      'digital': ChannelCategoryClassifier.candidateTermsForCategory('数字'),
    }),
  );
}
