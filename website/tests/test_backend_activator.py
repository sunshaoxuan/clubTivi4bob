import io
from pathlib import Path
import sys
import tarfile

import pytest

sys.path.insert(0, str(Path(__file__).parents[1] / 'deploy'))
from activate_approved_backend import activate, digest

SITE_FILE = 'website/epg_store.py'
SUBTITLE_FILE = 'tools/live_subtitles/discovery_worker.py'
SERVICE = 'bobtv-epg-api.service'


def bundle(path, contents):
    with tarfile.open(path, 'w:gz') as archive:
        for name, content in contents.items():
            entry = tarfile.TarInfo(name)
            entry.size = len(content)
            archive.addfile(entry, io.BytesIO(content))
    return path


@pytest.fixture
def release(tmp_path):
    site = tmp_path / 'site'
    subtitles = tmp_path / 'subtitles'
    site.mkdir()
    subtitles.mkdir()
    (site / 'epg_store.py').write_bytes(b'old = True\n')
    (site / 'app.py').write_bytes(b'production-specific app\n')
    contents = {SITE_FILE: b'new = True\n', SUBTITLE_FILE: b'worker = True\n',
                'website/app.py': b'unapproved app\n'}
    archive = bundle(tmp_path / 'bundle.tar.gz', contents)
    plan = {name: {'before': [before], 'after': digest(contents[name])}
            for name, before in ((SITE_FILE, digest(b'old = True\n')), (SUBTITLE_FILE, None))}
    return archive, plan, {'website': site, 'tools/live_subtitles': subtitles}


class System:
    def __init__(self, fail_starts=0):
        self.actions = []
        self.fail_starts = fail_starts

    def __call__(self, action, *args):
        self.actions.append((action, *args))
        if action == 'show':
            return 'active' if args[-1] in (SERVICE, 'active.timer') else 'inactive'
        if action == 'start' and SERVICE in args and self.fail_starts:
            self.fail_starts -= 1
            raise RuntimeError('fixture service failed')
        return 'active'


def run(release, control):
    activate(*release, control=control, jobs=('active', 'inactive'), consumers=(SERVICE,))


def test_only_approved_files_change_and_timers_stop_before_workers(release):
    control = System()
    run(release, control)
    _, _, roots = release
    assert (roots['website'] / 'epg_store.py').read_bytes() == b'new = True\n'
    assert (roots['website'] / 'app.py').read_bytes() == b'production-specific app\n'
    assert (roots['tools/live_subtitles'] / 'discovery_worker.py').exists()
    assert ('start', 'inactive.timer') not in control.actions
    assert control.actions.index(('stop', 'active.timer', 'inactive.timer')) < control.actions.index(
        ('stop', 'active.service', 'inactive.service'))
    assert control.actions[-2:] == [('is-active', SERVICE), ('start', 'active.timer')]
    assert not list(roots['website'].glob('.bobtv-activation-*'))


def test_source_drift_refuses_before_units_are_stopped(release):
    _, _, roots = release
    (roots['website'] / 'epg_store.py').write_bytes(b'existing local patch\n')
    control = System()
    with pytest.raises(ValueError, match='live_digest_mismatch'):
        run(release, control)
    assert control.actions == []


def test_activation_failure_restores_originals_without_backup_files(release):
    control = System(fail_starts=1)
    with pytest.raises(RuntimeError, match='fixture service failed'):
        run(release, control)
    _, _, roots = release
    assert (roots['website'] / 'epg_store.py').read_bytes() == b'old = True\n'
    assert not (roots['tools/live_subtitles'] / 'discovery_worker.py').exists()
    assert control.actions[-2:] == [('is-active', SERVICE), ('start', 'active.timer')]
    for root in roots.values():
        assert not list(root.glob('.bobtv-activation-*'))


def test_failed_recovery_reports_error_then_fixed_release_can_recover(release):
    with pytest.raises(RuntimeError, match='redeploy_approved_sha'):
        run(release, System(fail_starts=2))
    run(release, System())
    _, _, roots = release
    assert (roots['website'] / 'epg_store.py').read_bytes() == b'new = True\n'


def test_changed_archive_content_refuses_before_units_are_stopped(release):
    archive, _, _ = release
    bundle(archive, {SITE_FILE: b'changed = True\n', SUBTITLE_FILE: b'worker = True\n'})
    control = System()
    with pytest.raises(ValueError, match='archive_digest_mismatch'):
        run(release, control)
    assert control.actions == []


def test_explicit_recovery_starts_expected_inactive_consumers(release):
    class Interrupted(System):
        def __call__(self, action, *args):
            if action == 'show':
                return 'enabled' if '--property=UnitFileState' in args and args[-1] == 'active.timer' else 'inactive'
            return super().__call__(action, *args)

    control = Interrupted()
    activate(*release, control=control, jobs=('active', 'inactive'), consumers=(SERVICE,), recover=True)
    assert control.actions[-3:] == [('start', SERVICE), ('is-active', SERVICE), ('start', 'active.timer')]
