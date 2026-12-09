"""실제 실행 출력(텍스트)을 그림 파일로 옮긴다. 제출용 캡처 보조 도구: 화면 캡처를 대신하는 것이 아니라, 같은 명령·같은 슬랙 스레드를
다시 캡처하기 전에 쓰는 재현본이다. 모든 그림 아래에 '실제 출력을 그림으로 옮김'이라고 적는다.

사용:  PYTHONPATH=<pillow 설치 경로> python scripts/render_capture.py terminal 입력.txt 출력.png "제목"
       PYTHONPATH=… python scripts/render_capture.py slack 스레드.json 출력.png "제목"
Pillow는 requirements.txt에 넣지 않았다(제출 캡처를 만들 때만 필요: pip install pillow).
폰트: 맑은 고딕(본문)·굴림체(터미널)·Segoe UI Symbol(이모지 대체)을 찾아 쓴다.
"""
import html
import json
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

FONT_DIRS = [Path.home() / ".local/share/fonts", Path("/mnt/c/Windows/Fonts"), Path("/usr/share/fonts/truetype")]
EMOJI = {":hourglass_flowing_sand:": "⏳", ":alarm_clock:": "⏰", ":books:": "📚", ":wrench:": "🔧", ":double_vertical_bar:": "⏸", ":bell:": "🔔", ":point_right:": "👉",
         ":white_check_mark:": "✅", ":negative_squared_cross_mark:": "❎"}
SYMBOL_RANGES = ((0x2190, 0x2BFF), (0x1F000, 0x1FFFF), (0x2600, 0x27BF))      # 화살표·기호·이모지는 기호 폰트로
KST = timezone(timedelta(hours=9))
NOTE = "※ 실제 실행 출력(2026-12-10)을 그림으로 옮긴 것입니다. 화면 캡처본으로 교체할 수 있습니다."


def find_font(*names: str) -> str:
    for d in FONT_DIRS:
        for n in names:
            for p in (d / n, *d.glob(f"**/{n}")):
                if p.exists():
                    return str(p)
    raise SystemExit("폰트를 찾지 못했습니다: " + ", ".join(names))


class Fonts:
    def __init__(self, size: int, mono: bool = False):
        main = find_font("NGULIM.TTF", "gulim.ttc") if mono else find_font("malgun.ttf")
        self.regular = ImageFont.truetype(main, size)
        self.bold = ImageFont.truetype(find_font("malgunbd.ttf") if not mono else main, size)
        self.symbol = ImageFont.truetype(find_font("seguisym.ttf"), size)

    def pick(self, ch: str, bold: bool = False):
        o = ord(ch)
        if any(a <= o <= b for a, b in SYMBOL_RANGES) and ch not in "→":
            return self.symbol
        return self.bold if bold else self.regular


def draw_runs(draw, x, y, runs, fonts, default_color):
    """runs = [(text, bold, color|None)]. 글자마다 폰트를 골라 그린다. 다 그린 뒤의 x를 돌려준다."""
    for text, bold, color in runs:
        for ch in text:
            f = fonts.pick(ch, bold)
            draw.text((x, y), ch, font=f, fill=color or default_color)
            x += f.getlength(ch)
    return x


def run_width(runs, fonts) -> float:
    return sum(fonts.pick(ch, b).getlength(ch) for t, b, _ in runs for ch in t)


def wrap_runs(runs, fonts, max_w):
    """글자 단위로 줄바꿈한다(한글은 낱말 중간 줄바꿈이 자연스럽다)."""
    lines, cur, w = [], [], 0.0
    for text, bold, color in runs:
        for ch in text:
            cw = fonts.pick(ch, bold).getlength(ch)
            if w + cw > max_w and cur:
                lines.append(cur)
                cur, w = [], 0.0
            cur.append((ch, bold, color))
            w += cw
    lines.append(cur)
    merged = []
    for ln in lines:                               # 같은 속성의 글자를 다시 묶는다
        out = []
        for ch, b, c in ln:
            if out and out[-1][1] == b and out[-1][2] == c:
                out[-1] = (out[-1][0] + ch, b, c)
            else:
                out.append((ch, b, c))
        merged.append(out)
    return merged


def canvas(width, height, bg):
    img = Image.new("RGB", (width, height), bg)
    return img, ImageDraw.Draw(img)


# ---------------------------------------------------------------- 터미널
def render_terminal(text: str, out: str, title: str, width_px: int = 1180):
    text = text.replace("🧪", "[시험]")                     # 폰트에 없는 글리프
    fonts = Fonts(17, mono=True)
    lh, pad = 26, 22
    body = []
    for raw in text.splitlines():
        if raw.startswith("질문>"):
            prompt, _, q = raw.partition(">")
            runs = [(prompt + "> ", True, "#7ee787"), (q.strip(), True, "#ffffff")]
        elif raw.startswith(("경로:", "MCP 도구:")):
            runs = [(raw, False, "#79c0ff")]
        elif raw.startswith(("🔧", "_📚")) or "📚" in raw:
            runs = [(raw.strip("_"), False, "#f2cc60")]
        else:
            runs = [(raw.replace("*", ""), False, None)]
        body += wrap_runs(runs, fonts, width_px - 2 * pad)
    height = pad * 2 + lh * (len(body) + 3)
    img, d = canvas(width_px, height, "#1e1e1e")
    d.rectangle([0, 0, width_px, 34], fill="#323232")
    d.text((pad, 7), title, font=fonts.bold, fill="#cccccc")
    y = 34 + pad
    for runs in body:
        draw_runs(d, pad, y, runs, fonts, "#d4d4d4")
        y += lh
    d.text((pad, height - 28), NOTE, font=fonts.regular, fill="#8b949e")
    img.save(out)


