import math
from pathlib import Path
import random
import subprocess
import tempfile
import threading
import time
import board
import digitalio
from gpiozero import Button, OutputDevice
from gpiozero.pins.lgpio import LGPIOFactory
from PIL import Image, ImageDraw
from adafruit_rgb_display import ili9341


def find_rp1_chip(default=15):
    for chip_dir in sorted(Path("/sys/bus/gpio/devices").glob("gpiochip*")):
        compat_file = chip_dir / "of_node" / "compatible"
        if compat_file.exists():
            compat = compat_file.read_text(errors="ignore").lower()
            if "rp1" in compat:
                return int(chip_dir.name.removeprefix("gpiochip"))
    return default


pin_factory = LGPIOFactory(chip=find_rp1_chip())

spi = board.SPI()
cs_pin = digitalio.DigitalInOut(board.D5)     # Pin fisico 29
dc_pin = digitalio.DigitalInOut(board.D25)    # Pin fisico 22
reset_pin = digitalio.DigitalInOut(board.D24) # Pin fisico 18

tft = ili9341.ILI9341(
    spi,
    rotation=90,
    cs=cs_pin,
    dc=dc_pin,
    rst=reset_pin,
    baudrate=32000000,
)

if tft.rotation % 180 == 90:
    SCREEN_W, SCREEN_H = tft.height, tft.width
else:
    SCREEN_W, SCREEN_H = tft.width, tft.height

touch_wake = Button(17, pull_up=False, bounce_time=0.08, pin_factory=pin_factory)
touch_mute = Button(27, pull_up=False, bounce_time=0.08, pin_factory=pin_factory)
vibration = Button(22, pull_up=False, bounce_time=0.2, pin_factory=pin_factory)

relay_1 = OutputDevice(13, active_high=False, initial_value=False, pin_factory=pin_factory)
relay_2 = OutputDevice(6, active_high=False, initial_value=False, pin_factory=pin_factory)

VOICE_MODEL = Path("/home/edgar/asistente_ia/es_MX-claude-high.onnx")
PIPER_PYTHON = "/home/edgar/asistente_ia/.venv/bin/python"

BG_COLOR = (6, 10, 18)

# Parametros por estado: color RGB, ancho, alto, radio, inclinacion de ceja, sonrisa inferior
STATES = {
    "reposo":     {"color": (72, 196, 255), "w": 78, "h": 98,  "r": 26, "brow": 0,   "happy": 0},
    "escuchando": {"color": (68, 240, 165), "w": 86, "h": 114, "r": 32, "brow": -8,  "happy": 8},
    "pensando":   {"color": (255, 198, 66), "w": 74, "h": 76,  "r": 22, "brow": 10,  "happy": 0},
    "hablando":   {"color": (90, 232, 255), "w": 82, "h": 96,  "r": 28, "brow": -4,  "happy": 12},
    "sorpresa":   {"color": (255, 130, 60), "w": 92, "h": 122, "r": 42, "brow": -16, "happy": 0},
    "silenciado": {"color": (235, 88, 82),  "w": 78, "h": 18,  "r": 9,  "brow": 6,   "happy": 0},
}


