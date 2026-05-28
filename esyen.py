#!/usr/bin/env python3
"""
Esyen — Keep your Mac awake from the menu bar
Part of the waiter-plate family

ชื่อ Esyen มาจาก "เอสเปรสโซ่เย็น" — กาแฟในแบบเฉพาะของไทย
ใช้ /usr/bin/caffeinate (ปลอดภัย, ไม่ต้อง password) สำหรับ Awake Mode
และ /usr/bin/pmset disablesleep (ต้อง admin password) สำหรับ Aggressive Mode

run:  python3 esyen.py
"""

import os
import re
import json
import time
import atexit
import signal
import subprocess
from typing import Optional

import rumps
from AppKit import NSImage, NSApplication, NSAlert

# ── Duration choices (ใช้ทั้ง Awake และ Aggressive) ──────
DURATIONS = [
    ("15 minutes",  15 * 60),
    ("30 minutes",  30 * 60),
    ("1 hour",      60 * 60),
    ("2 hours",    120 * 60),
    ("4 hours",    240 * 60),
]

# ── SF Symbols (template image — ปรับสีตาม theme อัตโนมัติ) ──
SYMBOL_OFF        = "eye.half.closed.fill"
SYMBOL_AWAKE      = "eye.fill"
SYMBOL_AGGRESSIVE = "eye.trianglebadge.exclamationmark.fill"

CAFFEINATE = "/usr/bin/caffeinate"
PMSET      = "/usr/bin/pmset"

# App icon (สำหรับ dock / cmd+tab — ไม่ใช่ menu bar icon)
APP_ICON_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                              "esyen-app-icon.png")

# State file — ใช้ detect unclean shutdown (aggressive mode ค้าง)
STATE_DIR = os.path.expanduser("~/.esyen")
STATE_FILE = os.path.join(STATE_DIR, "state.json")


