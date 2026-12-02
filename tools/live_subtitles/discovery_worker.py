"""Run provider discovery and persistence under a per-process memory limit."""
import json
import resource
import signal
import sys
import threading

from resource_limits import DiscoveryDeferred, PROVIDER_MEMORY_LIMIT as MEMORY_LIMIT, workspace

# The exit status is the entire diagnostic protocol. No child text is accepted.
MEMORY_ERROR = 76
DEFERRED = 75
DEFERRED_EXIT_CODES = {
    'subtitle_workspaces_busy': 77,
    'subtitle_workspace_budget': 78,
    'subtitle_download_queue_full': 79,
    'subtitle_index_size_limit': 80,
}
DEFERRED_REASONS = {
    DEFERRED: 'subtitle_provider_process_deferred',
    MEMORY_ERROR: 'subtitle_provider_memory_error',
    **{code: reason for reason, code in DEFERRED_EXIT_CODES.items()},
}
SIGNAL_REASONS = {
    signal.SIGKILL: 'subtitle_provider_signal_kill',
    signal.SIGTERM: 'subtitle_provider_signal_term',
    signal.SIGSEGV: 'subtitle_provider_signal_segv',
    signal.SIGABRT: 'subtitle_provider_signal_abrt',
}


def check_worker_status(status):
    if status < 0:
        raise DiscoveryDeferred(SIGNAL_REASONS.get(-status, 'subtitle_provider_signal_other'))
    if status in DEFERRED_REASONS:
        raise DiscoveryDeferred(DEFERRED_REASONS[status])
    if status == 1:
        raise RuntimeError('subtitle_provider_process_failed')
    if status != 0:
        raise RuntimeError('subtitle_provider_process_invalid_status')


def limit_memory():
    resource.setrlimit(resource.RLIMIT_AS, (MEMORY_LIMIT, MEMORY_LIMIT))
    threading.stack_size(1024 * 1024)


def run_discovery():
    limit_memory()
    from subtitle_cache import SubtitleCache
    from subtitle_catalog import discover

    request = json.load(sys.stdin)
    cache = SubtitleCache(request['root'], legacy_roots=request['legacyRoots'])
    with workspace(cache.root / 'discovery-workspaces') as root:
        cache.get_or_discover(request['programme'], root, discover, lazy=True, **request['options'])


def main():
    try:
        run_discovery()
    except MemoryError:
        return MEMORY_ERROR
    except DiscoveryDeferred as error:
        reason = error.args[0] if len(error.args) == 1 else None
        return DEFERRED_EXIT_CODES.get(reason, DEFERRED) if type(reason) is str else DEFERRED
    except Exception:
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
