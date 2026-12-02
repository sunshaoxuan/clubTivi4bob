"""Download batches without submitting an unbounded executor queue."""
from concurrent.futures import ThreadPoolExecutor, wait
from itertools import islice
from threading import BoundedSemaphore

from resource_limits import DiscoveryDeferred

_POOL = ThreadPoolExecutor(max_workers=8, thread_name_prefix='subtitle-resource')

_BATCHES = BoundedSemaphore(4)


def download_map(function, values):
    if not _BATCHES.acquire(blocking=False):
        raise DiscoveryDeferred('subtitle_download_queue_full')
    try:
        values = iter(values)
        while batch := list(islice(values, 8)):
            futures = [_POOL.submit(function, item) for item in batch]
            wait(futures)
            for future in futures:
                yield future.result()
    finally:
        _BATCHES.release()
