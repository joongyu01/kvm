"""DIY KVM 뷰어: HDMI 캡처(UVC) 화면 표시 + CH9329 시리얼로 서버에 키보드·마우스 입력.

실행:  python kvm_viewer.py --port COM5            (USB Video 자동 선택, 115200bps)
       python kvm_viewer.py --port COM5 --hangul-key lang1
       python kvm_viewer.py --selftest              (하드웨어 없이 변환 로직 검사)
필요:  pip install opencv-python pyserial pillow cv2-enumerate-cameras    (tkinter는 파이썬 기본 포함)

CH9329 프레임(WCH 프로토콜 V1.0, 공개 구현 4개로 교차 확인):
  57 AB | ADDR(00) | CMD | LEN | DATA | SUM(앞 모든 바이트 합의 하위 8비트)
  0x02 키보드  LEN 8: 수식키 비트맵, 00, 키코드 6개
  0x04 절대마우스 LEN 7: 02, 버튼(bit0 L, bit1 R, bit2 M), X(LE 2B), Y(LE 2B), 휠(int8)
       X = 4096 * x / 화면폭  (0~4095)
  응답: CMD|0x80 성공, CMD|0xC0 실패(상태 E1~E6)
"""
import argparse
import os
import threading
import time

# ---------- CH9329 프레임 ----------

def frame(cmd, data=b""):
    f = bytes([0x57, 0xAB, 0x00, cmd, len(data)]) + bytes(data)
    return f + bytes([sum(f) & 0xFF])


def kb_frame(mod, keys=()):
    keys = list(keys)[:6]
    return frame(0x02, bytes([mod, 0] + keys + [0] * (6 - len(keys))))


def abs_frame(x, y, buttons=0, wheel=0):
    """x, y: 0.0~1.0 비율."""
    X = min(4095, max(0, int(x * 4096)))
    Y = min(4095, max(0, int(y * 4096)))
    return frame(0x04, bytes([0x02, buttons, X & 0xFF, X >> 8, Y & 0xFF, Y >> 8, wheel & 0xFF]))


# ---------- 키 매핑 ----------

MOD = {"Control_L": 0x01, "Shift_L": 0x02, "Alt_L": 0x04, "Win_L": 0x08,
       "Control_R": 0x10, "Shift_R": 0x20, "Alt_R": 0x40, "Win_R": 0x80}

# Windows 가상키(VK) → HID 사용 코드
VK = {0x0D: 0x28, 0x1B: 0x29, 0x08: 0x2A, 0x09: 0x2B, 0x20: 0x2C,
      0xBD: 0x2D, 0xBB: 0x2E, 0xDB: 0x2F, 0xDD: 0x30, 0xDC: 0x31, 0xBA: 0x33,
      0xDE: 0x34, 0xC0: 0x35, 0xBC: 0x36, 0xBE: 0x37, 0xBF: 0x38, 0x14: 0x39,
      0x2C: 0x46, 0x91: 0x47, 0x13: 0x48, 0x2D: 0x49, 0x24: 0x4A, 0x21: 0x4B,
      0x2E: 0x4C, 0x23: 0x4D, 0x22: 0x4E, 0x27: 0x4F, 0x25: 0x50, 0x28: 0x51,
      0x26: 0x52, 0x90: 0x53, 0x6F: 0x54, 0x6A: 0x55, 0x6D: 0x56, 0x6B: 0x57,
      0x60: 0x62, 0x6E: 0x63, 0x5D: 0x65, 0x15: 0x90, 0x19: 0x91}
VK.update({0x41 + i: 0x04 + i for i in range(26)})            # A~Z
VK.update({0x31 + i: 0x1E + i for i in range(9)}); VK[0x30] = 0x27  # 1~9, 0
VK.update({0x70 + i: 0x3A + i for i in range(12)})            # F1~F12
VK.update({0x61 + i: 0x59 + i for i in range(9)})             # 숫자패드 1~9

# 문자 → (HID, shift 여부), US 배열
CHAR = {" ": (0x2C, 0), "\n": (0x28, 0), "\t": (0x2B, 0)}
for i, c in enumerate("abcdefghijklmnopqrstuvwxyz"):
    CHAR[c] = (0x04 + i, 0); CHAR[c.upper()] = (0x04 + i, 1)
for i, (c, s) in enumerate(zip("1234567890", "!@#$%^&*()")):
    CHAR[c] = (0x1E + i, 0); CHAR[s] = (0x1E + i, 1)