class EyeAnimator:
    def __init__(self):
        self.state = "reposo"
        self.lock = threading.Lock()
        self.running = True
        self.cur = {"w": 78.0, "h": 98.0, "r": 26.0, "brow": 0.0, "happy": 0.0}
        self.gaze_x = 0.0
        self.gaze_y = 0.0
        self.target_gx = 0.0
        self.target_gy = 0.0
        self.next_blink = time.monotonic() + random.uniform(2.5, 5.0)
        self.next_gaze = time.monotonic() + random.uniform(1.5, 3.5)

    def set_state(self, new_state):
        if new_state in STATES:
            with self.lock:
                self.state = new_state

    def _lerp(self, a, b, t):
        return a + (b - a) * t

    def render_frame(self, now):
        with self.lock:
            st_name = self.state
        cfg = STATES[st_name]

        # Suavizado de forma
        for k in self.cur:
            self.cur[k] = self._lerp(self.cur[k], cfg[k], 0.28)

        # Movimiento de mirada natural
        if st_name == "pensando":
            self.target_gx = math.sin(now * 3.2) * 18
            self.target_gy = -10 + math.cos(now * 1.6) * 4
        elif now >= self.next_gaze and st_name == "reposo":
            self.target_gx = random.uniform(-14, 14)
            self.target_gy = random.uniform(-8, 8)
            self.next_gaze = now + random.uniform(2.0, 4.5)
        elif st_name in ("escuchando", "hablando", "sorpresa"):
            self.target_gx = 0.0
            self.target_gy = -2.0

        self.gaze_x = self._lerp(self.gaze_x, self.target_gx, 0.22)
        self.gaze_y = self._lerp(self.gaze_y, self.target_gy, 0.22)

        # Parpadeo organico
        blink_scale = 1.0
        if st_name not in ("silenciado", "sorpresa"):
            if now >= self.next_blink:
                dt = now - self.next_blink
                if dt < 0.09:
                    blink_scale = max(0.08, 1.0 - (dt / 0.09))
                elif dt < 0.18:
                    blink_scale = max(0.08, (dt - 0.09) / 0.09)
                else:
                    self.next_blink = now + random.uniform(2.6, 5.5)

        # Pulso de voz al hablar
        talk_pulse = 1.0 + 0.10 * math.sin(now * 14.0) if st_name == "hablando" else 1.0

        w = int(self.cur["w"])
        h = max(10, int(self.cur["h"] * blink_scale * talk_pulse))
        r = min(int(self.cur["r"]), h // 2, w // 2)
        color = cfg["color"]
        brow = int(self.cur["brow"])
        happy = int(self.cur["happy"])

        img = Image.new("RGB", (SCREEN_W, SCREEN_H), BG_COLOR)
        draw = ImageDraw.Draw(img)

        centers = [SCREEN_W // 2 - 68, SCREEN_W // 2 + 68]
        cy = SCREEN_H // 2 - 4 + int(self.gaze_y)

        for idx, base_cx in enumerate(centers):
            cx = base_cx + int(self.gaze_x)
            x0, y0 = cx - w // 2, cy - h // 2
            x1, y1 = cx + w // 2, cy + h // 2

            draw.rounded_rectangle((x0, y0, x1, y1), radius=r, fill=color)

            # Brillo especular cuando el ojo esta suficientemente abierto
            if h > 34:
                gx = x0 + int(w * 0.24)
                gy = y0 + int(h * 0.20)
                draw.ellipse((gx, gy, gx + 14, gy + 14), fill=(235, 250, 255))
                draw.ellipse((gx + 14, gy + 16, gx + 20, gy + 22), fill=(195, 235, 255))

            # Parpado inclinado para expresion
            if brow > 0 and h > 28:
                sign = 1 if idx == 0 else -1
                if sign == 1:
                    poly = [(x0 - 2, y0 - 2), (x1 + 2, y0 - 2), (x1 + 2, y0 + brow * 2)]
                else:
                    poly = [(x0 - 2, y0 - 2), (x1 + 2, y0 - 2), (x0 - 2, y0 + brow * 2)]
                draw.polygon(poly, fill=BG_COLOR)

            # Curva inferior de ojo alegre
            if happy > 0 and h > 36:
                draw.ellipse((x0 - 6, y1 - happy, x1 + 6, y1 + happy + 26), fill=BG_COLOR)

        # Barra de onda de voz en la parte inferior cuando habla o escucha
        if st_name in ("hablando", "escuchando"):
            bars = 9
            gap = 12
            start_x = SCREEN_W // 2 - ((bars - 1) * gap) // 2
            base_y = SCREEN_H - 26
            for i in range(bars):
                amp = 4 + int(abs(math.sin(now * 9.0 + i * 0.7)) * (13 if st_name == "hablando" else 7))
                bx = start_x + i * gap
                draw.rounded_rectangle((bx - 3, base_y - amp, bx + 3, base_y + amp), radius=3, fill=color)

        tft.image(img)

    def run(self):
        while self.running:
            t0 = time.monotonic()
            self.render_frame(t0)
            elapsed = time.monotonic() - t0
            time.sleep(max(0.01, 0.04 - elapsed))


animator = EyeAnimator()
speech_lock = threading.Lock()
surprise_timer = None
muted = False


def hablar(texto, estado_final="reposo"):
    def _worker():
        if muted:
            return
        if not VOICE_MODEL.exists():
            print(f"Modelo de voz no encontrado en {VOICE_MODEL}")
            return
        with speech_lock:
            if muted:
                return
            animator.set_state("hablando")
            wav_path = None
            try:
                with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tmp:
                    wav_path = Path(tmp.name)
                subprocess.run(
                    [PIPER_PYTHON, "-m", "piper", "-m", str(VOICE_MODEL), "-f", str(wav_path), texto],
                    check=True,
                )
                subprocess.run(["aplay", "-q", str(wav_path)], check=True)
            except Exception as err:
                print(f"Error de voz: {err}")
            finally:
                if wav_path and wav_path.exists():
                    wav_path.unlink()
                if not muted:
                    animator.set_state(estado_final)

    threading.Thread(target=_worker, daemon=True).start()


def on_wake():
    global muted
    muted = False
    relay_1.toggle()
    animator.set_state("escuchando")
    print("Wake activado")
    hablar("Hola Edgar, te escucho.")


def on_mute():
    global muted
    muted = not muted
    animator.set_state("silenciado" if muted else "reposo")
    print("Microfono silenciado" if muted else "Microfono activo")


def on_vibration():
    global surprise_timer
    print("Vibracion detectada")
    if muted:
        return
    animator.set_state("sorpresa")
    if surprise_timer is not None:
        surprise_timer.cancel()
    surprise_timer = threading.Timer(2.5, lambda: None if muted else animator.set_state("reposo"))
    surprise_timer.daemon = True
    surprise_timer.start()


touch_wake.when_pressed = on_wake
touch_mute.when_pressed = on_mute
vibration.when_pressed = on_vibration

print("Ojos animados y voz listos. Toca GPIO 17 para hablar. Ctrl+C para salir.")
hablar("Hola Edgar, sistema listo.")
try:
    animator.run()
except KeyboardInterrupt:
    pass
finally:
    animator.running = False
    if surprise_timer is not None:
        surprise_timer.cancel()
    relay_1.off()
    relay_2.off()
    for dev in (touch_wake, touch_mute, vibration, relay_1, relay_2):
        dev.close()
    pin_factory.close()