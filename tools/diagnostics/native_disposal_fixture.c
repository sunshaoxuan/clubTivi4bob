/* Test-only blocking C API. Never linked into BobTV production binaries. */
#ifdef _WIN32
#include <windows.h>
#define EXPORT __declspec(dllexport)
#else
#include <errno.h>
#include <time.h>
#define EXPORT __attribute__((visibility("default")))
#endif

EXPORT void mpv_terminate_destroy(void* handle) {
  volatile int* state = (volatile int*)handle;
  *state = 1;
#ifdef _WIN32
  Sleep(750);
#else
  /* VM profiling signals must not shorten the blocking-call fixture. */
  struct timespec remaining = {0, 750000000L};
  while (nanosleep(&remaining, &remaining) != 0) {
    if (errno != EINTR) {
      *state = -1;
      return;
    }
  }
#endif
  *state = 2;
}
