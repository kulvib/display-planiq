import GLib from 'gi://GLib';
import {Extension} from 'resource:///org/gnome/shell/extensions/extension.js';

const ACTIVE_MARKER = '/opt/clientflow/active/client-runtime/libexec/kiosk-cursor-extension/metadata.json';
const IDLE_MS = 5000;
const SAMPLE_MS = 250;

// Local compositor only. No input interception, network, focus or power
// mutation. Pair precisely one visibility inhibition with its own release.
export default class KioskCursorExtension extends Extension {
    enable() {
        if (this._timer || GLib.get_user_name() !== 'clientflow-kiosk')
            return;
        this._tracker = global.backend?.get_cursor_tracker();
        this._idle = global.backend?.get_core_idle_monitor();
        this._inhibited = false;
        this._reportedError = false;
        if (!this._tracker || !this._idle ||
            typeof this._tracker.inhibit_cursor_visibility !== 'function' ||
            typeof this._tracker.uninhibit_cursor_visibility !== 'function') {
            console.warn('CLIENTFLOW_KIOSK_CURSOR_UNSUPPORTED');
            this._tracker = null;
            this._idle = null;
            return;
        }
        this._sample();
        this._timer = GLib.timeout_add(GLib.PRIORITY_DEFAULT, SAMPLE_MS, () => {
            this._sample();
            return GLib.SOURCE_CONTINUE;
        });
    }

    _setHidden(hidden) {
        if (hidden === this._inhibited)
            return;
        if (hidden)
            this._tracker.inhibit_cursor_visibility();
        else
            this._tracker.uninhibit_cursor_visibility();
        this._inhibited = hidden;
    }

    _sample() {
        try {
            // Old releases do not own this feature, including rollback while
            // this Shell process still has the extension module loaded.
            const active = GLib.file_test(ACTIVE_MARKER, GLib.FileTest.IS_REGULAR);
            const idle = active ? Number(this._idle.get_idletime()) : -1;
            this._setHidden(active && Number.isFinite(idle) && idle >= IDLE_MS);
            this._reportedError = false;
        } catch (_error) {
            // Never strand the pointer because observation failed.
            this._setHidden(false);
            if (!this._reportedError) {
                console.warn('CLIENTFLOW_KIOSK_CURSOR_SAMPLE_FAILED');
                this._reportedError = true;
            }
        }
    }

    disable() {
        if (this._timer) {
            GLib.Source.remove(this._timer);
            this._timer = 0;
        }
        if (this._tracker && this._inhibited)
            this._setHidden(false);
        this._tracker = null;
        this._idle = null;
    }
}
