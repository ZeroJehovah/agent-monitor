/* Native Windows regression/benchmark harness. No network or live settings.
 * Build against main.c (or -DWIDGET_SOURCE='".../main-before.c"') and run on
 * Windows. Its fixed clock makes before/after frame pixels comparable. */
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <stdio.h>
#include <stdint.h>
#include <assert.h>
#include <string.h>

static unsigned metric_calls, dc_calls;
static LONGLONG frame_ticks;
static BOOL test_counter(LARGE_INTEGER *value) {
    value->QuadPart = frame_ticks;
    return TRUE;
}
static HDC counted_get_dc(HWND hwnd) {
    dc_calls++;
    return GetDC(hwnd);
}
static BOOL counted_metrics(HDC hdc, TEXTMETRICW *metrics) {
    metric_calls++;
    return GetTextMetricsW(hdc, metrics);
}
#define QueryPerformanceCounter test_counter
#define GetDC counted_get_dc
#define GetTextMetricsW counted_metrics
#define wWinMain widget_entry_point
#ifndef WIDGET_SOURCE
#define WIDGET_SOURCE "../windows/AgentMonitorWidget/src/main.c"
#endif
#include WIDGET_SOURCE
#undef QueryPerformanceCounter
#undef GetDC
#undef GetTextMetricsW
#undef wWinMain

static double thread_cpu_ms(void) {
    FILETIME created, exited, kernel, user;
    ULARGE_INTEGER k, u;
    assert(GetThreadTimes(GetCurrentThread(), &created, &exited, &kernel, &user));
    k.LowPart = kernel.dwLowDateTime; k.HighPart = kernel.dwHighDateTime;
    u.LowPart = user.dwLowDateTime; u.HighPart = user.dwHighDateTime;
    return (double)(k.QuadPart + u.QuadPart) / 10000.0;
}

#ifndef WIDGET_BASELINE
static void assert_native_blending(HDC target, unsigned char *pixels) {
    RECT area = {0, 0, 64, 64};
    RECT dot = {20, 20, 34, 34};
    assert(ensure_widget_buffer(&g_app.frame_buffer, target, 64, 64));
    for (int frame = 0; frame < 120; ++frame) {
        COLORREF background = frame % 2 ? RGB(34, 34, 34) : RGB(39, 39, 39);
        HBRUSH brush = CreateSolidBrush(background);
        const char *status = frame % 2 ? STATUS_RUNNING : STATUS_WAITING;
        frame_ticks = (LONGLONG)frame * 32000;
        FillRect(target, &area, brush);
        FillRect(g_app.frame_buffer.hdc, &area, brush);
        DeleteObject(brush);
        draw_status_indicator(target, &dot, status, background);
        GdiFlush();
        g_app.software_frame_active = 1;
        g_app.frame_clip = area;
        draw_status_indicator(g_app.frame_buffer.hdc, &dot, status, background);
        g_app.software_frame_active = 0;
        for (int y = 0; y < area.bottom; ++y)
            for (int x = 0; x < area.right; ++x)
                assert(!memcmp(pixels + (y * 640 + x) * 4,
                    g_app.frame_buffer.bits + (y * g_app.frame_buffer.width + x) * 4, 3));
    }
}

/* A partial paint must exactly match a fresh full paint, even where adjacent
 * running/waiting halos overlap or an exposed strip cuts through a dot. */
