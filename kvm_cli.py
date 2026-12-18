"""KVM one-shot CLI for Claude: commands run in order.
usage: python kvm_cli.py [cmd ...]
  info | ports | cameras | shot PATH | crop PATH X0 Y0 X1 Y1 [SCALE]
  click X Y | dbl X Y | rclick X Y | move X Y | drag X0 Y0 X1 Y1 | wheel N
  key COMBO (ctrl+f, enter, esc, alt+tab, win, f5, ctrl+shift+s ...) | type TEXT | sleep SEC
X Y are pixels on the 1920x1080 capture frame.
env: KVM_PORT (default: auto-detect CH340), KVM_CAM_NAME (default USB Video), KVM_CAM (optional index), KVM_BAUD (default 115200)
"""
import os, sys, time
from pathlib import Path
from uuid import uuid4
sys.path.insert(0, str(Path(__file__).resolve().parent))
from kvm_viewer import CH9329, abs_frame, frame, CHAR, cameras, open_capture

W, H = 1920, 1080
MODS = {"ctrl": 0x01, "shift": 0x02, "alt": 0x04, "win": 0x08}
NAMED = {"enter": 0x28, "esc": 0x29, "backspace": 0x2A, "tab": 0x2B, "space": 0x2C,
         "delete": 0x4C, "home": 0x4A, "end": 0x4D, "pgup": 0x4B, "pgdn": 0x4E,
         "right": 0x4F, "left": 0x50, "down": 0x51, "up": 0x52, "hangul": 0x90}
NAMED.update({f"f{i+1}": 0x3A + i for i in range(12)})


def find_port():
    if os.environ.get("KVM_PORT"):
        return os.environ["KVM_PORT"]
    from serial.tools import list_ports
    ports = [p for p in list_ports.comports() if p.vid]  # USB serial only
    ch = [p for p in ports if p.vid == 0x1A86 or "CH340" in (p.description or "")]
    if len(ch) == 1: return ch[0].device
    if len(ports) == 1: return ports[0].device  # some boards report a generic VID (e.g. 0843:5740)
    raise SystemExit("USB-serial port not found or ambiguous: set KVM_PORT (python kvm_cli.py ports)")


def combo(k, s):
    mod, code = 0, 0
    for p in s.lower().split("+"):
        if p in MODS: mod |= MODS[p]
        elif p in NAMED: code = NAMED[p]
        elif p in CHAR: code = CHAR[p][0]
        else: raise SystemExit(f"unknown key {p}")
    k.tap(mod, code)


def grab():
    cap = open_capture(W, H, index=os.getenv("KVM_CAM"))
    try:
        img = None
        for _ in range(10):  # skip stale buffered frames
            ok, f = cap.read()
            if ok:
                img = f
        if img is None:
            raise SystemExit("capture failed (viewer must be closed)")
        return img
    finally:
        cap.release()


def save_frame(path, img):
    import cv2
    target = Path(path).absolute()
    if os.getenv("KVM_EXACT_PATH") != "1":
        target = target.with_name(f"{target.stem}-{uuid4().hex}{target.suffix}")
    # Use Python file I/O for Windows paths with non-ASCII characters.
    ok, data = cv2.imencode(target.suffix, img)
    if not ok:
        raise SystemExit(f"Cannot encode {target}")
    target.write_bytes(data.tobytes())
    print("saved", target, flush=True)


def main(argv):
    import cv2
    k = None
    def kvm():
        nonlocal k
        if k is None: k = CH9329(find_port(), int(os.environ.get("KVM_BAUD", "115200")), float(os.environ.get("KVM_DELAY", "0.015")), "ralt")
        return k
    i = 0
    while i < len(argv):
        c = argv[i]; i += 1
        if c == "ports":
            from serial.tools import list_ports
            for p in list_ports.comports(): print(p.device, p.description)
        elif c == "cameras":
            for camera in cameras(): print(camera)
        elif c == "info": print(kvm().info())
        elif c == "shot":
            save_frame(argv[i], grab()); i += 1
        elif c == "crop":  # crop + upscale so small text is readable
            path, (x0, y0, x1, y1) = argv[i], map(int, argv[i + 1:i + 5]); i += 5
            s = 2.0
            if i < len(argv) and argv[i].replace(".", "").isdigit(): s = float(argv[i]); i += 1
            save_frame(path, cv2.resize(grab()[y0:y1, x0:x1], None, fx=s, fy=s))
        elif c in ("click", "dbl", "rclick", "move"):
            x, y = int(argv[i]) / W, int(argv[i + 1]) / H; i += 2
            d = kvm(); d.send(abs_frame(x, y)); time.sleep(0.1)
            btn = {"click": 1, "dbl": 1, "rclick": 2, "move": 0}[c]
            for _ in range(2 if c == "dbl" else (1 if btn else 0)):
                d.send(abs_frame(x, y, btn)); time.sleep(0.05)
                d.send(abs_frame(x, y, 0)); time.sleep(0.08)
        elif c == "drag":  # drag X0 Y0 X1 Y1: press left, move in steps, release (scrollbars, splitters)
            x0, y0, x1, y1 = (int(v) for v in argv[i:i + 4]); i += 4
            d = kvm(); d.send(abs_frame(x0 / W, y0 / H)); time.sleep(0.1)
            for t in range(11):
                d.send(abs_frame((x0 + (x1 - x0) * t / 10) / W, (y0 + (y1 - y0) * t / 10) / H, 1)); time.sleep(0.05)
            d.send(abs_frame(x1 / W, y1 / H, 0))
        elif c == "wheel":  # + up, - down
            n = int(argv[i]); i += 1
            kvm().send(frame(0x05, bytes([0x01, 0, 0, 0, n & 0xFF])))
        elif c == "key": combo(kvm(), argv[i]); i += 1
        elif c == "type":
            sk = kvm().type_text(argv[i]); i += 1
            if sk: print("skipped chars:", sk)
        elif c == "sleep": time.sleep(float(argv[i])); i += 1
        else: raise SystemExit(f"unknown cmd {c}")
    if k: k.ser.close()


if __name__ == "__main__":
    main(sys.argv[1:])