class EsyenApp(rumps.App):
    def __init__(self):
        # title="" → ไม่แสดง text ข้าง icon ตอนเริ่ม (countdown จะใส่ทีหลัง)
        super().__init__("Esyen", title="", quit_button=None)

        # Awake Mode (caffeinate) state
        self.proc: Optional[subprocess.Popen] = None
        self.expiry: Optional[float] = None
        self._awake_duration_label: Optional[str] = None

        # Aggressive Mode (pmset disablesleep) state
        self._aggressive_active: bool = False
        self._aggressive_expiry: Optional[float] = None
        self._aggressive_duration_label: Optional[str] = None

        # flag ป้องกัน set app icon ซ้ำทุก tick (set แค่ครั้งแรกพอ)
        self._app_icon_set = False

        self._build_menu()

        # ตรวจ orphan state ตอน startup —
        # เผื่อ Esyen รอบก่อน crash โดย disablesleep ค้างอยู่ที่ 1
        self._check_orphan_aggressive()

        # tick ทุก 1 วินาที — countdown smooth + ครั้งแรก set icon ให้พร้อม
        # (icon ต้อง set หลัง _nsapp พร้อม ซึ่งคือหลัง .run() — เลยให้ tick จัดการ)
        self._timer = rumps.Timer(self._on_tick, 1)
        self._timer.start()

        # Signal handlers — cleanup ก่อน process ถูกฆ่า (SIGKILL handle ไม่ได้ → พึ่ง state file แทน)
        self._setup_signal_handlers()

        # Best-effort cleanup ตอน process ปิดผิดปกติ
        atexit.register(self._cleanup_at_exit)

    # ── State file (crash recovery) ────────────────────────
    def _write_state_file(self):
        """บันทึกว่า aggressive mode active — ใช้ detect unclean shutdown"""
        try:
            os.makedirs(STATE_DIR, exist_ok=True)
            with open(STATE_FILE, 'w') as f:
                json.dump({"pid": os.getpid(), "timestamp": time.time()}, f)
        except Exception:
            pass

    @staticmethod
    def _clear_state_file():
        """ลบ state file — aggressive mode ปิดเรียบร้อย"""
        try:
            os.remove(STATE_FILE)
        except FileNotFoundError:
            pass
        except Exception:
            pass

    @staticmethod
    def _has_dirty_state() -> bool:
        return os.path.exists(STATE_FILE)

    # ── Signal handlers ──────────────────────────────────────
    def _setup_signal_handlers(self):
        for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
            signal.signal(sig, self._signal_handler)

    def _signal_handler(self, signum, frame):
        self._kill_caffeinate()
        if self._aggressive_active:
            try:
                subprocess.run(
                    ["sudo", "-n", PMSET, "-a", "disablesleep", "0"],
                    timeout=2, capture_output=True
                )
            except Exception:
                pass
            self._aggressive_active = False
            self._clear_state_file()
        os._exit(0)

    # ── Menu construction ─────────────────────────────────
    def _build_menu(self):
        # Awake Mode — parent + submenu duration
        self.awake_item = rumps.MenuItem("Awake Mode")
        self.awake_duration_items = {}
        for label, secs in DURATIONS:
            child = rumps.MenuItem(
                label,
                callback=lambda _s, l=label, sec=secs: self._activate_awake(l, sec),
            )
            self.awake_item.add(child)
            self.awake_duration_items[label] = child
        self.awake_item.add(rumps.separator)
        self.awake_item.add(rumps.MenuItem("Turn off", callback=self._on_awake_off))

        # Aggressive Mode — parent + submenu duration
        self.aggressive_item = rumps.MenuItem("Aggressive Mode (Lid OK)")
        self.aggressive_duration_items = {}
        for label, secs in DURATIONS:
            child = rumps.MenuItem(
                label,
                callback=lambda _s, l=label, sec=secs: self._activate_aggressive(l, sec),
            )
            self.aggressive_item.add(child)
            self.aggressive_duration_items[label] = child
        self.aggressive_item.add(rumps.separator)
        self.aggressive_item.add(rumps.MenuItem("Turn off", callback=self._on_aggressive_off))

        self.menu.add(self.awake_item)
        self.menu.add(self.aggressive_item)
        self.menu.add(rumps.separator)
        self.menu.add(rumps.MenuItem("About Esyen", callback=self._on_about))
        self.menu.add(rumps.MenuItem("Quit Esyen", callback=self._on_quit))

    # ── App icon (สำหรับ dock / cmd+tab — แทน Python rocket default) ──
    def _set_app_icon(self):
        """โหลด PNG → set เป็น dock icon. ต้องเรียกหลัง .run() เพื่อให้ NSApplication พร้อม"""
        if self._app_icon_set:
            return
        if not os.path.exists(APP_ICON_PATH):
            self._app_icon_set = True  # หลีกเลี่ยง retry ทุก tick
            return
        try:
            img = NSImage.alloc().initWithContentsOfFile_(APP_ICON_PATH)
            if img is not None:
                NSApplication.sharedApplication().setApplicationIconImage_(img)
                self._app_icon_set = True
        except Exception:
            pass

    # ── Alerts (ใช้ icon ของ Esyen แทน Python rocket default) ──
    def _show_alert(self, title: str, message: str = "", buttons=None) -> int:
        """แสดง NSAlert แบบ custom พร้อม icon ของ Esyen.
           Return: 1 = ปุ่มแรก, 0 = ปุ่มที่สอง, -1 = ปุ่มที่สาม"""
        alert = NSAlert.alloc().init()
        alert.setMessageText_(title)
        if message:
            alert.setInformativeText_(message)
        for btn in (buttons or ["OK"]):
            alert.addButtonWithTitle_(btn)
        if os.path.exists(APP_ICON_PATH):
            icon = NSImage.alloc().initWithContentsOfFile_(APP_ICON_PATH)
            if icon is not None:
                alert.setIcon_(icon)
        response = alert.runModal()
        # NSAlertFirstButtonReturn = 1000, Second = 1001, Third = 1002
        if response == 1000: return 1
        if response == 1001: return 0
        if response == 1002: return -1
        return 0

    # ── Menu bar icon (SF Symbols via AppKit) ────────────
    def _set_icon(self, symbol_name: str):
        """โหลด SF Symbol → NSImage → set template (ปรับสีตาม theme)"""
        img = NSImage.imageWithSystemSymbolName_accessibilityDescription_(
            symbol_name, None
        )
        if img is None:
            # symbol ไม่รู้จัก (macOS เก่ากว่า 11) — fallback เป็น text
            self.title = "Esyen"
            return
        img.setTemplate_(True)
        try:
            btn = self._nsapp.nsstatusitem.button()
            if btn is not None:
                btn.setImage_(img)
        except Exception:
            # _nsapp ยังไม่พร้อม (call ก่อน .run()) — จะ retry ใน tick ถัดไป
            pass

    # ── Awake Mode (caffeinate) ──────────────────────────
    def _awake_is_active(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def _activate_awake(self, label: str, duration_secs: int):
        """เริ่ม caffeinate ใหม่ (kill ของเดิมก่อนถ้ามี)"""
        self._kill_caffeinate()

        cmd = [CAFFEINATE, "-dis", "-t", str(duration_secs)]
        try:
            self.proc = subprocess.Popen(cmd)
        except FileNotFoundError:
            self._show_alert(
                "caffeinate not found",
                f"Expected at {CAFFEINATE}"
            )
            return
        self.expiry = time.monotonic() + duration_secs
        self._awake_duration_label = label
        self._refresh_ui()

    def _kill_caffeinate(self):
        if self._awake_is_active():
            try:
                self.proc.terminate()
                self.proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                self.proc.kill()
            except Exception:
                pass
        self.proc = None
        self.expiry = None
        self._awake_duration_label = None

    def _on_awake_off(self, _sender):
        self._kill_caffeinate()
        self._refresh_ui()

    # ── Aggressive Mode (pmset disablesleep) ─────────────
    def _set_disablesleep(self, enable: bool) -> bool:
        """เรียก pmset ผ่าน AppleScript admin — เด้ง password dialog ของ macOS.
           ใช้ `with prompt` เพื่อใส่ context ของ Esyen ใน dialog
           (title ยังเป็น 'osascript' จนกว่าจะ package เป็น .app)"""
        val = "1" if enable else "0"
        action = "enable" if enable else "disable"
        prompt = (
            f"Esyen needs your password to {action} Aggressive Mode "
            f"(keep your Mac awake even when the lid is closed)."
        )
        script = (
            f'do shell script "{PMSET} -a disablesleep {val}" '
            f'with prompt "{prompt}" '
            f'with administrator privileges'
        )
        try:
            r = subprocess.run(
                ["osascript", "-e", script],
                capture_output=True, text=True, timeout=120
            )
            return r.returncode == 0
        except Exception:
            return False

    @staticmethod
    def _read_disablesleep_state() -> bool:
        try:
            r = subprocess.run([PMSET, "-g"], capture_output=True, text=True, timeout=3)
            m = re.search(r'disablesleep\s+(\d)', r.stdout)
            return bool(m and m.group(1) == "1")
        except Exception:
            return False

    def _check_orphan_aggressive(self):
        """ถ้า disablesleep ค้าง (จาก state file หรือ pmset -g) → ถามผู้ใช้"""
        dirty_state = self._has_dirty_state()
        disablesleep_on = self._read_disablesleep_state()

        # state file ค้างแต่ disablesleep ปิดแล้ว → ลบ stale file จบ
        if dirty_state and not disablesleep_on:
            self._clear_state_file()
            return

        if not disablesleep_on:
            return

        response = self._show_alert(
            "Aggressive Mode is active",
            "Found pmset disablesleep=1 already enabled "
            "(maybe Esyen crashed previously).\n\n"
            "Disable it now?",
            ["Disable", "Keep on"]
        )
        if response == 1:
            if not self._set_disablesleep(False):
                rumps.notification("Esyen", "Could not disable",
                                   "Try: sudo pmset -a disablesleep 0")
            self._clear_state_file()
        else:
            # sync state ใน app ให้ตรงระบบ — ไม่รู้เวลาเหลือ ใส่ default 2 ชม.
            self._aggressive_active = True
            self._aggressive_expiry = time.monotonic() + 2 * 60 * 60
            self._aggressive_duration_label = None
            self._write_state_file()

    def _activate_aggressive(self, label: str, duration_secs: int):
        # ถ้า active อยู่แล้ว → แค่อัปเดต timer ไม่ขอ password ใหม่
        if self._aggressive_active:
            self._aggressive_expiry = time.monotonic() + duration_secs
            self._aggressive_duration_label = label
            self._refresh_ui()
            return

        response = self._show_alert(
            f"Enable Aggressive Mode for {label}?",
            "Mac will not sleep — even when lid closes.\n"
            f"Auto-disables after {label}, for safety.\n\n"
            "Requires admin password.",
            ["Enable", "Cancel"]
        )
        if response != 1:
            return

        if not self._set_disablesleep(True):
            self._show_alert(
                "Could not enable Aggressive Mode",
                "Esyen could not set pmset disablesleep "
                "(you may have cancelled the password prompt)."
            )
            return

        self._aggressive_active = True
        self._aggressive_expiry = time.monotonic() + duration_secs
        self._aggressive_duration_label = label
        self._write_state_file()
        self._refresh_ui()

    def _deactivate_aggressive(self, silent: bool = False):
        ok = self._set_disablesleep(False)
        # reset state ฝั่ง app ไม่ว่า command จะสำเร็จหรือไม่
        self._aggressive_active = False
        self._aggressive_expiry = None
        self._aggressive_duration_label = None
        self._clear_state_file()
        self._refresh_ui()
        if not ok and not silent:
            rumps.notification("Esyen", "Could not fully disable",
                "ลอง terminal: sudo pmset -a disablesleep 0")

    def _on_aggressive_off(self, _sender):
        if self._aggressive_active:
            self._deactivate_aggressive()
        else:
            self._refresh_ui()

    def _cleanup_at_exit(self):
        """Best-effort — ใช้ sudo -n (non-interactive, ไม่เด้ง dialog) ถ้า credentials ยัง cache อยู่ก็สำเร็จ
           ถ้าไม่สำเร็จ → state file ยังค้าง → startup ครั้งถัดไปจะจับได้"""
        if not self._aggressive_active:
            return
        try:
            subprocess.run(
                ["sudo", "-n", PMSET, "-a", "disablesleep", "0"],
                timeout=2, capture_output=True
            )
        except Exception:
            pass
        self._clear_state_file()

    # ── Tick: timeout sync + UI refresh ──────────────────
    def _on_tick(self, _sender):
        # Set app icon ครั้งแรกหลัง .run() เริ่มแล้ว (NSApplication พร้อม)
        self._set_app_icon()

        # ถ้า caffeinate timeout เอง → sync state
        if self.proc is not None and self.proc.poll() is not None:
            self.proc = None
            self.expiry = None
            self._awake_duration_label = None

        # Aggressive auto-disable เมื่อ timer หมด
        if (self._aggressive_active and self._aggressive_expiry
                and time.monotonic() >= self._aggressive_expiry):
            self._deactivate_aggressive(silent=True)
            rumps.notification(
                "Esyen", "Aggressive Mode ended",
                "Auto-disabled"
            )

        self._refresh_ui()

    # ── About + Quit ─────────────────────────────────────
    def _on_about(self, _sender):
        self._show_alert(
            "Esyen",
            "Esyen is a macOS menu bar app that prevents your Mac from "
            "sleeping — by wrapping two built-in macOS tools, caffeinate "
            "and pmset, in a lightweight UI, countdowns, and safety "
            "guardrails.\n\n"
            "Two modes:\n\n"
            "Awake: uses caffeinate to block idle and display sleep "
            "without requiring any special permissions.\n\n"
            "Aggressive: goes further with pmset disablesleep, keeping "
            "your Mac awake even with the lid closed — at the cost of "
            "needing admin access, because your laptop shouldn't cook "
            "in your bag.\n\n"
            "No telemetry. No background services. Quit Esyen and "
            "everything reverts.\n\n"
            "Built with rumps & coffee\n\n"
            "Pond Narongrit"
        )

    def _on_quit(self, _sender):
        self._kill_caffeinate()
        if self._aggressive_active:
            self._deactivate_aggressive(silent=True)
        rumps.quit_application()

    # ── UI refresh: icon + countdown + checkmarks ────────
    def _refresh_ui(self):
        awake = self._awake_is_active()
        aggressive = self._aggressive_active

        # Parent menu items: ติ๊กถ้า mode active
        self.awake_item.state      = 1 if awake else 0
        self.aggressive_item.state = 1 if aggressive else 0

        # Submenu: ติ๊กที่ duration ที่กำลัง active
        for label, item in self.awake_duration_items.items():
            item.state = 1 if (awake and label == self._awake_duration_label) else 0
        for label, item in self.aggressive_duration_items.items():
            item.state = 1 if (aggressive and label == self._aggressive_duration_label) else 0

        # Icon priority: aggressive > awake > off
        if aggressive:
            self._set_icon(SYMBOL_AGGRESSIVE)
        elif awake:
            self._set_icon(SYMBOL_AWAKE)
        else:
            self._set_icon(SYMBOL_OFF)

        # Countdown text ข้าง icon
        if aggressive and self._aggressive_expiry:
            remaining = max(0, int(self._aggressive_expiry - time.monotonic()))
            self.title = " " + self._format_duration(remaining)
        elif awake and self.expiry:
            remaining = max(0, int(self.expiry - time.monotonic()))
            self.title = " " + self._format_duration(remaining)
        else:
            self.title = ""

    @staticmethod
    def _format_duration(secs: int) -> str:
        m, _ = divmod(secs, 60)
        h, m = divmod(m, 60)
        if h: return f"{h}h{m:02d}m"
        if m: return f"{m}m"
        return "<1m"


if __name__ == "__main__":
    EsyenApp().run()