static void assert_partial_paints(HDC target, unsigned char *pixels) {
    size_t bytes = 640U * 1000U * 4U;
    unsigned char *expected = malloc(bytes);
    unsigned char *previous = malloc(bytes);
    RECT client;
    assert(expected && previous);
    GetClientRect(g_app.hwnd, &client);
    for (int frame = 0; frame < 120; ++frame) {
        RECT dirty;
        frame_ticks = (LONGLONG)frame * 32000;
        GdiFlush();
        memcpy(previous, pixels, bytes);
        paint_widget_buffered(g_app.hwnd, target);
        GdiFlush();
        memcpy(expected, pixels, bytes);
        memcpy(pixels, previous, bytes);
        UnionRect(&dirty, &g_app.running_bounds, &g_app.waiting_bounds);
        int saved = SaveDC(target);
        IntersectClipRect(target, dirty.left, dirty.top, dirty.right, dirty.bottom);
        paint_widget_buffered(g_app.hwnd, target);
        GdiFlush();
        for (int y = 0; y < client.bottom; ++y)
            for (int x = 0; x < client.right; ++x)
                assert(!memcmp(pixels + (y * 640 + x) * 4,
                    expected + (y * 640 + x) * 4, 3));
        RestoreDC(target, saved);
        /* Force an expose of only a small strip, including border/text. */
        dirty.left = frame % client.right;
        dirty.right = dirty.left + 1;
        dirty.top = 0;
        dirty.bottom = client.bottom;
        saved = SaveDC(target);
        IntersectClipRect(target, dirty.left, 0, dirty.right, dirty.bottom);
        for (int y = 0; y < client.bottom; ++y)
            memset(pixels + (y * 640 + dirty.left) * 4, 255, 3);
        paint_widget_buffered(g_app.hwnd, target);
        GdiFlush();
        for (int y = 0; y < client.bottom; ++y)
            assert(!memcmp(pixels + (y * 640 + dirty.left) * 4,
                expected + (y * 640 + dirty.left) * 4, 3));
        RestoreDC(target, saved);
    }
    free(expected);
    free(previous);
}

static void assert_snapshot_changes(void) {
    FetchResult *result = calloc(1, sizeof(*result));
    assert(result);
    result->count = g_app.session_count;
    memcpy(result->sessions, g_app.sessions, sizeof(Session) * result->count);
    assert(!apply_successful_fetch_result(result));
    strcpy(result->sessions[0].status, STATUS_FAILED);
    assert(apply_successful_fetch_result(result));
    assert(!apply_successful_fetch_result(result));
    strcpy(result->sessions[0].status, STATUS_SUCCESS);
    assert(apply_successful_fetch_result(result));
    strcpy(result->sessions[0].waiting_reason, "permission");
    assert(apply_successful_fetch_result(result));
    result->sessions[0].pid++;
    assert(apply_successful_fetch_result(result));
    result->count = 0;
    for (int i = 1; i < EMPTY_RESULT_CONFIRMATIONS; ++i) {
        assert(!apply_successful_fetch_result(result));
        assert(g_app.session_count > 0);
    }
    assert(apply_successful_fetch_result(result));
    assert(g_app.session_count == 0);
    assert(!apply_successful_fetch_result(result));
    free(result);
}
#endif