for code, c, s in [(0x2D, "-", "_"), (0x2E, "=", "+"), (0x2F, "[", "{"), (0x30, "]", "}"),
                   (0x31, "\\", "|"), (0x33, ";", ":"), (0x34, "'", '"'), (0x35, "`", "~"),
                   (0x36, ",", "<"), (0x37, ".", ">"), (0x38, "/", "?")]:
    CHAR[c] = (code, 0); CHAR[s] = (code, 1)

# ---------- 한글 → 두벌식 키 ----------

CHO = "r R s e E f a q Q t T d w W c z x v g".split()
JUNG = "k o i O j p u P h hk ho hl y n nj np nl b m ml l".split()
JONG = [""] + "r R rt s sw sg e f fr fa fq ft fx fv fg a q qt t T d w c z x v g".split()
# 낱자모(ㄱ~ㅣ, U+3131~U+3163)
JAMO = dict(zip("ㄱㄲㄳㄴㄵㄶㄷㄸㄹㄺㄻㄼㄽㄾㄿㅀㅁㅂㅃㅄㅅㅆㅇㅈㅉㅊㅋㅌㅍㅎ",
                "r R rt s sw sg e E f fr fa fq ft fx fv fg a q Q qt t T d w W c z x v g".split()))
JAMO.update(zip("ㅏㅐㅑㅒㅓㅔㅕㅖㅗㅘㅙㅚㅛㅜㅝㅞㅟㅠㅡㅢㅣ", JUNG))


