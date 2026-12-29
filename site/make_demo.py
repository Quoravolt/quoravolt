"""Draws public/demo.gif, and demo-tall.gif for phones. The words come from Quoravolt itself; the two windows are drawn.

    pip install -e . pillow
    python site/make_demo.py

Uses the Cascadia Mono and Segoe UI fonts that come with Windows.
"""
from __future__ import annotations

import subprocess
import sys
import tempfile
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from quoravolt import Action, Rules
from quoravolt.approvals import Queue
from quoravolt.gate import Gate
from quoravolt.messenger import request_text

HERE = Path(__file__).parent
FONTS = Path("C:/Windows/Fonts")
W, H, HALF, BAR, S = 1200, 560, 600, 64, 2  # Drawn at twice the size, then reduced.
BLACK, WHITE, GREY, PALE, LINE = "#000000", "#ffffff", "#9a9a9a", "#ececec", "#d8d8d8"
CODE = "4F2A"


def font(name: str, size: int, style: str = "") -> ImageFont.FreeTypeFont:
    made = ImageFont.truetype(str(FONTS / name), size * S)
    if style:
        made.set_variation_by_name(style)
    return made


MONO, MONO_BOLD = font("CascadiaMono.ttf", 21, "Regular"), font("CascadiaMono.ttf", 21, "Bold")
TEXT, BOLD, SMALL = font("segoeui.ttf", 20), font("segoeuib.ttf", 20), font("segoeui.ttf", 16)


def check(command: str) -> str:
    """What `quoravolt check` really prints. It never runs the command."""
    return subprocess.run([sys.executable, "-m", "quoravolt", "check", command], capture_output=True, text=True).stdout.strip()


def pretend_request() -> tuple[str, str]:
    """The message `quoravolt test` sends through the shared bot, and the bot's reply to an approval."""
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        queue = Queue(Path(folder) / "queue.db")
        gate = Gate(Rules(), queue, approver="telegram:1", conversation="telegram:1")
        action = Action("tool", "pretend_refund", {"amount": 1200, "note": "This is only a test. No money moves."})
        request = gate.review(action, session="demo", key="1").request
        text = request_text(request, "You can also use the buttons.")
        reply = queue.reply(f"ok {request.code}", user="telegram:1", conversation="telegram:1").message
        return text.replace(request.code, CODE), reply.replace(request.code, CODE)


def wrap(text: str, face, width: int) -> list[str]:
    lines = []
    for paragraph in text.split("\n"):
        line = ""
        for word in paragraph.split(" "):
            longer = f"{line} {word}" if line else word
            if line and face.getlength(longer) > width * S:
                lines.append(line)
                line = word
            else:
                line = longer
        lines.append(line)
    return lines


def box(draw, x0, y0, x1, y1, **more):
    if "radius" in more:
        more["radius"] *= S
    draw.rounded_rectangle([x0 * S, y0 * S, x1 * S, y1 * S], **more)


