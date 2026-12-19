/* Isolated hosted-CI diagnostic only. Native callbacks avoid GdkEvent
 * marshalling through old PyGObject releases. Never inject or consume input. */
#include <gtk/gtk.h>

typedef struct {
    const char *name;
    unsigned int buttons;
    unsigned int movement;
} CaptureScope;

static CaptureScope window_scope = {"window", 0, 0};
static CaptureScope area_scope = {"area", 0, 0};

static gboolean capture(GtkEventControllerLegacy *controller,
                        GdkEvent *event, gpointer data)
{
    CaptureScope *scope = data;
    const GdkEventType type = gdk_event_get_event_type(event);
    const char *kind;
    gboolean primary = FALSE;
    switch (type) {
    case GDK_BUTTON_PRESS:
    case GDK_BUTTON_RELEASE:
        if (scope->buttons++ >= 48)
            return FALSE;
        kind = type == GDK_BUTTON_PRESS ? "press" : "release";
        primary = gdk_button_event_get_button(event) == GDK_BUTTON_PRIMARY;
        break;
    case GDK_MOTION_NOTIFY:
    case GDK_ENTER_NOTIFY:
    case GDK_LEAVE_NOTIFY:
        if (scope->movement++ >= 12)
            return FALSE;
        kind = type == GDK_MOTION_NOTIFY ? "motion" :
               type == GDK_ENTER_NOTIFY ? "enter" : "leave";
        break;
    default:
        return FALSE;
    }
    GtkWidget *widget = gtk_event_controller_get_widget(GTK_EVENT_CONTROLLER(controller));
    GtkRoot *root = gtk_widget_get_root(widget);
    if (!GTK_IS_WINDOW(root))
        return FALSE;
    GtkWindow *window = GTK_WINDOW(root);
    GdkSurface *surface = gtk_native_get_surface(GTK_NATIVE(window));
    GtkWidget *area = gtk_window_get_child(window);
    g_printerr("CI_GDK_CAPTURE scope=%s kind=%s primary=%d active=%d focused=%d surface_match=%d "
               "monotonic_ms=%" G_GINT64_FORMAT " event_ms=%u\n",
               scope->name, kind, primary, gtk_window_is_active(window),
               area != NULL && gtk_widget_has_focus(area),
               surface != NULL && gdk_event_get_surface(event) == surface,
               g_get_monotonic_time() / 1000, (unsigned int)gdk_event_get_time(event));
    return FALSE; /* Never consume or claim the event. */
}

static void install_capture(GtkWidget *widget, CaptureScope *scope)
{
    GtkEventController *observer = gtk_event_controller_legacy_new();
    gtk_event_controller_set_propagation_phase(observer, GTK_PHASE_CAPTURE);
    g_signal_connect(observer, "event", G_CALLBACK(capture), scope);
    gtk_widget_add_controller(widget, observer);
}

int clientflow_ci_attach_capture(void)
{
    GApplication *application = g_application_get_default();
    if (!GTK_IS_APPLICATION(application))
        return 0;
    GList *windows = gtk_application_get_windows(GTK_APPLICATION(application));
    if (windows == NULL || windows->next != NULL || !GTK_IS_APPLICATION_WINDOW(windows->data))
        return 0;
    GtkWindow *window = GTK_WINDOW(windows->data);
    GtkWidget *area = gtk_window_get_child(window);
    if (g_strcmp0(gtk_window_get_title(window), "ClientFlow input qualification") != 0 ||
            !GTK_IS_DRAWING_AREA(area))
        return 0;
    static gboolean installed = FALSE;
    if (installed)
        return 0;
    installed = TRUE;
    install_capture(GTK_WIDGET(window), &window_scope);
    install_capture(area, &area_scope);
    g_printerr("CI_GDK_CAPTURE_INSTALLED=window,area\n");
    return 1;
}