def hangul_keys(ch):
    """한글 한 글자 → 두벌식 영문 키 문자열. 한글이 아니면 None."""
    o = ord(ch) - 0xAC00
    if 0 <= o < 11172:
        return CHO[o // 588] + JUNG[o % 588 // 28] + JONG[o % 28]
    return JAMO.get(ch)


def plan(text):
    """텍스트 → [(HID, shift)] 목록. 'TOGGLE'은 한/영 전환. 서버가 영문 상태에서 시작한다고 가정.
    한글 모드에서도 숫자·기호·공백은 그대로 들어가므로 영문 글자를 만날 때만 되돌린다."""
    out, han, skipped = [], False, 0
    for ch in text.replace("\r\n", "\n"):
        keys = hangul_keys(ch)
        if keys:
            if not han:
                out.append("TOGGLE"); han = True
            out += [CHAR[k] for k in keys]
        elif ch in CHAR:
            if han and ch.isalpha():
                out.append("TOGGLE"); han = False
            out.append(CHAR[ch])
        else:
            skipped += 1
    if han:
        out.append("TOGGLE")
    return out, skipped


def letterbox(lw, lh, iw, ih):
    """창(lw×lh)에 영상(iw×ih)을 비율 유지로 넣을 때 (x, y, w, h)."""
    s = min(lw / iw, lh / ih)
    w, h = max(int(iw * s), 1), max(int(ih * s), 1)
    return (lw - w) // 2, (lh - h) // 2, w, h


class Keys:
    """눌린 키 상태 → CH9329 키보드 리포트. down/up은 리포트가 바뀌었으면 True."""
    def __init__(self):
        self.mod, self.keys = 0, []

    def down(self, keysym, keycode):
        if keysym in MOD:
            self.mod |= MOD[keysym]
            return True
        code = VK.get(keycode)
        if code is None or code in self.keys:  # 자동반복은 서버가 직접 처리
            return False
        self.keys = (self.keys + [code])[-6:]  # 7번째 키부터는 가장 오래된 키를 뺀다
        return True

    def up(self, keysym, keycode):
        if keysym in MOD:
            self.mod &= ~MOD[keysym]
            return True
        if VK.get(keycode) in self.keys:
            self.keys.remove(VK[keycode])
            return True
        return False

    def clear(self):
        self.mod, self.keys = 0, []

    def frame(self):
        return kb_frame(self.mod, self.keys)


def describe(f):
    """프레임 → 사람이 읽는 한 줄 (--log, 시험용)."""
    cmd, d = f[3], f[5:-1]
    if cmd == 0x02:
        return f"KB mod={d[0]:02X} keys={' '.join(f'{k:02X}' for k in d[2:] if k) or '-'}"
    if cmd == 0x04:
        return f"MS btn={d[1]} x={d[2] | d[3] << 8} y={d[4] | d[5] << 8} wheel={d[6] - 256 if d[6] > 127 else d[6]}"
    return f.hex(" ")


# ---------- 시리얼 ----------

class CH9329:
    def __init__(self, port, baud, delay, hangul_key, log=False, ser=None):
        if ser is None:
            import serial
            from serial.tools import list_ports
            # 이 USB-TTL(0843:5740)은 꽂을 때마다 실제 속도가 요청의 1배 또는 2배로 바뀜(2026-12-02 2배, 12-03 1배).
            # 그래서 요청 속도와 그 절반을 둘 다 열어 보고 CH9329가 응답하는 쪽을 쓴다
            odd = any(p.device == port and (p.vid, p.pid) == (0x0843, 0x5740) for p in list_ports.comports())
            for b in ([baud, baud // 2] if odd else [baud]):
                ser = serial.serial_for_url(port, b, timeout=0.5)  # COM5 또는 loop:// (장치 없이 시험)
                ser.reset_input_buffer(); ser.write(frame(0x01)); r = ser.read(14)
                if len(r) == 14 and r[3] == 0x81:
                    break
                ser.close()
            else:
                ser = serial.serial_for_url(port, baud, timeout=0.5)
        self.ser, self.log = ser, log
        self.lock = threading.Lock()
        self.delay = delay
        self.toggle = {"ralt": (0x40, 0), "lang1": (0, 0x90), "shift-space": (0x02, 0x2C)}[hangul_key]

    def send(self, f):
        with self.lock:
            self.ser.reset_input_buffer()  # shortcut: 응답(ACK)은 읽지 않고 버림, 키 누락이 생기면 응답 대기로 바꾼다
            self.ser.write(f)
        if self.log:
            print(describe(f), flush=True)

    def info(self):
        """CMD_GET_INFO 응답 → 상태 문자열."""
        with self.lock:
            self.ser.reset_input_buffer()
            self.ser.write(frame(0x01))
            r = self.ser.read(14)
        if len(r) < 14 or r[3] != 0x81 or sum(r[:-1]) & 0xFF != r[-1]:
            return "CH9329 응답 없음(배선·보드레이트 확인)"
        return f"CH9329 V{r[5]:02X} 서버USB {'연결' if r[6] else '미연결'}"

    def tap(self, mod, code):
        if mod and code:  # 원격 데스크톱(RDP)은 수식키를 먼저 따로 눌러야 Shift 등을 인식함
            self.send(kb_frame(mod))
            time.sleep(self.delay)
        self.send(kb_frame(mod, [code] if code else []))
        time.sleep(self.delay)
        self.send(kb_frame(0))
        time.sleep(self.delay)

    def type_text(self, text, stop=lambda: False):
        steps, skipped = plan(text)
        for s in steps:
            if stop():
                break
            if s == "TOGGLE":
                self.tap(*self.toggle)
                time.sleep(0.15)  # IME 전환 여유(0.05는 원격에서 전환 직후 공백, 괄호가 빠짐, 2026-12-02)
            else:
                self.tap(0x02 if s[1] else 0, s[0])
        self.send(kb_frame(0))
        return skipped


# ---------- 뷰어 ----------

def cameras():
    import cv2
    from cv2_enumerate_cameras import enumerate_cameras
    return enumerate_cameras(cv2.CAP_DSHOW)


def select_capture(index=None):
    # Device indices change after a reboot or hotplug. A legacy index may
    # narrow the matches, but must never override the device identity.
    name = os.environ.get("KVM_CAM_NAME", "USB Video").strip()
    if not name:
        raise SystemExit("Empty KVM_CAM_NAME")
    matches = [d for d in cameras() if d.name == name and
               (name != "USB Video" or (d.vid, d.pid) == (0x345F, 0x2109)) and
               (index is None or str(d.index) == str(index))]
    if len(matches) != 1:
        raise SystemExit(f"Expected one {name!r} capture, got {len(matches)}. "
                         "Check KVM_CAM_NAME and KVM_CAM with python kvm_cli.py cameras")
    return matches[0]


def open_capture(width, height, sharp=False, index=None):
    import cv2
    device = select_capture(index)
    # Use the same backend for enumeration and capture. Set FOURCC at open.
    cap = cv2.VideoCapture(device.index, cv2.CAP_DSHOW, [
        cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*("YUY2" if sharp else "MJPG")),
        cv2.CAP_PROP_FRAME_WIDTH, width, cv2.CAP_PROP_FRAME_HEIGHT, height])
    try:
        if not cap.isOpened():
            raise SystemExit(f"Cannot open {device}")
        # Reject a device change during open before reading any frame.
        current = select_capture(index)
        if (current.index, current.path) != (device.index, device.path):
            raise SystemExit("Capture device changed during open")
        return cap
    except BaseException:
        cap.release()
        raise


def run(args):
    import tkinter as tk
    import cv2
    from PIL import Image, ImageTk

    cap = open_capture(args.width, args.height, args.sharp, args.cam)
    cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
    kvm = CH9329(args.port, args.baud, args.delay, args.hangul_key, args.log) if args.port else None
    latest = [None]
    alive = [True]

    def grab():
        while alive[0]:
            ok, img = cap.read()
            if ok:
                latest[0] = img
            else:
                time.sleep(0.1)
    threading.Thread(target=grab, daemon=True).start()

    root = tk.Tk()
    root.title("KVM 뷰어")
    root.state("zoomed")  # 최대화: 화면을 덜 줄여야 글자가 선명
    bar = tk.Frame(root)
    bar.pack(side="top", fill="x")
    view = tk.Label(root, bg="black", cursor="crosshair", takefocus=1)
    view.pack(fill="both", expand=True)
    status = tk.StringVar(value=kvm.info() if kvm else "보기 전용(--port 없음)")
    keys = Keys()
    st = {"btn": 0, "box": (0, 0, 1, 1), "last": 0.0, "pending": None, "stop": False}

    def to_ratio(e):
        ox, oy, w, h = st["box"]
        return (e.x - ox) / w, (e.y - oy) / h

    # 화면
    def refresh():
        img = latest[0]
        if img is not None:
            lw, lh = max(view.winfo_width(), 1), max(view.winfo_height(), 1)
            ih, iw = img.shape[:2]
            st["box"] = letterbox(lw, lh, iw, ih)
            w, h = st["box"][2:]
            photo = ImageTk.PhotoImage(Image.fromarray(cv2.cvtColor(img if (w, h) == (iw, ih) else cv2.resize(img, (w, h), interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2RGB)))
            view.configure(image=photo)
            view.image = photo
        root.after(16, refresh)  # 60fps 캡처에 맞춤

    # 마우스
    def mouse(e, wheel=0):
        if e is not None:
            st["pos"] = to_ratio(e)
        if kvm and "pos" in st:
            x, y = st["pos"]
            kvm.send(abs_frame(x / args.xscale, y / args.yscale, st["btn"], wheel))
            st["last"] = time.monotonic()

    def motion(e):
        # 9600bps에서 프레임 1개가 약 12.5ms라 이동은 20ms 간격으로 묶어서 보낸다
        if time.monotonic() - st["last"] >= 0.02:
            mouse(e)
        else:
            if st["pending"] is None:
                st["pending"] = root.after(20, flush)
            st["ev"] = e

    def flush():
        st["pending"] = None
        mouse(st["ev"])

    def press(bit):
        def h(e):
            view.focus_set()
            st["btn"] |= bit; mouse(e)
        return h

    def release(bit):
        def h(e):
            st["btn"] &= ~bit; mouse(e)
        return h

    for n, bit in ((1, 1), (2, 4), (3, 2)):
        view.bind(f"<ButtonPress-{n}>", press(bit))
        view.bind(f"<ButtonRelease-{n}>", release(bit))
    view.bind("<Motion>", motion)
    # 휠 이벤트 좌표는 믿지 않고 마지막 커서 위치를 쓴다
    view.bind("<MouseWheel>", lambda e: mouse(None, max(-127, min(127, e.delta // 120))))

    # 키보드
    def kb_send():
        if kvm:
            kvm.send(keys.frame())

    def key_down(e):
        if keys.down(e.keysym, e.keycode):
            kb_send()
        elif e.keycode not in VK and e.char and e.char.isprintable() and kvm:
            kvm.type_text(e.char)  # 유니코드 직접 입력(VK_PACKET, 예: computer use가 친 한글)
        return "break"

    def key_up(e):
        if keys.up(e.keysym, e.keycode):
            kb_send()
        return "break"

    def release_all(e=None):
        keys.clear()
        kb_send()

    root.bind("<KeyPress>", key_down)
    root.bind("<KeyRelease>", key_up)
    root.bind("<FocusOut>", release_all)  # 창을 벗어날 때 눌린 키가 서버에 남지 않게

    # 툴바: 노트북 OS가 가로채는 조합키와 붙여넣기
    def combo(mod, code=0):
        def h():
            if kvm:
                kvm.tap(mod, code)
            view.focus_set()
        return h

    def paste():
        try:
            text = root.clipboard_get()
        except tk.TclError:
            return
        st["stop"] = False
        status.set(f"입력 중… {len(text)}자")

        def work():
            skipped = kvm.type_text(text, lambda: st["stop"])
            msg = (f"입력 끝 {len(text)}자" + (f", 변환 못 한 글자 {skipped}개 건너뜀" if skipped else ""))
            root.after(0, status.set, msg)
        if kvm:
            threading.Thread(target=work, daemon=True).start()
        view.focus_set()

    def stop():
        st["stop"] = True
        view.focus_set()

    for label, cmd in [("Ctrl+Alt+Del", combo(0x05, 0x4C)), ("Win", combo(0x08)), ("Alt+Tab", combo(0x04, 0x2B)),
                       ("한/영", combo(*kvm.toggle) if kvm else None), ("클립보드 입력", paste), ("입력 중지", stop)]:
        tk.Button(bar, text=label, command=cmd, takefocus=0).pack(side="left")
    tk.Label(bar, textvariable=status).pack(side="left", padx=8)

    def close():
        alive[0] = False
        if kvm:
            release_all()
        cap.release()
        root.destroy()
    root.protocol("WM_DELETE_WINDOW", close)
    view.focus_set()
    refresh()
    root.mainloop()


def test_pattern(w, h):
    """캡처 장치가 없을 때 띄우는 격자(100px 간격, 좌표 표시). 창·마우스 변환 시험용."""
    import cv2
    import numpy as np
    img = np.full((h, w, 3), 40, np.uint8)
    for x in range(0, w, 100):
        cv2.line(img, (x, 0), (x, h), (90, 90, 90), 1)
        cv2.putText(img, str(x), (x + 2, 20), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (200, 200, 200), 1)
    for y in range(0, h, 100):
        cv2.line(img, (0, y), (w, y), (90, 90, 90), 1)
        cv2.putText(img, str(y), (2, y + 16), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (200, 200, 200), 1)
    cv2.putText(img, "NO CAPTURE DEVICE - TEST PATTERN", (w // 2 - 300, h // 2),
                cv2.FONT_HERSHEY_SIMPLEX, 1.2, (0, 200, 255), 2)
    return img


class FakeSerial:
    """CH9329 대신 쓰는 가짜 포트: 쓴 프레임을 모으고, reply를 읽기 응답으로 돌려준다."""
    def __init__(self, reply=b""):
        self.sent, self.reply = [], reply

    def reset_input_buffer(self):
        pass

    def write(self, f):
        self.sent.append(bytes(f))

    def read(self, n):
        r, self.reply = self.reply[:n], self.reply[n:]
        return r


def info_reply(connected):
    r = bytes([0x57, 0xAB, 0x00, 0x81, 0x08, 0x30, connected, 0, 0, 0, 0, 0, 0])
    return r + bytes([sum(r) & 0xFF])


def selftest():
    # 'a' 누름: 57 AB 00 02 08 00 00 04 00.. SUM=0x10
    assert kb_frame(0, [0x04]) == bytes.fromhex("57AB000208000004000000000010")
    assert frame(0x01) == bytes.fromhex("57AB00010003")
    assert abs_frame(0.5, 1.0, 1)[5:12] == bytes([0x02, 0x01, 0x00, 0x08, 0xFF, 0x0F, 0x00])
    assert abs_frame(0, 0, wheel=-1)[11] == 0xFF
    assert hangul_keys("안") + hangul_keys("녕") == "dkssud"
    assert hangul_keys("닭") == "ekfr" and hangul_keys("뷁") == "qnpfr" and hangul_keys("ㅘ") == "hk"
    steps, skipped = plan("ls 한글 a1")
    toggles = [i for i, s in enumerate(steps) if s == "TOGGLE"]
    assert toggles == [3, 11] and skipped == 0, steps  # 'ls ' 뒤 전환, 'a' 앞에서 복귀
    assert plan("한1")[0][-1] == "TOGGLE"  # 끝나면 영문으로 복귀
    assert plan("é")[1] == 1
    # 화면 비율: 1280×720 창에 1920×1080 → 꽉 참, 1000×1000 창 → 위아래 여백
    assert letterbox(1280, 720, 1920, 1080) == (0, 0, 1280, 720)
    assert letterbox(1000, 1000, 1920, 1080) == (0, 219, 1000, 562)

    # 키 상태: Ctrl+C, 자동반복 무시, 모르는 키, 떼기, 6키 초과
    k = Keys()
    assert k.down("Control_L", 17) and k.down("c", 0x43)
    assert k.frame() == kb_frame(0x01, [0x06])
    assert not k.down("c", 0x43)
    assert not k.down("??", 0xFF) and not k.up("??", 0xFF)
    assert k.up("c", 0x43) and k.up("Control_L", 17) and k.frame() == kb_frame(0)
    for vk in range(0x41, 0x48):  # A~G 7개
        k.down("x", vk)
    assert k.keys == [0x05, 0x06, 0x07, 0x08, 0x09, 0x0A]
    k.clear()
    assert k.frame() == kb_frame(0)

    # GET_INFO 응답 해석
    def info(reply):
        return CH9329(None, 0, 0, "ralt", ser=FakeSerial(reply)).info()
    assert "서버USB 연결" in info(info_reply(1))
    assert "미연결" in info(info_reply(0))
    assert "응답 없음" in info(info_reply(1)[:-1] + b"\x00")  # 체크섬 틀림
    assert "응답 없음" in info(b"")

    # 타이핑: 'A안' → Shift+A, 한/영(오른쪽 Alt), ㅇ ㅏ ㄴ, 한/영, 끝에 전체 떼기
    fs = FakeSerial()
    CH9329(None, 0, 0, "ralt", ser=fs).type_text("A안")
    sent = [describe(f) for f in fs.sent]
    # Shift+A는 수식키 먼저(RDP 대응), 그다음 키, 해제
    assert sent[:3] == ["KB mod=02 keys=-", "KB mod=02 keys=04", "KB mod=00 keys=-"], sent
    presses = [x for x in sent if x != "KB mod=00 keys=-" and x != "KB mod=02 keys=-"]
    assert presses == ["KB mod=02 keys=04", "KB mod=40 keys=-", "KB mod=00 keys=07", "KB mod=00 keys=0E",
                       "KB mod=00 keys=16", "KB mod=40 keys=-"], presses
    fs = FakeSerial()
    CH9329(None, 0, 0, "lang1", ser=fs).type_text("가")
    assert describe(fs.sent[0]) == "KB mod=00 keys=90"
    fs = FakeSerial()
    CH9329(None, 0, 0, "ralt", ser=fs).type_text("abc", stop=lambda: True)
    assert fs.sent == [kb_frame(0)]  # 중지하면 떼기만 보냄
    assert describe(abs_frame(0.25, 0.5, 2, -3)) == "MS btn=2 x=1024 y=2048 wheel=-3"
    print("selftest OK")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--cam", type=int, default=os.getenv("KVM_CAM"), help="확인한 캡처 장치 번호로 한정")
    p.add_argument("--port", help="CH340G COM 포트 (없으면 보기 전용)")
    p.add_argument("--baud", type=int, default=115200, help="CH9329 보드레이트(기본 115200)")
    p.add_argument("--width", type=int, default=1920)
    p.add_argument("--height", type=int, default=1080)
    p.add_argument("--sharp", action="store_true", help="무압축(YUY2) 캡처: 글자 선명, 대신 느림")
    p.add_argument("--delay", type=float, default=0.015, help="붙여넣기 키 사이 간격(초)")
    p.add_argument("--hangul-key", choices=["ralt", "lang1", "shift-space"], default="ralt",
                   help="서버 한/영 전환 키: 오른쪽 Alt / 한영키(HID 0x90) / Shift+Space")
    # 서버 디스플레이 설정에 따라 절대좌표가 어긋날 때 보정(2026-11-24 회사 PC: 설정 변경 전 X 1.5배)
    p.add_argument("--xscale", type=float, default=1.0, help="서버에서 커서가 x배 더 가면 그 배율(보정)")
    p.add_argument("--yscale", type=float, default=1.0, help="세로 보정 배율")
    p.add_argument("--log", action="store_true", help="보내는 프레임을 콘솔에 출력")
    p.add_argument("--selftest", action="store_true", help="장치 없이 변환 로직 검사")
    a = p.parse_args()
    selftest() if a.selftest else run(a)
