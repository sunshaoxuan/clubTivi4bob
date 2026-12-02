import gzip
import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from service import snapshot


class PrivateSnapshotTests(unittest.TestCase):
    def test_backend_uses_local_verified_snapshots_after_anonymous_access_closes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)/'channel-catalog'
            (root/'snapshots').mkdir(parents=True)
            data = {'schemaVersion': 1, 'version': 'test', 'channels': []}
            body = gzip.compress(json.dumps(data).encode())
            digest = hashlib.sha256(body).hexdigest()
            (root/'manifest.json').write_text(json.dumps({'sha256': digest}))
            (root/'snapshots'/(digest+'.json.gz')).write_bytes(body)
            with patch.dict(os.environ, BOBTV_SUBTITLE_SNAPSHOT_ROOT=directory), \
                    patch('service.public_read', side_effect=AssertionError('unexpected network')):
                self.assertEqual(snapshot('channel-catalog'), data)
                path = root/'snapshots'/(digest+'.json.gz')
                original = path.stat()
                path.write_bytes(bytes([body[0] ^ 1]) + body[1:])
                os.utime(path, ns=(original.st_atime_ns, original.st_mtime_ns))
                self.assertEqual(path.stat().st_size, original.st_size)
                with self.assertRaisesRegex(ValueError, 'local_snapshot_checksum'):
                    snapshot('channel-catalog')


if __name__ == '__main__':
    unittest.main()
