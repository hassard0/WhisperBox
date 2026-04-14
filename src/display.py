#!/usr/bin/env python3
"""
VoxPi dashboard for the 480x320 HDMI/LCD display.

Layout:
  - Top status bar: LISTENING / PAUSED / REC, SoC temp, BT indicator
  - Transcription panel: rolling window of recent phrases
  - Health panel: CPU and RAM usage bars
  - Footer stats: phrases, chars, whisper t/s, gemma t/s, uptime
"""

import os
import time
import logging
import textwrap
import threading
from collections import deque

os.environ['SDL_VIDEODRIVER'] = 'dummy'
os.environ['PYGAME_HIDE_SUPPORT_PROMPT'] = '1'

import pygame
import numpy as np

FBDEV = os.environ.get('VOXPI_FBDEV', '/dev/fb0')

logger = logging.getLogger('display')

W, H = 480, 320

BLACK       = (10, 10, 15)
DARK_BG     = (20, 22, 30)
PANEL_BG    = (30, 33, 45)
WHITE       = (230, 230, 230)
GREEN       = (0, 220, 100)
RED         = (255, 50, 50)
AMBER       = (255, 180, 40)
BLUE        = (60, 140, 255)
DIM         = (70, 75, 90)
CYAN        = (0, 200, 200)