def frame(terminal: list[tuple[str, str]], cursor: bool, message: str = "", pressed: bool = False, answered: str = "") -> Image.Image:
    image = Image.new("RGB", (W * S, H * S), BLACK)
    draw = ImageDraw.Draw(image)

    def write(x, y, text, face, fill):
        draw.text((x * S, y * S), text, font=face, fill=fill)

    # Left: the terminal.
    write(28, 20, "Terminal", SMALL, GREY)
    y = BAR + 14
    for kind, text in terminal:
        if kind == "gap":
            y += 16
            continue
        lines = wrap(("$ " if kind == "typed" else "") + text, MONO, HALF - 56)
        for number, line in enumerate(lines):
            x = 28
            first, _, rest = line.partition(" ")
            if number == 0 and first in ("BLOCK", "Approved."):  # The verdict, reversed so it reads at a glance.
                width = MONO_BOLD.getlength(first) / S
                draw.rectangle([(x - 4) * S, (y + 1) * S, (x + width + 4) * S, (y + 28) * S], fill=WHITE)
                write(x, y, first, MONO_BOLD, BLACK)
                x, line = x + MONO.getlength(first + " ") / S, rest
            write(x, y, line, MONO, WHITE if kind == "typed" else "#c8c8c8")
            y += 30
        if kind == "typed" and cursor and (kind, text) == terminal[-1]:
            end = 28 + MONO.getlength(lines[-1]) / S + 3
            draw.rectangle([end * S, (y - 27) * S, (end + 11) * S, (y - 3) * S], fill=WHITE)

    # Right: the chat.
    draw.rectangle([HALF * S, 0, W * S, H * S], fill=PALE)
    draw.rectangle([HALF * S, 0, W * S, BAR * S], fill=WHITE)
    draw.line([HALF * S, BAR * S, W * S, BAR * S], fill=LINE, width=S)
    icon = Image.open(HERE / "bot.png").convert("RGB").resize((40 * S, 40 * S), Image.LANCZOS)
    mask = Image.new("L", icon.size, 0)
    ImageDraw.Draw(mask).ellipse([0, 0, *icon.size], fill=255)
    image.paste(icon, ((HALF + 20) * S, 12 * S), mask)
    write(HALF + 72, 9, "Quoravolt", BOLD, BLACK)
    write(HALF + 72, 34, "bot", SMALL, "#6f6f6f")
    write(W - 92, 22, "Telegram", SMALL, "#6f6f6f")
    if message:
        left, right, top = HALF + 20, W - 36, BAR + 18
        lines = wrap(message, TEXT, right - left - 36)
        bottom = top + 22 + 27 * len(lines)
        box(draw, left, top, right, bottom, radius=14, fill=WHITE)
        for number, line in enumerate(lines):
            write(left + 18, top + 8 + 27 * number, line, BOLD if number == 0 else TEXT, BLACK)
        if not answered:  # The real bot also takes the buttons away once there is an answer.
            middle = (left + right) / 2
            for x0, x1, label in ((left, middle - 3, "Approve"), (middle + 3, right, "Deny")):
                down = pressed and label == "Approve"
                box(draw, x0, bottom + 6, x1, bottom + 52, radius=10, fill=BLACK if down else "#c9c9c9")
                write((x0 + x1) / 2 - BOLD.getlength(label) / S / 2, bottom + 14, label, BOLD, WHITE if down else BLACK)
        else:
            box(draw, left, bottom + 10, left + 36 + TEXT.getlength(answered) / S, bottom + 56, radius=14, fill=WHITE)
            write(left + 18, bottom + 18, answered, TEXT, BLACK)
    return image.resize((W, H), Image.LANCZOS)


def main() -> None:
    message, approved = pretend_request()
    frames: list[Image.Image] = []
    times: list[int] = []
    shown: list[tuple[str, str]] = []

    def show(milliseconds: int, cursor: bool = True, **chat) -> None:
        frames.append(frame(shown, cursor, **chat))
        times.append(milliseconds)

    def type_in(command: str, total: int) -> None:
        shown.append(("typed", ""))
        step = 2
        stops = list(range(step, len(command), step)) + [len(command)]
        for stop in stops:
            shown[-1] = ("typed", command[:stop])
            show(max(20, round(total / len(stops) / 10) * 10))
        show(300)

    shown.append(("typed", ""))
    show(500)
    shown.clear()
    for command, typing, pause in (("rm -rf /", 900, 1900), ("psql -c 'DROP TABLE customers'", 1300, 1900)):
        type_in(f'quoravolt check "{command}"', typing)
        shown.append(("out", check(command)))
        show(pause, cursor=False)
        shown.append(("gap", ""))
    type_in("quoravolt test", 500)
    shown.append(("out", f"Asking in your chat. Approve or refuse {CODE} there. Waiting up to 5 minutes..."))
    show(600, cursor=False)
    show(3000, cursor=False, message=message)
    show(350, cursor=False, message=message, pressed=True)
    show(500, cursor=False, message=message, answered=approved)
    shown.append(("out", "Approved. A real action would run now."))
    show(3000, cursor=False, message=message, answered=approved)

    save(frames, times, "demo")
    save([stacked(f) for f in frames], times, "demo-tall")


def stacked(image: Image.Image) -> Image.Image:
    """The two halves on top of each other, so the words stay readable on a phone."""
    tall = Image.new("RGB", (HALF, H * 2))
    tall.paste(image.crop((0, 0, HALF, H)), (0, 0))
    tall.paste(image.crop((HALF, 0, W, H)), (0, H))
    return tall


def save(frames: list[Image.Image], times: list[int], name: str) -> None:
    palette = frames[-1].quantize(48)  # One for every frame, so nothing flickers.
    small = [f.quantize(palette=palette, dither=Image.Dither.NONE) for f in frames]
    target = HERE / "public" / f"{name}.gif"
    small[0].save(target, save_all=True, append_images=small[1:], duration=times, loop=0, optimize=True)
    frames[-1].save(HERE / "public" / f"{name}-still.png", optimize=True)
    print(f"{target.name}: {sum(times) / 1000:.1f} seconds, {target.stat().st_size // 1024} KB, {len(frames)} frames")


if __name__ == "__main__":
    main()
