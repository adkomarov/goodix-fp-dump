#!/usr/bin/env python3
"""Small GTK front-end for the fprintd Goodix fingerprint prototype.

The application talks to fprintd over its public system D-Bus API.  It does
not read or store fingerprint images and it does not need to run as root.
"""

import argparse
import math
import sys
import time

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, Gio, GLib, Gtk  # noqa: E402


BUS_NAME = "net.reactivated.Fprint"
MANAGER_PATH = "/net/reactivated/Fprint/Manager"
MANAGER_IFACE = "net.reactivated.Fprint.Manager"
DEVICE_IFACE = "net.reactivated.Fprint.Device"
NO_PROGRESS_TIMEOUT_SECONDS = 45.0

FINGERS = (
    ("right-index-finger", "Right index finger"),
    ("left-index-finger", "Left index finger"),
    ("right-thumb", "Right thumb"),
    ("left-thumb", "Left thumb"),
    ("right-middle-finger", "Right middle finger"),
    ("left-middle-finger", "Left middle finger"),
    ("right-ring-finger", "Right ring finger"),
    ("left-ring-finger", "Left ring finger"),
    ("right-little-finger", "Right little finger"),
    ("left-little-finger", "Left little finger"),
)

# The sensor sees only an 80x64 patch, not the whole fingertip.  Deliberately
# sample different parts during enrollment so later verification is likely to
# overlap at least one stored patch.
ENROLL_PLACEMENTS = (
    "the center of the fingertip pad",
    "slightly left of center",
    "slightly right of center",
    "slightly above center",
    "slightly below center",
    "the upper-left part of the fingertip pad",
    "the upper-right part of the fingertip pad",
    "the lower-left part of the fingertip pad",
    "the lower-right part of the fingertip pad",
    "the center again, with the finger rotated slightly",
)

COLORS = {
    "idle": (0.42, 0.46, 0.53),
    "connecting": (0.20, 0.45, 0.85),
    "preparing": (0.95, 0.60, 0.12),
    "place": (0.12, 0.55, 0.95),
    "scanning": (0.50, 0.30, 0.90),
    "remove": (0.95, 0.42, 0.12),
    "success": (0.10, 0.68, 0.38),
    "error": (0.88, 0.20, 0.25),
}


def variant_value(proxy, name, default=None):
    value = proxy.get_cached_property(name) if proxy else None
    return default if value is None else value.unpack()


def clean_dbus_error(error):
    text = getattr(error, "message", str(error))
    marker = ": "
    if text.startswith("GDBus.Error:") and marker in text:
        text = text.split(marker, 1)[1]
    translations = {
        "No fingerprints enrolled": "No fingerprints are enrolled",
        "No such print": "No print is stored for the selected finger",
        "Device was already claimed": "The sensor is in use by another application",
        "Permission denied": "PolicyKit denied permission",
        "disabled until negative live tests pass": (
            "Safe mode: the matcher is not enabled yet. "
            "Run no-finger and wrong-finger control tests first"
        ),
    }
    for source, translated in translations.items():
        if source.lower() in text.lower():
            return translated
    return text


class SensorIndicator(Gtk.DrawingArea):
    """A dependency-free vector fingerprint status indicator."""

    def __init__(self):
        super().__init__()
        self.state = "idle"
        self.phase = 0.0
        self.set_size_request(220, 220)

    def set_state(self, state):
        self.state = state if state in COLORS else "idle"
        self.queue_draw()

    def set_phase(self, phase):
        self.phase = phase
        self.queue_draw()

    def do_draw(self, cr):
        width = self.get_allocated_width()
        height = self.get_allocated_height()
        cx, cy = width / 2.0, height / 2.0
        radius = min(width, height) * 0.39
        red, green, blue = COLORS[self.state]

        cr.set_source_rgba(red, green, blue, 0.11)
        cr.arc(cx, cy, radius + 17, 0, math.tau)
        cr.fill()

        cr.set_line_width(7)
        cr.set_line_cap(1)
        cr.set_source_rgba(red, green, blue, 0.24)
        cr.arc(cx, cy, radius + 7, 0, math.tau)
        cr.stroke()

        if self.state in {"connecting", "preparing", "scanning"}:
            cr.set_source_rgb(red, green, blue)
            cr.arc(cx, cy, radius + 7, self.phase, self.phase + 1.45)
            cr.stroke()

        cr.save()
        cr.translate(cx, cy + 2)
        cr.scale(0.82, 1.0)
        cr.set_source_rgb(red, green, blue)
        cr.set_line_width(5)

        # Nested open curves resemble a fingerprint and remain crisp at any DPI.
        for curve_radius, start, end in (
            (58, 0.42, 2.72),
            (58, 3.48, 5.86),
            (45, 0.12, 3.05),
            (45, 3.35, 6.10),
            (32, -0.15, 3.30),
            (32, 3.50, 6.40),
            (19, -0.35, 3.55),
        ):
            cr.arc(0, 0, curve_radius, start, end)
            cr.stroke()
        cr.restore()
        return False


