import importlib.util
from pathlib import Path
import unittest

spec = importlib.util.spec_from_file_location('exporter', Path(__file__).parents[1] / 'export_full_resource_package.py')
exporter = importlib.util.module_from_spec(spec)
spec.loader.exec_module(exporter)


class ExportTests(unittest.TestCase):
    def test_over_limit_categories_keep_every_channel(self):
        categories = [dict(id='root', name='国际', parentId=None)]
        channels = []
        for n in range(1001):
            key = str(n)
            categories.append(dict(id=key, name=key, parentId='root'))
            channels.append(dict(id=key, name=key, categoryId=key,
                                 routes=[dict(id='a', url='https://example.org/live')]))
        package, report = exporter.export(dict(categories=categories, channels=channels), 'https://example.org/all.bobtv')
        self.assertEqual(len(package['channels']), 1001)
        self.assertEqual(package['categories'], [dict(id='root', name='国际')])
        self.assertEqual(report['categoryDepth'], 1)

    def test_route_limit_preserves_order_and_reports_excess(self):
        row = dict(id='film', name='Film', categoryId='movies',
                   routes=[dict(id=str(n), url=f'https://example.org/{n}') for n in range(34)])
        package, report = exporter.export(dict(categories=[dict(id='movies', name='Movies', parentId=None)], channels=[row]), 'https://example.org/all.bobtv')
        self.assertEqual([r['id'] for r in package['channels'][0]['routes']], [str(n) for n in range(32)])
        self.assertEqual(report['omittedBackupRoutes'], [dict(channelId='film', omittedRoutes=2)])

    def test_stable_identity_and_revision(self):
        catalog = dict(categories=[dict(id='a', name='A', parentId=None)], channels=[])
        with self.assertRaises(ValueError):
            exporter.export(catalog, 'https://example.org/all.bobtv')
        catalog['channels'] = [dict(id='b', name='B', categoryId='a', routes=[dict(id='r', url='https://example.org/live')])]
        a, _ = exporter.export(catalog, 'https://example.org/all.bobtv')
        b, _ = exporter.export(catalog, 'https://example.org/all.bobtv')
        self.assertEqual(a, b)
        catalog['channels'][0]['name'] = 'Renamed'
        c, _ = exporter.export(catalog, 'https://example.org/all.bobtv')
        self.assertEqual(c['id'], a['id'])
        self.assertNotEqual(c['revision'], a['revision'])


if __name__ == '__main__':
    unittest.main()