int main(void) {
    WNDCLASSW wc = {0};
    HDC screen, target;
    HBITMAP bitmap;
    HGDIOBJ old_bitmap;
    BITMAPINFO info = {0};
    unsigned char *pixels;
    const int frames = 4500;
    wc.lpfnWndProc = DefWindowProcW;
    wc.hInstance = GetModuleHandleW(NULL);
    wc.lpszClassName = L"AgentMonitorRenderSmoke";
    assert(RegisterClassW(&wc));
    g_app.hwnd = CreateWindowW(wc.lpszClassName, L"", WS_POPUP,
        100, 100, 640, 1000, NULL, NULL, wc.hInstance, NULL);
    assert(g_app.hwnd);
    g_app.performance_frequency.QuadPart = 1000000;
    g_app.display_font_points = DEFAULT_DISPLAY_FONT_POINTS;
    g_app.fetch_completed = 1;
    update_display_font();
    screen = GetDC(g_app.hwnd);
    target = CreateCompatibleDC(screen);
    info.bmiHeader.biSize = sizeof(BITMAPINFOHEADER);
    info.bmiHeader.biWidth = 640;
    info.bmiHeader.biHeight = -1000;
    info.bmiHeader.biPlanes = 1;
    info.bmiHeader.biBitCount = 32;
    bitmap = CreateDIBSection(screen, &info, DIB_RGB_COLORS,
        (void **)&pixels, NULL, 0);
    assert(bitmap && target);
    old_bitmap = SelectObject(target, bitmap);
    for (int sessions = 3; sessions <= 48; sessions *= 4) {
        for (int tucked = 0; tucked <= 1; ++tucked) {
            g_app.session_count = sessions;
            for (int i = 0; i < sessions; ++i) {
                Session *s = &g_app.sessions[i];
                s->pid = 1000 + i;
                s->started_at = 1700000000.0 + i;
                snprintf(s->directory, sizeof(s->directory), "/synthetic/project-%d", i / 3);
                strcpy(s->status, i % 3 == 0 ? STATUS_WAITING : STATUS_RUNNING);
                strcpy(s->server_id, "benchmark");
                strcpy(s->server_name, "Benchmark");
            }
            rebuild_directory_rows();
            g_app.edge_tuck_progress = tucked ? EDGE_TUCK_PROGRESS_MAX : 0;
            g_app.edge_tuck_target_collapsed = tucked;
            g_app.edge_tuck_side = tucked ? 1 : 0;
            SetWindowPos(g_app.hwnd, NULL, 100, 100,
                actual_panel_width(), panel_height(), SWP_NOZORDER | SWP_NOACTIVATE);
            clear_indicator_bitmap_cache();
            g_app.static_buffer_dirty = 1;
            for (int i = 0; i < 450; ++i) {
                frame_ticks = (LONGLONG)i * 8000;
                paint_widget_buffered(g_app.hwnd, target);
            }
            GdiFlush();
            metric_calls = dc_calls = 0;
            double start_cpu = thread_cpu_ms();
            LARGE_INTEGER start, end, frequency;
            QueryPerformanceFrequency(&frequency);
            QueryPerformanceCounter(&start);
            for (int i = 0; i < frames; ++i) {
                frame_ticks = (LONGLONG)i * 8000;
                paint_widget_buffered(g_app.hwnd, target);
            }
            GdiFlush();
            QueryPerformanceCounter(&end);
            double cpu = thread_cpu_ms() - start_cpu;
            unsigned measured_metrics = metric_calls, measured_dcs = dc_calls;
            int width = actual_panel_width(), height = panel_height();
            uint64_t hash = 14695981039346656037ULL;
            for (int y = 0; y < height; ++y)
                for (int x = 0; x < width; ++x)
                    for (int c = 0; c < 3; ++c)
                        hash = (hash ^ pixels[(y * 640 + x) * 4 + c]) * 1099511628211ULL;
            printf("sessions=%d tucked=%d frames=%d cpu_ms=%.3f wall_ms=%.3f metric_calls=%u dc_calls=%u hash=%016llx\n",
                sessions, tucked, frames, cpu,
                (double)(end.QuadPart-start.QuadPart)*1000.0/frequency.QuadPart,
                measured_metrics, measured_dcs, (unsigned long long)hash);
            fflush(stdout);
#ifndef WIDGET_BASELINE
            assert(measured_metrics == 0 && measured_dcs == 0);
            assert_partial_paints(target, pixels);
#endif
        }
    }
#ifndef WIDGET_BASELINE
    assert_snapshot_changes();
    for (int i = 0; i < display_size_count(); ++i) {
        g_app.display_font_points = DISPLAY_FONT_SIZES[i];
        update_display_font();
        assert(g_app.font_height == 0);
        assert(ui_font_height() > 0);
        metric_calls = 0;
        ui_row_height();
        assert(metric_calls == 0);
    }
    assert_native_blending(target, pixels);
#endif
    clear_indicator_bitmap_cache();
    release_widget_buffer(&g_app.static_buffer);
    release_widget_buffer(&g_app.frame_buffer);
    SelectObject(target, old_bitmap);
    DeleteObject(bitmap);
    DeleteDC(target);
    ReleaseDC(g_app.hwnd, screen);
    DeleteObject(g_app.font);
    DestroyWindow(g_app.hwnd);
    puts("render smoke passed");
    return 0;
}
