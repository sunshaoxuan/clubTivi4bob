"""Run provider discovery and persistence under a per-process memory limit."""
import json
import resource
import sys
import threading

from resource_limits import PROVIDER_MEMORY_LIMIT as MEMORY_LIMIT


def limit_memory():
    resource.setrlimit(resource.RLIMIT_AS, (MEMORY_LIMIT, MEMORY_LIMIT))
    threading.stack_size(1024 * 1024)


def main():
    limit_memory()
    from resource_limits import DiscoveryDeferred, workspace
    from subtitle_cache import SubtitleCache
    from subtitle_catalog import discover

    request = json.load(sys.stdin)
    cache = SubtitleCache(request['root'], legacy_roots=request['legacyRoots'])
    try:
        with workspace(cache.root / 'discovery-workspaces') as root:
            cache.get_or_discover(request['programme'], root, discover, lazy=True, **request['options'])
    except (DiscoveryDeferred, MemoryError):
        return 75
    except Exception:
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
