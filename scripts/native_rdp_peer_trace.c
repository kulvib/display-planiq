/* Hosted CI only. Observe the actual decoded mouse callback and the shadow
 * backend callback without altering coordinates, flags, results, or timing
 * policy. Loaded only into the single private X11 shadow peer. */
#define _DEFAULT_SOURCE
#define _POSIX_C_SOURCE 200809L
#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
#include <inttypes.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/stat.h>
#include <sys/types.h>
#include <sys/select.h>
#include <time.h>
#include <unistd.h>
/* Signed distribution headers contain deprecated declarations internally.
 * Scope the suppression only to those headers; our code remains -Werror. */
#pragma GCC diagnostic push
#pragma GCC diagnostic ignored "-Wdeprecated-declarations"
#include <freerdp/freerdp.h>
#include <freerdp/input.h>
#include <freerdp/peer.h>
#include <freerdp/server/shadow.h>
#pragma GCC diagnostic pop

#define LIMIT 128U
#define WIDTH 2560U
#define HEIGHT 1080U
static int trace_fd = -1;
static psPeerInitialize original_initialize;
static pMouseEvent original_decoded;
static pfnShadowMouseEvent original_forwarded;
static atomic_flag claimed = ATOMIC_FLAG_INIT;
static _Thread_local unsigned int sequence;
static unsigned int next_sequence;

typedef BOOL (*context_new_ex_fn)(freerdp_peer*, const rdpSettings*);

static void line(const char* data, size_t length)
{
    /* The log FD is a regular, privately created file supplied by the harness.
     * Never print an arbitrary RDP field or inspect keyboard/credential data. */
    if (trace_fd >= 0) {
        int saved = errno;
        ssize_t written = write(trace_fd, data, length);
        (void)written;
        errno = saved;
    }
}

static void status(const char* message)
{
    char buf[128];
    int n = snprintf(buf, sizeof(buf), "CF_PEER_STATUS=%s\n", message);
    if (n > 0 && (size_t)n < sizeof(buf))
        line(buf, (size_t)n);
}

static const char* region(UINT16 x, UINT16 y)
{
    if (x >= WIDTH || y >= HEIGHT)
        return "outside";
    if (y >= 443 && y <= 637) {
        if (x >= 1165 && x <= 1395) return "center";
        if (x >= 1805 && x <= 2035) return "right";
        if (x >= 525 && x <= 755) return "left";
    }
    return "inside_other";
}

static void observe(const char* scope, unsigned int id, UINT16 flags, UINT16 x, UINT16 y)
{
    if (id == 0 || id > LIMIT)
        return;
    struct timespec now;
    if (clock_gettime(CLOCK_MONOTONIC, &now) != 0)
        return;
    uint64_t ms = (uint64_t)now.tv_sec * 1000U + (uint64_t)now.tv_nsec / 1000000U;
    /* Wheel payload is deliberately not logged, nor raw x/y coordinates. */
    const int wheel = (flags & (PTR_FLAGS_WHEEL | PTR_FLAGS_HWHEEL)) != 0;
    char buf[256];
    int n = snprintf(buf, sizeof(buf),
        "CF_PEER_EVENT scope=%s seq=%u monotonic_ms=%" PRIu64 " move=%d primary=%d down=%d wheel=%d region=%s\n",
        scope, id, ms, !!(flags & PTR_FLAGS_MOVE), !!(flags & PTR_FLAGS_BUTTON1),
        !!(flags & PTR_FLAGS_DOWN), wheel, wheel ? "not_applicable" : region(x,y));
    if (n > 0 && (size_t)n < sizeof(buf))
        line(buf, (size_t)n);
}

static BOOL forwarded(rdpShadowSubsystem* subsystem, rdpShadowClient* client,
                      UINT16 flags, UINT16 x, UINT16 y)
{
    observe("forwarded", sequence, flags, x, y);
    return original_forwarded(subsystem, client, flags, x, y);
}

static BOOL decoded(rdpInput* input, UINT16 flags, UINT16 x, UINT16 y)
{
    const unsigned int prior = sequence;
    sequence = ++next_sequence;
    if (sequence == LIMIT + 1U)
        status("OVERFLOW");
    observe("decoded", sequence, flags, x, y);
    BOOL result = original_decoded(input, flags, x, y);
    sequence = prior;
    return result;
}

static BOOL initialize(freerdp_peer* peer)
{
    BOOL result = original_initialize(peer);
    if (!result)
        return result;
    if (!peer->context || !peer->context->input || !peer->context->input->MouseEvent ||
            peer->ContextSize != sizeof(rdpShadowClient)) {
        status("UNEXPECTED_INPUT_CONTEXT");
        return result;
    }
    rdpShadowClient* client = (rdpShadowClient*)peer->context;
    rdpShadowSubsystem* subsystem = client->server ? client->server->subsystem : NULL;
    if (!subsystem || !subsystem->MouseEvent) {
        status("UNEXPECTED_SHADOW_CONTEXT");
        return result;
    }
    original_decoded = peer->context->input->MouseEvent;
    original_forwarded = subsystem->MouseEvent;
    subsystem->MouseEvent = forwarded;
    peer->context->input->MouseEvent = decoded;
    status("BOUND");
    return result;
}

/* The shadow library calls this exported core API before its client thread
 * registers input callbacks and invokes peer->Initialize. Interpose that
 * cross-library boundary, not a potentially locally bound peer constructor. */
BOOL freerdp_peer_context_new_ex(freerdp_peer* peer, const rdpSettings* settings)
{
    context_new_ex_fn real = (context_new_ex_fn)dlsym(RTLD_NEXT, "freerdp_peer_context_new_ex");
    if (!real)
        return FALSE;
    BOOL result = real(peer, settings);
    if (!result)
        return result;
    if (atomic_flag_test_and_set(&claimed)) {
        status("ADDITIONAL_PEER");
        return result;
    }
    const char* value = getenv("CF_CI_PEER_TRACE_FD");
    char* end = NULL;
    long fd = value ? strtol(value, &end, 10) : -1;
    struct stat st;
    if (!value || end == value || *end != '\0' || fd < 3 || fd > 65535 ||
            fstat((int)fd, &st) != 0 || !S_ISREG(st.st_mode))
        return result;
    trace_fd = (int)fd;
    if (!peer || !peer->Initialize || peer->ContextSize != sizeof(rdpShadowClient)) {
        status("UNEXPECTED_PEER_CONTEXT");
        return result;
    }
    original_initialize = peer->Initialize;
    peer->Initialize = initialize;
    status("CONTEXT_BOUND");
    return result;
}