# ---------------------------------------------------------------- 슬랙
def parse_mrkdwn(line: str, bold: bool = False, color: str | None = None):
    """슬랙 mrkdwn 한 줄 → runs. *굵게*, _기울임_, <url|글자>, :이모지:를 처리한다(굵게 안의 링크도 해석)."""
    for k, v in EMOJI.items():
        line = line.replace(k, v)
    line = html.unescape(line)                       # 슬랙이 &gt; &lt; &amp; 로 내보낸 글자
    runs, i = [], 0
    tok = re.compile(r"`([^`]+)`|\*([^*]+)\*|(?<!\w)_([^_]+)_(?!\w)|<([^|>]+)\|([^>]+)>")
    for m in tok.finditer(line):
        if m.start() > i:
            runs.append((line[i:m.start()], bold, color))
        if m.group(1) is not None:                       # `코드`는 안쪽을 해석하지 않는다(days_left의 밑줄이 기울임으로 읽히지 않게)
            runs.append((m.group(1), bold, "#c9542b"))
        elif m.group(2) is not None:
            runs += parse_mrkdwn(m.group(2), True, color)
        elif m.group(3) is not None:
            runs += parse_mrkdwn(m.group(3), bold, "#616061")
        else:
            runs.append((m.group(5), bold, "#1264a3"))
        i = m.end()
    if i < len(line):
        runs.append((line[i:], bold, color))
    return runs or [("", False, None)]


def ts_label(ts: str) -> str:
    return datetime.fromtimestamp(float(ts), KST).strftime("%H:%M")


def render_slack(spec: dict, out: str, title: str, width_px: int = 1000):
    fonts = Fonts(17)
    small = Fonts(14)
    pad, lh, gap = 24, 25, 16
    blocks = []                                             # (헤더 runs, 본문 줄 목록, 구분선 여부)
    for th in spec["threads"]:
        label = th.get("label", "")
        for k, v in EMOJI.items():
            label = label.replace(k, v)
        blocks.append(("thread", label))
        for m in th["messages"]:
            lines = []
            for raw in m["text"].splitlines():
                lines += wrap_runs(parse_mrkdwn(raw), fonts, width_px - 2 * pad - 52)
            blocks.append(("msg", m, lines))
    height = 70 + pad
    for b in blocks:
        height += (34 if b[0] == "thread" else 28 + lh * len(b[2]) + gap)
    height += 46
    img, d = canvas(width_px, height, "#ffffff")
    d.rectangle([0, 0, width_px, 48], fill="#4a154b")
    d.text((pad, 11), title, font=fonts.bold, fill="#ffffff")
    y = 64
    for b in blocks:
        if b[0] == "thread":
            d.line([pad, y + 14, width_px - pad, y + 14], fill="#dddddd")
            draw_runs(d, pad, y + 16, [(b[1], False, None)], small, "#868686")
            y += 34
            continue
        m, lines = b[1], b[2]
        bot = m["who"].endswith("Bot")
        d.rounded_rectangle([pad, y + 2, pad + 38, y + 40], radius=6, fill="#2eb67d" if bot else "#e8912d")
        d.text((pad + 10, y + 8), "봇" if bot else "나", font=fonts.bold, fill="#ffffff")
        x = draw_runs(d, pad + 52, y, [(m["who"], True, None)], fonts, "#1d1c1d")
        if bot:
            d.rounded_rectangle([x + 8, y + 3, x + 50, y + 23], radius=3, fill="#e8e8e8")
            d.text((x + 15, y + 5), "앱", font=small.regular, fill="#616061")
            x += 52
        d.text((x + 10, y + 4), m["time"], font=small.regular, fill="#868686")
        y += 28
        for runs in lines:
            draw_runs(d, pad + 52, y, runs, fonts, "#1d1c1d")
            y += lh
        y += gap
    d.text((pad, height - 34), NOTE, font=small.regular, fill="#868686")
    img.save(out)


def main(argv):
    if len(argv) != 5 or argv[1] not in ("terminal", "slack"):
        raise SystemExit(__doc__)
    _, mode, src, out, title = argv
    if mode == "terminal":
        render_terminal(Path(src).read_text(encoding="utf-8"), out, title)
    else:
        render_slack(json.loads(Path(src).read_text(encoding="utf-8")), out, title)
    print("저장:", out)


if __name__ == "__main__":
    main(sys.argv)
