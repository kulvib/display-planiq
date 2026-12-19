/* Isolated hosted-CI diagnostic only. Native callbacks avoid GdkEvent
 * marshalling through old PyGObject releases. Never inject or consume input. */
#include <gtk/gtk.h>
#include <math.h>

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
    /* Classify the actual event coordinate in the area, not cursor position
     * sampled after dispatch. Pick is a read-only comparison with delivery,
     * not the cached pointer target itself. Export no raw positions or IDs. */
    gboolean surface_match = surface != NULL && gdk_event_get_surface(event) == surface;
    gboolean known = FALSE;
    gboolean inside = FALSE;
    const char *region = "unknown";
    const char *picked = "unknown";
    double sx, sy;
    if (surface_match && area != NULL && gdk_event_get_position(event, &sx, &sy)
            && isfinite(sx) && isfinite(sy)) {
        double tx, ty;
        gtk_native_get_surface_transform(GTK_NATIVE(window), &tx, &ty);
        if (isfinite(sx + tx) && isfinite(sy + ty) &&
                fabs(sx + tx) <= 65536 && fabs(sy + ty) <= 65536) {
            graphene_point_t at_window = GRAPHENE_POINT_INIT((float)(sx + tx), (float)(sy + ty));
            graphene_point_t at_area;
            GtkWidget *hit = gtk_widget_pick(GTK_WIDGET(window), at_window.x, at_window.y,
                                             GTK_PICK_DEFAULT);
            picked = hit == area ? "area" : hit == GTK_WIDGET(window) ? "window" :
                     hit == NULL ? "none" : "other";
            int width = gtk_widget_get_width(area), height = gtk_widget_get_height(area);
            if (width > 0 && height > 0 && gtk_widget_compute_point(GTK_WIDGET(window), area,
                                                                   &at_window, &at_area)
                    && isfinite(at_area.x) && isfinite(at_area.y)) {
                known = TRUE;
                inside = gtk_widget_contains(area, at_area.x, at_area.y);
                double x = at_area.x / width, y = at_area.y / height;
                region = !inside ? "outside" :
                         fabs(y - .5) <= .09 && fabs(x - .5) <= .045 ? "center" :
                         fabs(y - .5) <= .09 && fabs(x - .75) <= .045 ? "right" :
                         fabs(y - .5) <= .09 && fabs(x - .25) <= .045 ? "left" :
                         "inside_other";
            }
        }
    }
    g_printerr("CI_GDK_CAPTURE scope=%s kind=%s primary=%d active=%d focused=%d surface_match=%d "
               "monotonic_ms=%" G_GINT64_FORMAT " event_ms=%u position_known=%d area_inside=%d "
               "area_region=%s picked=%s area_targetable=%d area_prelight=%d\n",
               scope->name, kind, primary, gtk_window_is_active(window),
               area != NULL && gtk_widget_has_focus(area), surface_match,
               g_get_monotonic_time() / 1000, (unsigned int)gdk_event_get_time(event),
               known, inside, region, picked, area != NULL && gtk_widget_get_can_target(area),
               area != NULL && (gtk_widget_get_state_flags(area) & GTK_STATE_FLAG_PRELIGHT) != 0);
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