class Dashboard:
    def __init__(self):
        pygame.display.init()
        pygame.font.init()
        # Offscreen surface; we blit to /dev/fb0 directly in RGB565.
        self.screen = pygame.Surface((W, H))
        self._fb = None
        try:
            self._fb = open(FBDEV, 'wb', buffering=0)
        except OSError as e:
            logger.warning('Could not open framebuffer %s: %s', FBDEV, e)

        fp = self._find_font()
        self.font_big = pygame.font.Font(fp, 26)
        self.font_med = pygame.font.Font(fp, 16)
        self.font_sm = pygame.font.Font(fp, 13)
        self.font_xs = pygame.font.Font(fp, 11)

        self._lock = threading.Lock()
        self.is_listening = False
        self.bt_connected = False
        self.is_recording = False
        self.transcriptions = deque(maxlen=100)
        self.phrase_count = 0
        self.char_count = 0
        self.start_time = time.time()
        self._running = True
        self.wrap_chars = (W - 30) // self.font_med.size('M')[0]

        self.cpu_pct = 0.0
        self.mem_pct = 0.0
        self.temp_c = 0.0
        self._last_cpu = None
        self._last_sys_sample = 0.0

        self.whisper_tps = 0.0
        self.gemma_tps = 0.0
        self.query_state = None   # None | 'listening' | 'thinking' | 'speaking'

    def _find_font(self):
        for p in ['/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf',
                  '/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf',
                  '/usr/share/fonts/truetype/freefont/FreeMono.ttf', None]:
            if p is None or os.path.exists(p):
                return p
        return None

    def set_listening(self, v):
        with self._lock: self.is_listening = v

    def set_bt_connected(self, v):
        with self._lock: self.bt_connected = v

    def set_recording(self, v):
        with self._lock: self.is_recording = v

    def add_transcription(self, text):
        with self._lock:
            self.transcriptions.append(text)
            self.phrase_count += 1
            self.char_count += len(text)

    def set_query_state(self, state):
        with self._lock:
            self.query_state = state

    def update_tps(self, kind, tps):
        with self._lock:
            if kind == 'whisper':
                self.whisper_tps = float(tps)
            elif kind == 'gemma':
                self.gemma_tps = float(tps)

    def set_status(self, text):
        pass

    def _sample_system(self):
        now = time.time()
        if now - self._last_sys_sample < 1.0:
            return
        self._last_sys_sample = now
        try:
            with open('/proc/stat') as f:
                parts = [int(x) for x in f.readline().split()[1:]]
            idle = parts[3] + parts[4]
            total = sum(parts)
            if self._last_cpu is not None:
                d_idle = idle - self._last_cpu[0]
                d_total = total - self._last_cpu[1]
                if d_total > 0:
                    self.cpu_pct = 100.0 * (1.0 - d_idle / d_total)
            self._last_cpu = (idle, total)
        except Exception:
            pass
        try:
            info = {}
            with open('/proc/meminfo') as f:
                for line in f:
                    k, _, v = line.partition(':')
                    info[k] = int(v.strip().split()[0])
            total_m = info.get('MemTotal', 1)
            avail = info.get('MemAvailable', info.get('MemFree', 0))
            self.mem_pct = 100.0 * (1.0 - avail / total_m)
        except Exception:
            pass
        try:
            with open('/sys/class/thermal/thermal_zone0/temp') as f:
                self.temp_c = int(f.read().strip()) / 1000.0
        except Exception:
            pass

    def _draw_status_bar(self):
        with self._lock:
            listening = self.is_listening
            recording = self.is_recording
            bt = self.bt_connected
            temp = self.temp_c
            qstate = self.query_state

        pygame.draw.rect(self.screen, PANEL_BG, (0, 0, W, 42))

        if qstate == 'listening':
            label, color = "ASK: LISTEN", CYAN
        elif qstate == 'thinking':
            label, color = "THINKING", BLUE
        elif qstate == 'speaking':
            label, color = "SPEAKING", BLUE
        elif listening:
            label, color = ("REC", RED) if recording else ("LISTENING", GREEN)
        else:
            label, color = "PAUSED", AMBER
        surf = self.font_big.render(label, True, color)
        self.screen.blit(surf, (15, 7))

        temp_color = GREEN if temp < 65 else AMBER if temp < 78 else RED
        tlabel = f"{temp:.0f}\u00b0C" if temp > 0 else "--\u00b0C"
        tsurf = self.font_med.render(tlabel, True, temp_color)
        self.screen.blit(tsurf, (W - 120, 12))

        bt_surf = self.font_med.render("BT", True, BLUE if bt else DIM)
        self.screen.blit(bt_surf, (W - bt_surf.get_width() - 28, 12))
        pygame.draw.circle(self.screen, GREEN if bt else RED, (W - 14, 21), 5)

        pygame.draw.line(self.screen, DIM, (0, 42), (W, 42))

    def _draw_transcription(self):
        top_y, bottom_y = 47, 222
        max_lines = (bottom_y - top_y) // self.font_med.get_linesize()

        with self._lock:
            texts = list(self.transcriptions)

        if not texts:
            msg = "Speak to type..."
            surf = self.font_med.render(msg, True, DIM)
            self.screen.blit(surf, ((W - surf.get_width()) // 2, (top_y + bottom_y) // 2 - 10))
            return

        wrapped = []
        for i, t in enumerate(texts):
            for line in (textwrap.wrap(t, width=self.wrap_chars) or ['']):
                wrapped.append((line, i == len(texts) - 1))

        visible = wrapped[-max_lines:]
        y = top_y + 4
        for line, is_latest in visible:
            surf = self.font_med.render(line, True, WHITE if is_latest else DIM)
            self.screen.blit(surf, (15, y))
            y += self.font_med.get_linesize()

    def _draw_bar(self, x, y, w, h, pct, label):
        pct = max(0.0, min(100.0, pct))
        lsurf = self.font_xs.render(label, True, WHITE)
        self.screen.blit(lsurf, (x, y + 1))
        bx = x + 32
        bw = w - 62
        pygame.draw.rect(self.screen, DARK_BG, (bx, y, bw, h))
        pygame.draw.rect(self.screen, DIM, (bx, y, bw, h), 1)
        fill = int((bw - 2) * pct / 100.0)
        color = GREEN if pct < 70 else AMBER if pct < 90 else RED
        if fill > 0:
            pygame.draw.rect(self.screen, color, (bx + 1, y + 1, fill, h - 2))
        psurf = self.font_xs.render(f"{pct:2.0f}%", True, WHITE)
        self.screen.blit(psurf, (bx + bw + 4, y + 1))

    def _draw_health(self):
        top = 225
        pygame.draw.line(self.screen, DIM, (0, top), (W, top))
        pygame.draw.rect(self.screen, PANEL_BG, (0, top + 1, W, 42))
        with self._lock:
            cpu, mem = self.cpu_pct, self.mem_pct
        self._draw_bar(15, top + 7, W - 30, 11, cpu, "CPU")
        self._draw_bar(15, top + 24, W - 30, 11, mem, "RAM")

    def _draw_footer(self):
        bar_y = 270
        pygame.draw.line(self.screen, DIM, (0, bar_y), (W, bar_y))
        pygame.draw.rect(self.screen, PANEL_BG, (0, bar_y + 1, W, H - bar_y - 1))

        with self._lock:
            phrases = self.phrase_count
            wt = self.whisper_tps
            gt = self.gemma_tps

        up = time.time() - self.start_time
        if up < 60:
            up_str = f"{int(up)}s"
        elif up < 3600:
            up_str = f"{int(up // 60)}m"
        else:
            up_str = f"{int(up // 3600)}h{int((up % 3600) // 60)}m"

        stats = [
            ("PHRASES", str(phrases), CYAN),
            ("WHISPER", f"{wt:.0f} t/s", GREEN),
            ("GEMMA", f"{gt:.0f} t/s" if gt > 0 else "--", BLUE),
            ("UPTIME", up_str, AMBER),
        ]

        col_w = W // len(stats)
        for i, (label, value, color) in enumerate(stats):
            cx = i * col_w + 12
            ls = self.font_xs.render(label, True, DIM)
            vs = self.font_sm.render(value, True, color)
            self.screen.blit(ls, (cx, bar_y + 7))
            self.screen.blit(vs, (cx, bar_y + 22))

    def _flip_to_fb(self):
        if self._fb is None:
            return
        # pixels3d returns (W, H, 3); we need (H, W, 3) for row-major framebuffer.
        arr = pygame.surfarray.pixels3d(self.screen)
        rgb = np.transpose(arr, (1, 0, 2)).astype(np.uint16)
        r = (rgb[..., 0] >> 3) & 0x1F
        g = (rgb[..., 1] >> 2) & 0x3F
        b = (rgb[..., 2] >> 3) & 0x1F
        packed = (r << 11) | (g << 5) | b
        try:
            self._fb.seek(0)
            self._fb.write(packed.astype('<u2').tobytes())
        except OSError as e:
            logger.warning('Framebuffer write failed: %s', e)

    def _render(self):
        self._sample_system()
        self.screen.fill(DARK_BG)
        self._draw_status_bar()
        self._draw_transcription()
        self._draw_health()
        self._draw_footer()
        self._flip_to_fb()

    def run_loop(self):
        clock = pygame.time.Clock()
        while self._running:
            self._render()
            clock.tick(3)
        if self._fb is not None:
            try: self._fb.close()
            except Exception: pass
        pygame.quit()

    def stop(self):
        self._running = False


_display = None


def get_display():
    global _display
    if _display is None:
        _display = Dashboard()
    return _display


def peek_display():
    """Return the dashboard if one has been created, else None. Non-creating."""
    return _display


def run_display_thread():
    display = get_display()
    thread = threading.Thread(target=display.run_loop, daemon=True)
    thread.start()
    return display


if __name__ == '__main__':
    logging.basicConfig(level=logging.INFO)
    d = get_display()

    def demo():
        time.sleep(1)
        d.set_bt_connected(True)
        d.set_listening(True)
        d.add_transcription('Hello world, this is a voice keyboard test.')
        d.update_tps('whisper', 42)
        d.update_tps('gemma', 18)
        time.sleep(2)
        d.set_recording(True)
        time.sleep(1)
        d.set_recording(False)
        d.add_transcription('The quick brown fox jumps over the lazy dog.')

    threading.Thread(target=demo, daemon=True).start()
    d.run_loop()