class FingerprintWindow(Gtk.Window):
    def __init__(self):
        super().__init__(title="Goodix Fingerprint")
        self.set_default_size(560, 720)
        self.set_resizable(True)
        self.set_border_width(0)
        self.connect("delete-event", self.on_delete)

        self.manager = None
        self.device = None
        self.device_path = None
        self.mode = None
        self.operation_token = 0
        self.claimed = False
        self.operation_started = False
        self.cancel_requested = False
        self.cleaning = False
        self.enroll_stage = 0
        self.enroll_stages = 5
        self.enrolled_fingers = set()
        self.enrolled_fingers_loaded = False
        self.started_at = None
        self.operation_activity_at = None
        self.elapsed_timer = None
        self.animation_timer = None
        self.animation_phase = 0.0
        self.terminal_state = None
        self.verify_waiting_for_empty = False

        self.build_ui()
        self.install_css()
        self.set_visual(
            "connecting",
            "Connecting to the sensor",
            "Checking fprintd and the system D-Bus service…",
        )
        self.set_controls_enabled(False)
        GLib.idle_add(self.connect_device)

    def build_ui(self):
        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.add(root)

        header = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5)
        header.set_border_width(24)
        title = Gtk.Label(label="Fingerprint sensor")
        title.set_xalign(0)
        title.get_style_context().add_class("title")
        self.device_label = Gtk.Label(label="Looking for a device…")
        self.device_label.set_xalign(0)
        self.device_label.get_style_context().add_class("muted")
        header.pack_start(title, False, False, 0)
        header.pack_start(self.device_label, False, False, 0)
        root.pack_start(header, False, False, 0)

        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        card.set_border_width(26)
        card.get_style_context().add_class("card")
        self.indicator = SensorIndicator()
        card.pack_start(self.indicator, False, False, 0)

        self.instruction = Gtk.Label()
        self.instruction.set_line_wrap(True)
        self.instruction.set_justify(Gtk.Justification.CENTER)
        self.instruction.get_style_context().add_class("instruction")
        card.pack_start(self.instruction, False, False, 0)

        self.detail = Gtk.Label()
        self.detail.set_line_wrap(True)
        self.detail.set_max_width_chars(55)
        self.detail.set_justify(Gtk.Justification.CENTER)
        self.detail.get_style_context().add_class("detail")
        card.pack_start(self.detail, False, False, 0)

        self.elapsed_label = Gtk.Label(label="")
        self.elapsed_label.get_style_context().add_class("elapsed")
        card.pack_start(self.elapsed_label, False, False, 0)

        self.progress_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=7)
        self.progress = Gtk.ProgressBar()
        self.progress.set_show_text(True)
        self.progress.set_text("0 / 5")
        self.stage_label = Gtk.Label(label="Frames collected: 0 of 5")
        self.stage_label.get_style_context().add_class("muted")
        self.progress_box.pack_start(self.progress, False, False, 0)
        self.progress_box.pack_start(self.stage_label, False, False, 0)
        self.progress_box.set_no_show_all(True)
        card.pack_start(self.progress_box, False, False, 0)

        root.pack_start(card, True, True, 0)

        controls = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        controls.set_border_width(24)
        finger_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        finger_label = Gtk.Label(label="Finger:")
        finger_label.set_xalign(0)
        self.finger_combo = Gtk.ComboBoxText()
        for finger_id, label in FINGERS:
            self.finger_combo.append(finger_id, label)
        self.finger_combo.set_active_id("right-index-finger")
        self.finger_combo.connect("changed", lambda _combo: self.update_verify_button())
        finger_row.pack_start(finger_label, False, False, 0)
        finger_row.pack_start(self.finger_combo, True, True, 0)
        controls.pack_start(finger_row, False, False, 0)

        buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        self.enroll_button = Gtk.Button(label="Enroll")
        self.enroll_button.connect("clicked", lambda _button: self.start_operation("enroll"))
        self.enroll_button.get_style_context().add_class("suggested-action")
        self.verify_button = Gtk.Button(label="Verify")
        self.verify_button.connect("clicked", lambda _button: self.start_operation("verify"))
        self.stop_button = Gtk.Button(label="Stop")
        self.stop_button.connect("clicked", self.request_stop)
        self.stop_button.get_style_context().add_class("destructive-action")
        self.stop_button.set_no_show_all(True)
        buttons.pack_start(self.enroll_button, True, True, 0)
        buttons.pack_start(self.verify_button, True, True, 0)
        buttons.pack_start(self.stop_button, True, True, 0)
        controls.pack_start(buttons, False, False, 0)

        self.enrolled_label = Gtk.Label(label="")
        self.enrolled_label.set_xalign(0)
        self.enrolled_label.set_line_wrap(True)
        self.enrolled_label.get_style_context().add_class("muted")
        controls.pack_start(self.enrolled_label, False, False, 0)

        expander = Gtk.Expander(label="Technical log")
        scroll = Gtk.ScrolledWindow()
        scroll.set_min_content_height(105)
        self.log_view = Gtk.TextView()
        self.log_view.set_editable(False)
        self.log_view.set_cursor_visible(False)
        self.log_view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        self.log_buffer = self.log_view.get_buffer()
        scroll.add(self.log_view)
        expander.add(scroll)
        controls.pack_start(expander, False, False, 0)
        root.pack_start(controls, False, False, 0)

    def install_css(self):
        css = b"""
            window { background: #f4f6fa; }
            .title { font-size: 26px; font-weight: 700; color: #18202b; }
            .card { background: #ffffff; border-radius: 18px; margin: 0 24px; }
            .instruction { font-size: 24px; font-weight: 700; color: #18202b; }
            .detail { font-size: 15px; color: #4d5968; }
            .muted { color: #6f7b89; }
            .elapsed { font-family: monospace; color: #7c8794; }
            button { min-height: 38px; }
            progressbar trough { min-height: 10px; border-radius: 5px; }
            progressbar progress { border-radius: 5px; }
            textview { font-family: monospace; font-size: 12px; }
        """
        provider = Gtk.CssProvider()
        provider.load_from_data(css)
        screen = Gdk.Screen.get_default()
        if screen:
            Gtk.StyleContext.add_provider_for_screen(
                screen, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
            )

    def log(self, message):
        stamp = time.strftime("%H:%M:%S")
        self.log_buffer.insert(self.log_buffer.get_end_iter(), f"[{stamp}] {message}\n")
        mark = self.log_buffer.create_mark(None, self.log_buffer.get_end_iter(), False)
        self.log_view.scroll_mark_onscreen(mark)

    def connect_device(self):
        try:
            self.manager = Gio.DBusProxy.new_for_bus_sync(
                Gio.BusType.SYSTEM,
                Gio.DBusProxyFlags.NONE,
                None,
                BUS_NAME,
                MANAGER_PATH,
                MANAGER_IFACE,
                None,
            )
            result = self.manager.call_sync(
                "GetDefaultDevice", None, Gio.DBusCallFlags.NONE, 10_000, None
            )
            self.device_path = result.unpack()[0]
            self.device = Gio.DBusProxy.new_for_bus_sync(
                Gio.BusType.SYSTEM,
                Gio.DBusProxyFlags.NONE,
                None,
                BUS_NAME,
                self.device_path,
                DEVICE_IFACE,
                None,
            )
            self.device.connect("g-signal", self.on_device_signal)
            self.device.connect("g-properties-changed", self.on_properties_changed)
            name = variant_value(self.device, "name", "Unknown sensor")
            self.enroll_stages = max(1, variant_value(self.device, "num-enroll-stages", 5))
            self.device_label.set_text(f"{name}  ·  {self.device_path}")
            self.log(f"Connected: {name}, enrollment stages: {self.enroll_stages}")
            self.set_visual(
                "idle",
                "Sensor ready",
                "Select a finger, then start enrollment or verification.",
            )
            self.set_controls_enabled(True)
            self.refresh_enrolled_fingers()
        except GLib.Error as error:
            self.log(f"Connection error: {error.message}")
            self.set_visual(
                "error",
                "Sensor not found",
                "Make sure fprintd is installed and the Goodix device is visible.",
            )
        return GLib.SOURCE_REMOVE

    def call_device(self, method, parameters, callback, timeout=30_000):
        if not self.device:
            callback(None, RuntimeError("The sensor is not connected"))
            return

        def finished(proxy, result, _user_data=None):
            try:
                callback(proxy.call_finish(result), None)
            except GLib.Error as error:
                callback(None, error)

        self.device.call(
            method,
            parameters,
            Gio.DBusCallFlags.NONE,
            timeout,
            None,
            finished,
            None,
        )

    def refresh_enrolled_fingers(self):
        if not self.device or self.mode:
            return

        def listed(result, error):
            if error:
                self.enrolled_fingers = set()
                self.enrolled_fingers_loaded = True
                self.enrolled_label.set_text("No fingers are enrolled yet")
                self.update_verify_button()
                return
            self.enrolled_fingers = set(result.unpack()[0])
            self.enrolled_fingers_loaded = True
            labels = dict(FINGERS)
            names = [labels.get(item, item) for item in sorted(self.enrolled_fingers)]
            text = ", ".join(names) if names else "none"
            self.enrolled_label.set_text(f"Enrolled: {text}")
            self.update_verify_button()

        self.call_device("ListEnrolledFingers", GLib.Variant("(s)", ("",)), listed, 10_000)

    def start_operation(self, mode):
        if self.mode or not self.device:
            return
        finger = self.finger_combo.get_active_id()
        if not finger:
            return
        if mode == "verify" and self.enrolled_fingers_loaded and finger not in self.enrolled_fingers:
            self.set_visual(
                "error",
                "No stored fingerprint",
                "Enroll the selected finger first.",
            )
            return
        if mode == "enroll" and finger in self.enrolled_fingers:
            if not self.confirm_reenrollment(finger):
                return

        self.operation_token += 1
        token = self.operation_token
        self.mode = mode
        self.claimed = False
        self.operation_started = False
        self.cancel_requested = False
        self.cleaning = False
        self.enroll_stage = 0
        self.terminal_state = None
        self.verify_waiting_for_empty = mode == "verify"
        self.start_timers()
        self.set_controls_enabled(False)
        self.stop_button.show()
        self.stop_button.set_sensitive(True)
        self.progress_box.set_visible(mode == "enroll")
        self.update_progress()

        action = "enrollment" if mode == "enroll" else "verification"
        self.set_visual(
            "preparing",
            "Preparing the sensor",
            f"Starting {action}. Keep your finger away for now.",
        )
        self.log(f"Starting {mode}, finger={finger}")

        def claimed(_result, error):
            if token != self.operation_token:
                return
            if error:
                self.fail_operation(clean_dbus_error(error), token)
                return
            self.claimed = True
            self.log("Sensor claimed through fprintd")
            if self.cancel_requested:
                self.cleanup_remote(token)
                return
            method = "EnrollStart" if mode == "enroll" else "VerifyStart"
            self.call_device(
                method,
                GLib.Variant("(s)", (finger,)),
                lambda result, start_error: self.on_operation_started(
                    token, mode, result, start_error
                ),
            )

        # Empty username means the current D-Bus caller and avoids setusername privileges.
        self.call_device("Claim", GLib.Variant("(s)", ("",)), claimed)

    def on_operation_started(self, token, mode, _result, error):
        if token != self.operation_token:
            return
        if error:
            self.fail_operation(clean_dbus_error(error), token)
            return
        self.operation_started = True
        self.operation_activity_at = time.monotonic()
        self.log(f"fprintd accepted {'EnrollStart' if mode == 'enroll' else 'VerifyStart'}")
        if self.cancel_requested:
            self.cleanup_remote(token)
            return

        # EnrollStart/VerifyStart acknowledges the asynchronous D-Bus request,
        # not completion of the hardware initialization.  Showing "place"
        # here could make the user touch the sensor while the clean flat-field
        # calibration frame is still being acquired.  Wait for the driver's
        # real finger-needed property instead (or honor it if it raced ahead
        # of the method reply).
        if mode == "verify" and self.verify_waiting_for_empty:
            self.set_visual(
                "remove",
                "Keep the sensor clear",
                "Do not touch it before the blue prompt; the driver is rejecting stale frames.",
            )
        elif variant_value(self.device, "finger-needed", False):
            detail = (
                f"Capture starts in 3 seconds. Place {self.enrollment_placement_hint()} on the sensor."
                if mode == "enroll"
                else "Press the fingertip pad firmly against the sensor."
            )
            self.set_visual("place", "Place your finger", detail)
        else:
            self.set_visual(
                "preparing",
                "Calibrating the sensor",
                "Keep your finger away until the indicator turns blue.",
            )

    def on_device_signal(self, _proxy, _sender_name, signal_name, parameters):
        values = parameters.unpack()
        if self.mode:
            self.operation_activity_at = time.monotonic()
        self.log(f"Signal {signal_name}: {values}")
        if signal_name == "EnrollStatus" and self.mode == "enroll":
            self.handle_enroll_status(*values)
        elif signal_name == "VerifyStatus" and self.mode == "verify":
            self.handle_verify_status(*values)
        elif signal_name == "VerifyFingerSelected" and values:
            labels = dict(FINGERS)
            self.log(f"fprintd selected: {labels.get(values[0], values[0])}")

    def on_properties_changed(self, _proxy, changed_properties, _invalidated):
        changed = changed_properties.unpack()
        if not changed:
            return
        self.log(f"Properties: {changed}")
        if not self.mode or self.terminal_state:
            return
        self.operation_activity_at = time.monotonic()
        needed = changed.get("finger-needed")
        present = changed.get("finger-present")
        if self.mode == "verify" and self.verify_waiting_for_empty:
            if needed is True:
                self.verify_waiting_for_empty = False
                self.set_visual(
                    "place",
                    "Place your finger",
                    "The sensor is clear. Press the fingertip pad firmly now.",
                )
            else:
                self.set_visual(
                    "remove",
                    "Keep the sensor clear",
                    "Wait for the blue prompt before touching it again.",
                )
            return
        if present is True:
            self.set_visual(
                "scanning",
                "Capturing…",
                "Keep your finger still until the next instruction.",
            )
        elif needed is True:
            detail = (
                f"Capture starts in 3 seconds. Place {self.enrollment_placement_hint()} on the sensor and hold still."
                if self.mode == "enroll"
                else "Press firmly. If the indicator turns blue again, reposition the same finger slightly."
            )
            self.set_visual(
                "place",
                "Place your finger",
                detail,
            )

    def enrollment_placement_hint(self):
        index = min(self.enroll_stage, len(ENROLL_PLACEMENTS) - 1)
        return ENROLL_PLACEMENTS[index]

    def handle_enroll_status(self, result, done):
        token = self.operation_token
        if result == "enroll-stage-passed":
            self.enroll_stage = min(self.enroll_stage + 1, self.enroll_stages)
            self.update_progress()
            self.set_visual(
                "remove",
                f"Frame {self.enroll_stage} of {self.enroll_stages} captured",
                "Remove your finger. A blue prompt will show the next position.",
            )
            return
        if result == "enroll-completed":
            self.enroll_stage = self.enroll_stages
            self.update_progress()
            self.terminal_state = "success"
            self.set_visual(
                "success",
                "Fingerprint saved",
                "Done. Remove your finger from the sensor.",
            )
        elif result == "enroll-remove-and-retry":
            self.set_visual(
                "remove",
                "Remove your finger",
                "Then place it again in a slightly different position.",
            )
        elif result in {
            "enroll-retry-scan",
            "enroll-finger-not-centered",
            "enroll-swipe-too-short",
        }:
            self.set_visual(
                "place",
                "Try the scan again",
                "Place your finger flatter and press more firmly.",
            )
        else:
            self.terminal_state = "error"
            self.set_visual(
                "error",
                "Enrollment did not complete",
                f"fprintd status: {result}. Remove your finger.",
            )
        if done:
            self.cleanup_remote(token)

    def handle_verify_status(self, result, done):
        token = self.operation_token
        if result == "verify-match":
            self.terminal_state = "success"
            self.set_visual(
                "success",
                "Fingerprint matched",
                "Verification passed. Remove your finger from the sensor.",
            )
        elif result == "verify-no-match":
            self.terminal_state = "error"
            self.set_visual(
                "error",
                "Fingerprint did not match",
                "Remove your finger. You can retry with a flatter placement.",
            )
        elif result == "verify-remove-and-retry":
            self.set_visual(
                "remove",
                "Remove your finger",
                "Then place it on the sensor again.",
            )
        elif result in {
            "verify-retry-scan",
            "verify-finger-not-centered",
            "verify-swipe-too-short",
        }:
            self.set_visual(
                "place",
                "Try the scan again",
                "Place the same finger flat and press firmly.",
            )
        else:
            self.terminal_state = "error"
            self.set_visual(
                "error",
                "Verification error",
                f"fprintd status: {result}. Remove your finger.",
            )
        if done:
            self.cleanup_remote(token)

    def request_stop(self, _button=None):
        if not self.mode:
            return
        self.cancel_requested = True
        self.terminal_state = "cancelled"
        self.stop_button.set_sensitive(False)
        self.set_visual(
            "preparing",
            "Stopping…",
            "Remove your finger from the sensor.",
        )
        self.log("Stop requested")
        if self.claimed and self.operation_started:
            self.cleanup_remote(self.operation_token)

    def fail_operation(self, message, token):
        if token != self.operation_token:
            return
        self.terminal_state = "error"
        self.log(f"Error: {message}")
        self.set_visual("error", "Could not start", message)
        self.cleanup_remote(token)

    def cleanup_remote(self, token):
        if token != self.operation_token or self.cleaning:
            return
        self.cleaning = True

        def release_device():
            if not self.claimed:
                self.complete_cleanup(token)
                return

            def released(_result, error):
                if error:
                    self.log(f"Release: {clean_dbus_error(error)}")
                self.claimed = False
                self.complete_cleanup(token)

            self.call_device("Release", None, released)

        if self.operation_started:
            method = "EnrollStop" if self.mode == "enroll" else "VerifyStop"

            def stopped(_result, error):
                if error:
                    self.log(f"{method}: {clean_dbus_error(error)}")
                self.operation_started = False
                release_device()

            self.call_device(method, None, stopped, 60_000)
        else:
            release_device()

    def complete_cleanup(self, token):
        if token != self.operation_token:
            return
        previous_mode = self.mode
        terminal = self.terminal_state
        self.stop_timers()
        self.mode = None
        self.cleaning = False
        self.cancel_requested = False
        self.verify_waiting_for_empty = False
        self.stop_button.hide()
        self.progress_box.set_visible(False)
        self.set_controls_enabled(True)
        self.log("Sensor released")
        if terminal == "cancelled":
            self.set_visual(
                "idle",
                "Operation stopped",
                "You can start it again.",
            )
        # fprintd removes the previous template before re-enrollment starts,
        # including when the new enrollment later fails. Always re-read storage.
        if previous_mode == "enroll":
            GLib.timeout_add(350, self._refresh_once)

    def _refresh_once(self):
        self.refresh_enrolled_fingers()
        return GLib.SOURCE_REMOVE

    def update_progress(self):
        total = max(1, self.enroll_stages)
        current = min(self.enroll_stage, total)
        self.progress.set_fraction(current / total)
        self.progress.set_text(f"{current} / {total}")
        self.stage_label.set_text(f"Frames collected: {current} of {total}")

    def set_visual(self, state, title, detail):
        self.indicator.set_state(state)
        self.instruction.set_text(title)
        self.detail.set_text(detail)

    def set_controls_enabled(self, enabled):
        self.finger_combo.set_sensitive(enabled)
        self.enroll_button.set_sensitive(enabled)
        self.verify_button.set_sensitive(enabled)
        if enabled:
            self.update_verify_button()

    def update_verify_button(self):
        if self.mode or not self.device:
            return
        finger = self.finger_combo.get_active_id()
        can_verify = (
            not self.enrolled_fingers_loaded
            or (finger is not None and finger in self.enrolled_fingers)
        )
        self.verify_button.set_sensitive(can_verify)
        if self.enrolled_fingers_loaded and not can_verify:
            self.verify_button.set_tooltip_text(
                "Enroll this finger first"
            )
        else:
            self.verify_button.set_tooltip_text(None)

    def confirm_reenrollment(self, finger):
        label = dict(FINGERS).get(finger, finger)
        dialog = Gtk.MessageDialog(
            transient_for=self,
            modal=True,
            message_type=Gtk.MessageType.WARNING,
            buttons=Gtk.ButtonsType.NONE,
            text=f"Replace the fingerprint for “{label}”?",
        )
        dialog.format_secondary_text(
            "fprintd removes the old template before a new enrollment starts. "
            "If the driver fails, the previous fingerprint will be lost."
        )
        dialog.add_button("Cancel", Gtk.ResponseType.CANCEL)
        dialog.add_button("Replace", Gtk.ResponseType.OK)
        response = dialog.run()
        dialog.destroy()
        return response == Gtk.ResponseType.OK

    def start_timers(self):
        self.stop_timers()
        self.started_at = time.monotonic()
        self.operation_activity_at = None
        self.elapsed_timer = GLib.timeout_add(100, self.update_elapsed)
        self.animation_timer = GLib.timeout_add(40, self.update_animation)

    def stop_timers(self):
        if self.elapsed_timer:
            source = GLib.MainContext.default().find_source_by_id(self.elapsed_timer)
            if source is not None:
                source.destroy()
            self.elapsed_timer = None
        if self.animation_timer:
            source = GLib.MainContext.default().find_source_by_id(self.animation_timer)
            if source is not None:
                source.destroy()
            self.animation_timer = None
        self.started_at = None
        self.operation_activity_at = None

    def update_elapsed(self):
        if self.started_at is None:
            self.elapsed_timer = None
            return GLib.SOURCE_REMOVE
        elapsed = time.monotonic() - self.started_at
        self.elapsed_label.set_text(f"Elapsed: {elapsed:05.1f} s")
        if (
            self.mode
            and self.operation_started
            and not self.cleaning
            and self.operation_activity_at is not None
            and time.monotonic() - self.operation_activity_at
            >= NO_PROGRESS_TIMEOUT_SECONDS
        ):
            self.terminal_state = "error"
            self.log(
                f"No progress for {NO_PROGRESS_TIMEOUT_SECONDS:.0f} s; stopping the operation"
            )
            self.set_visual(
                "error",
                "The sensor did not respond",
                "There has been no new frame for 45 seconds. "
                "Remove your finger; you can retry after the sensor is released.",
            )
            self.cleanup_remote(self.operation_token)
        return GLib.SOURCE_CONTINUE

    def update_animation(self):
        self.animation_phase = (self.animation_phase + 0.055) % math.tau
        self.indicator.set_phase(self.animation_phase)
        return GLib.SOURCE_CONTINUE

    def on_delete(self, *_args):
        if self.device and self.claimed:
            if self.operation_started:
                stop_method = "EnrollStop" if self.mode == "enroll" else "VerifyStop"
                self.device.call(
                    stop_method, None, Gio.DBusCallFlags.NONE, 2_000, None, None, None
                )
            self.device.call(
                "Release", None, Gio.DBusCallFlags.NONE, 2_000, None, None, None
            )
        Gtk.main_quit()
        return False


