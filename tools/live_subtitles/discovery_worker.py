"""Run provider discovery and persistence under a per-process memory limit."""
import json
import resource
import signal
import sys
import threading

from resource_limits import DiscoveryDeferred, PROVIDER_MEMORY_LIMIT as MEMORY_LIMIT, workspace

# The exit status is the entire diagnostic protocol. No child text is accepted.
MEMORY_ERROR = 76
MEMORY_REASONS = {
    MEMORY_ERROR: 'subtitle_provider_memory_error_unknown',
    81: 'subtitle_provider_memory_error_imports',
    82: 'subtitle_provider_memory_error_tls',
    83: 'subtitle_provider_memory_error_download',
    84: 'subtitle_provider_memory_error_parse',
    85: 'subtitle_provider_memory_error_cache',
    86: 'subtitle_provider_memory_error_persist',
}
MEMORY_FRAMES = {
    'importlib._bootstrap': {'_find_and_load': 81, '_find_and_load_unlocked': 81, '_load_unlocked': 81},
    'importlib._bootstrap_external': {'exec_module': 81, 'get_code': 81},
    'ssl': {'create_default_context': 82, 'load_default_certs': 82, 'wrap_socket': 82,
            '_create': 82, 'do_handshake': 82},
    'subtitle_catalog': {'_verified_tls_context': 82, 'read': 83, 'parse_srt': 84,
                         'page_links': 84, 'load_resource': 85, 'save_resource': 86},
    'subtitle_stremio': {'read': 83},
    'subtitle_subdl': {'read': 83, 'unpack': 84},
    'subtitle_io': {'download_map': 83},
    'scrapling.parser': {'__init__': 84, 'css': 84, 'xpath': 84},
    'lxml.html': {'fromstring': 84, 'document_fromstring': 84},
    'subtitle_cache': {'read_index': 85, 'load': 85, 'hydrate_resources': 85,
                       'write_index': 86, 'atomic': 86, 'persist_blob': 86, 'store': 86},
    'resource_limits': {'write_workspace': 86, 'write_workspace_text': 86},
}
DEFERRED = 75
DEFERRED_EXIT_CODES = {
    'subtitle_workspaces_busy': 77,
    'subtitle_workspace_budget': 78,
    'subtitle_download_queue_full': 79,
    'subtitle_index_size_limit': 80,
}
DEFERRED_REASONS = {
    DEFERRED: 'subtitle_provider_process_deferred',
    **MEMORY_REASONS,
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


def memory_exit_code(traceback):
    """Use the innermost recognized frame. Never inspect or format frame data."""
    status = MEMORY_ERROR
    while traceback is not None:
        frame = traceback.tb_frame
        functions = MEMORY_FRAMES.get(frame.f_globals.get('__name__'))
        if functions is not None:
            status = functions.get(frame.f_code.co_name, status)
        traceback = traceback.tb_next
    return status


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
    except MemoryError as error:
        try:
            return memory_exit_code(error.__traceback__)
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
