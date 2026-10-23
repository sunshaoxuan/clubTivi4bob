import 'package:flutter/material.dart';

/// Uses the published full path so identical leaf labels stay distinct.
class CatalogCategorySelector extends StatelessWidget {
  const CatalogCategorySelector({
    super.key,
    required this.groups,
    required this.selected,
    required this.onChanged,
  });
  final List<String> groups;
  final String selected;
  final ValueChanged<String> onChanged;
  @override
  Widget build(BuildContext context) => Container(
    height: 48,
    padding: const EdgeInsets.symmetric(horizontal: 12),
    decoration: BoxDecoration(
      color: const Color(0xFF26364D),
      borderRadius: BorderRadius.circular(14),
      border: Border.all(color: Colors.white24),
    ),
    child: DropdownButtonHideUnderline(
      child: DropdownButton<String>(
        isExpanded: true,
        value: groups.contains(selected) ? selected : null,
        hint: const Text(
          '选择直播、轮播或其他内容',
          style: TextStyle(color: Colors.white70, fontSize: 13),
        ),
        dropdownColor: const Color(0xFF1E2D45),
        menuMaxHeight: 320,
        itemHeight: null,
        borderRadius: BorderRadius.circular(14),
        selectedItemBuilder: (context) => [
          for (final group in groups)
            Align(
              alignment: Alignment.centerLeft,
              child: Text(
                group,
                maxLines: 1,
                overflow: TextOverflow.ellipsis,
                style: const TextStyle(color: Colors.white, fontSize: 13),
              ),
            ),
        ],
        items: [
          for (final group in groups)
            DropdownMenuItem(
              value: group,
              child: Padding(
                padding: const EdgeInsets.symmetric(vertical: 12),
                child: Text(
                  group,
                  style: const TextStyle(color: Colors.white, fontSize: 13),
                ),
              ),
            ),
        ],
        onChanged: (value) {
          if (value != null) onChanged(value);
        },
      ),
    ),
  );
}