def check_connection():
    manager = Gio.DBusProxy.new_for_bus_sync(
        Gio.BusType.SYSTEM,
        Gio.DBusProxyFlags.NONE,
        None,
        BUS_NAME,
        MANAGER_PATH,
        MANAGER_IFACE,
        None,
    )
    result = manager.call_sync(
        "GetDefaultDevice", None, Gio.DBusCallFlags.NONE, 10_000, None
    )
    path = result.unpack()[0]
    device = Gio.DBusProxy.new_for_bus_sync(
        Gio.BusType.SYSTEM,
        Gio.DBusProxyFlags.NONE,
        None,
        BUS_NAME,
        path,
        DEVICE_IFACE,
        None,
    )
    print(f"device_path={path}")
    for name in ("name", "scan-type", "num-enroll-stages", "finger-needed", "finger-present"):
        print(f"{name}={variant_value(device, name)}")


def main(argv=None):
    parser = argparse.ArgumentParser(description="GUI for the Goodix fingerprint sensor via fprintd")
    parser.add_argument(
        "--check",
        action="store_true",
        help="check fprintd/D-Bus connectivity without opening a window",
    )
    args = parser.parse_args(argv)
    if args.check:
        try:
            check_connection()
        except GLib.Error as error:
            print(f"error={clean_dbus_error(error)}", file=sys.stderr)
            return 1
        return 0

    window = FingerprintWindow()
    window.show_all()
    window.stop_button.hide()
    window.progress_box.hide()
    try:
        Gtk.main()
    except KeyboardInterrupt:
        # Ctrl+C is a normal way to close a development utility.  GTK's
        # fallback SIGINT handler raises KeyboardInterrupt after leaving the
        # loop; do not print a misleading traceback for it.
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
