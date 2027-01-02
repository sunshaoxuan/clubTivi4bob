# EPG title filters

Edit `RULES` in `website/epg_title_rules.py`. Every entry supplies a unique audit code, a pattern and a threshold. Patterns run against lowercased text with whitespace collapsed. Match only confirmed placeholders. Keep expressions compatible with Python and Dart and avoid unbounded nested repetition.

* Use threshold 1 for a complete title such as `tba`. The whole normalized title must match.
* Use a higher threshold for a family of suffixes following the last spaced hyphen. For example, three distinct dayparts must share a prefix within one channel of one source. Repeats alone do not count. When the threshold is met, the filter removes only matching rows, including earlier ones in that group.

Add positive and negative fixtures in `website/tests/test_epg_title_rules.py` and `test/epg_title_rules_test.dart`. Include a genuine title with similar wording. Run `python3 tools/epg/generate_title_rules.py` and commit the generated Dart table. The Python test checks that it matches the definitions.

The server applies the rules to provider schedules, public guide candidates and publication, including schedules retained from earlier runs. It preserves source timestamps and provenance. Public guide eligibility still requires a current and a future entry. The publisher permits real gaps and never fills them with invented titles.

The server change takes effect on the next guide publication. Private XMLTV imports and Xtream short guides run offline rules bundled with the app. Changes there take effect after a client update and a new import. An unusable private import leaves the previous cache intact.
