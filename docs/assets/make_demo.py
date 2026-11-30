#!/usr/bin/env python3
"""Build docs/assets/demo.gif, the terminal demo at the top of the root README.

Two steps, so the GIF can be audited against plain text:

    python3 docs/assets/make_demo.py capture   # write docs/assets/demo-transcript.txt
    python3 docs/assets/make_demo.py render    # demo-transcript.txt -> docs/assets/demo.gif

What the GIF shows, and where each output line comes from:

  Scene 1  `git diff main -- shop/billing.py`
           `capture` rebuilds the throwaway repository described under "Setup" in
           skills/crucible/docs/example-report.md, runs that git command in it and stores
           git's stdout, colours included. It then checks that the diff body equals the
           diff printed in example-report.md, so the change shown is the change reviewed.

  Scene 2  `/crucible:crucible 2x1`
           The final report of the real run documented in example-report.md. `capture`
           copies the "## The report" block from that file byte for byte; `render` shows
           a subset of its lines (SHOWN_REPORT_LINES below) and puts a dim line starting
           with an ellipsis wherever lines were left out. No output line is typed here.

Nothing in the GIF comes from the machine that renders it: the repository lives in a
temporary directory, git runs with no user or system config, and no path is printed.

Needs Python 3.9+, Pillow and git. Fonts: Menlo on macOS, DejaVu Sans Mono elsewhere.
"""
from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
EXAMPLE = REPO / "skills" / "crucible" / "docs" / "example-report.md"
TRANSCRIPT = HERE / "demo-transcript.txt"
GIF = HERE / "demo.gif"

CMD_DIFF = "git diff main -- shop/billing.py"
CMD_REVIEW = "/crucible:crucible 2x1"

# ---------------------------------------------------------------------------------------
# capture
# ---------------------------------------------------------------------------------------

# shop/billing.py on `main`: the file every eval case under skills/crucible/evals starts from.
BILLING_MAIN = '''"""Price arithmetic. All amounts are integer cents."""


def apply_discount(total_cents: int, percent: int) -> int:
    """Return total after a percentage discount. percent must be 0..100."""
    if not 0 <= percent <= 100:
        raise ValueError("percent out of range")
    return total_cents - (total_cents * percent) // 100
'''

# shop/billing.py on `feature/bulk-discount`: the two bugs example-report.md says were planted
# (the range check deleted; bulk_total looping from index 1).
BILLING_BRANCH = '''"""Price arithmetic. All amounts are integer cents."""


def apply_discount(total_cents: int, percent: int) -> int:
    """Return total after a percentage discount. percent must be 0..100."""
    return total_cents - (total_cents * percent) // 100


def bulk_total(prices_cents: list[int], percent: int) -> int:
    """Sum of every price in the basket after the discount; an empty basket is 0."""
    total = 0
    for i in range(1, len(prices_cents)):
        total += prices_cents[i]
    return apply_discount(total, percent)
'''

ANSI_RE = re.compile(r"\x1b\[([0-9;]*)m")


def strip_ansi(s: str) -> str:
    return ANSI_RE.sub("", s)


def fenced_block(text: str, after_heading: str, lang: str) -> list[str]:
    """Lines of the first ```lang block that follows `after_heading`."""
    start = text.index(after_heading)
    m = re.search(r"```" + re.escape(lang) + r"\n(.*?)\n```", text[start:], re.S)
    if not m:
        raise SystemExit(f"no ```{lang} block after {after_heading!r} in {EXAMPLE.name}")
    return m.group(1).split("\n")


def run_git_diff() -> str:
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": "/nonexistent",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_AUTHOR_NAME": "demo", "GIT_AUTHOR_EMAIL": "demo@example.invalid",
        "GIT_COMMITTER_NAME": "demo", "GIT_COMMITTER_EMAIL": "demo@example.invalid",
        "GIT_AUTHOR_DATE": "2026-01-01T00:00:00Z", "GIT_COMMITTER_DATE": "2026-01-01T00:00:00Z",
        "LC_ALL": "C",
    }
    with tempfile.TemporaryDirectory() as tmp:
        def git(*args: str) -> str:
            return subprocess.run(
                ["git", "-c", "commit.gpgsign=false", "-c", "init.defaultBranch=main", *args],
                cwd=tmp, env=env, check=True, capture_output=True, text=True).stdout

        git("init", "-q")
        (Path(tmp) / "shop").mkdir()
        (Path(tmp) / "shop" / "__init__.py").write_text("")
        (Path(tmp) / "shop" / "billing.py").write_text(BILLING_MAIN)
        git("add", "-A")
        git("commit", "-q", "-m", "billing: apply_discount")
        git("checkout", "-q", "-b", "feature/bulk-discount")
        (Path(tmp) / "shop" / "billing.py").write_text(BILLING_BRANCH)
        git("commit", "-q", "-am", "billing: add bulk_total")
        # The command shown in the GIF, with colour forced on because stdout is a pipe here.
        return git("--no-pager", "diff", "--color=always", "main", "--", "shop/billing.py")


def capture() -> None:
    doc = EXAMPLE.read_text(encoding="utf-8")
    report = fenced_block(doc, "## The report", "text")
    documented_diff = fenced_block(doc, "The diff under review", "diff")

    diff_raw = run_git_diff().rstrip("\n")
    body = [strip_ansi(l) for l in diff_raw.split("\n")]
    hunk = next(i for i, l in enumerate(body) if l.startswith("@@"))
    got = [l.rstrip() for l in body[hunk + 1:]]
    want = [l.rstrip() for l in documented_diff]
    # git prints three context lines before the first change; the document starts at the `def`.
    if got[-len(want):] != want:
        raise SystemExit("rebuilt fixture does not produce the diff printed in example-report.md")

    out = [
        "# Text shown in docs/assets/demo.gif. Written by `python3 docs/assets/make_demo.py capture`;",
        "# not edited by hand. Lines starting with `=== ` separate the scenes.",
        "#",
        "# scene1: stdout of the command below, run in a throwaway repository rebuilt from the",
        "#   Setup section of skills/crucible/docs/example-report.md (colour forced on, so the",
        "#   ANSI escape codes git emits are kept). The diff body is checked against that document.",
        "# scene2: the whole `## The report` block of skills/crucible/docs/example-report.md, the",
        "#   final message of a real `/crucible:crucible 2x1` run. The GIF shows a subset of these",
        "#   lines; make_demo.py lists which (SHOWN_REPORT_LINES).",
        f"=== scene1 $ {CMD_DIFF}",
        diff_raw,
        f"=== scene2 > {CMD_REVIEW}",
        *report,
        "=== end",
    ]
    TRANSCRIPT.write_text("\n".join(out) + "\n", encoding="utf-8")
    print(f"wrote {TRANSCRIPT.relative_to(REPO)}: {len(body)} diff lines, {len(report)} report lines")


def read_transcript() -> tuple[list[str], list[str]]:
    scenes: dict[str, list[str]] = {}
    cur = None
    for line in TRANSCRIPT.read_text(encoding="utf-8").split("\n"):
        if line.startswith("=== "):
            cur = line.split()[1]
            scenes[cur] = []
        elif cur is not None:
            scenes[cur].append(line)
    return scenes["scene1"], scenes["scene2"]


# ---------------------------------------------------------------------------------------
# render
# ---------------------------------------------------------------------------------------

BG, FG, DIM, ACCENT = "#0d1117", "#e6edf3", "#8b949e", "#58a6ff"
GREEN, YELLOW, RED = "#3fb950", "#d29922", "#f85149"
BAR, RULE = "#161b22", "#30363d"          # window chrome only

W, H = 1440, 900
TITLE_H, FOOT_H = 48, 48
PAD_X, PAD_TOP = 40, 12
FONT_PX, LINE_H, ROWS = 24, 30, 26
SMALL_PX = 21

# Which lines of the report block (0-based, as stored in the transcript) the GIF shows, in
# order. A string is a dim marker line that stands for the lines left out at that point.
#   0      Scope line
#   1-2    Target and coverage lines: left out. (The coverage line in example-report.md is the
#          one line that document says was corrected after the run, so it is not shown.)
#   3-4    Status, Resume
#   6-18   finding 1 (removed-validation): the deleted range check
#   20-29  finding 2 (off-by-one): the loop that skips the first item
#   31-52  two S2 findings and the suppressed-count line: left out
SHOWN_REPORT_LINES: list = [
    0,
    "… 2 header lines trimmed",
    3, 4, 5,
    *range(6, 19), 19,
    *range(20, 30), 30,
    "… rest trimmed (2 more S2 findings, 1 suppressed): skills/crucible/docs/example-report.md",
]
PAUSE_AFTER = {5: 1900, 18: 3300}        # report line index -> ms to hold once it is on screen

FOOT_1 = "1/2  shop/billing.py from the change under review. Two planted bugs: a deleted check, a skipped item."
FOOT_2A = "2/2  Two finder agents review it, then validators try to refute each finding."
FOOT_2B = "2/2  Final report of a real crucible 1.0.0 run. 4 min 14 s, wait cut. Trimmed to the planted bugs."
WAIT_NOTE = "4 min 14 s, wait cut"

SGR = {"31": RED, "32": GREEN, "33": YELLOW, "36": ACCENT, "34": ACCENT}


def load_fonts():
    from PIL import ImageFont
    candidates = [
        ("/System/Library/Fonts/Menlo.ttc", 0, 1),
        ("/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf", 0, None),
    ]
    for path, reg, bold in candidates:
        if os.path.exists(path):
            regular = ImageFont.truetype(path, FONT_PX, index=reg)
            if bold is None:
                bpath = path.replace("Mono.ttf", "Mono-Bold.ttf")
                strong = ImageFont.truetype(bpath if os.path.exists(bpath) else path, FONT_PX)
            else:
                strong = ImageFont.truetype(path, FONT_PX, index=bold)
            small = ImageFont.truetype(path, SMALL_PX, index=reg)
            return regular, strong, small
    raise SystemExit("no monospace font found (looked for Menlo and DejaVu Sans Mono)")


def parse_ansi(line: str) -> list[tuple[str, str, bool]]:
    """One line of terminal output -> [(text, colour, bold)], following SGR codes."""
    segs, pos, colour, bold = [], 0, FG, False
    for m in ANSI_RE.finditer(line):
        if m.start() > pos:
            segs.append((line[pos:m.start()], colour, bold))
        for code in (m.group(1) or "0").split(";"):
            if code in ("", "0"):
                colour, bold = FG, False
            elif code == "1":
                bold = True
            elif code == "22":
                bold = False
            elif code == "39":
                colour = FG
            elif code in SGR:
                colour = SGR[code]
        pos = m.end()
    if pos < len(line):
        segs.append((line[pos:], colour, bold))
    return segs


class Screen:
    def __init__(self):
        self.fonts = load_fonts()
        self.cw = round(self.fonts[0].getlength("M"))

    def frame(self, lines, footer, cursor=None, note=None):
        """lines: [[(text, colour, bold)]], the last ROWS of which are drawn.
        cursor: (row, col) in `lines`, drawn as a block. note: right side of the footer."""
        from PIL import Image, ImageDraw
        regular, strong, small = self.fonts
        im = Image.new("RGB", (W, H), BG)
        d = ImageDraw.Draw(im)
        d.rectangle([0, 0, W, TITLE_H - 1], fill=BAR)
        d.line([0, TITLE_H - 1, W, TITLE_H - 1], fill=RULE)
        for i, c in enumerate((RED, YELLOW, GREEN)):
            x = 30 + i * 28
            d.ellipse([x - 9, TITLE_H // 2 - 9, x + 9, TITLE_H // 2 + 9], fill=c)
        title = "crucible — adversarial multi-agent code review"
        d.text(((W - small.getlength(title)) / 2, 11), title, font=small, fill=DIM)

        top = max(0, len(lines) - ROWS)
        y0 = TITLE_H + PAD_TOP
        for r, segs in enumerate(lines[top:]):
            x = PAD_X
            for text, colour, bold in segs:
                d.text((x, y0 + r * LINE_H), text, font=strong if bold else regular, fill=colour)
                x += self.cw * len(text)
        if cursor is not None:
            r, c = cursor[0] - top, cursor[1]
            x, y = PAD_X + c * self.cw, y0 + r * LINE_H
            d.rectangle([x, y + 2, x + self.cw - 1, y + LINE_H - 3], fill=FG)

        fy = H - FOOT_H
        d.rectangle([0, fy, W, H], fill=BAR)
        d.line([0, fy, W, fy], fill=RULE)
        d.text((PAD_X, fy + 11), footer, font=small, fill=DIM)
        if note:
            d.text((W - PAD_X - small.getlength(note), fy + 11), note, font=small, fill=YELLOW)
        if PAD_X + small.getlength(footer) > W - PAD_X - (small.getlength(note) + 28 if note else 0):
            raise SystemExit(f"footer does not fit: {footer!r}")
        return im


def build_frames(diff_lines: list[str], report: list[str]):
    scr = Screen()
    frames: list = []            # (image, ms)

    def add(lines, footer, ms, cursor=None, note=None):
        frames.append((scr.frame(lines, footer, cursor, note), ms))

    def type_command(prompt, colour, cmd, footer, ms_per_char):
        head = [(prompt + " ", colour, True)]
        col0 = len(prompt) + 1
        add([head], footer, 600, cursor=(0, col0))
        for n in range(1, len(cmd) + 1):
            add([head + [(cmd[:n], FG, False)]], footer, ms_per_char, cursor=(0, col0 + n))
        return [head + [(cmd, FG, False)]]

    # ---- scene 1: the change under review
    lines = type_command("$", GREEN, CMD_DIFF, FOOT_1, 50)
    add(lines, FOOT_1, 350, cursor=(1, 0))
    lines = lines + [parse_ansi(l) for l in diff_lines]
    add(lines, FOOT_1, 4300)

    # ---- scene 2: the review
    lines = type_command(">", ACCENT, CMD_REVIEW, FOOT_2A, 60)
    lines = lines + [[]]
    for on in (True, False, True, False):           # the wait, cut down to 1.6 s
        add(lines, FOOT_2A, 400, cursor=(1, 0) if on else None, note=WAIT_NOTE)

    for item in SHOWN_REPORT_LINES:
        if isinstance(item, str):
            lines = lines + [[(item, DIM, False)]]
            pause = 0
        else:
            lines = lines + [[(report[item], FG, False)]]
            pause = PAUSE_AFTER.get(item, 0)
        add(lines, FOOT_2B, pause or 40)
    img, _ = frames[-1]
    frames[-1] = (img, 4500)                         # hold the last frame, then loop
    return frames


def shared_palette():
    """One fixed palette for every frame: each text colour at 8 anti-aliasing steps over the
    two backgrounds, so the named colours survive exactly and no frame needs its own table."""
    from PIL import Image

    def rgb(h: str) -> tuple[int, int, int]:
        return tuple(int(h[i:i + 2], 16) for i in (1, 3, 5))

    cols = [rgb(BG), rgb(BAR), rgb(RULE)]
    for bg in (BG, BAR):
        for fg in (FG, DIM, ACCENT, GREEN, YELLOW, RED):
            for k in range(1, 9):
                c = tuple(round(b + (f - b) * k / 8) for b, f in zip(rgb(bg), rgb(fg)))
                if c not in cols:
                    cols.append(c)
    cols += [rgb(BG)] * (128 - len(cols))
    pal = Image.new("P", (1, 1))
    pal.putpalette([v for c in cols for v in c])
    return pal


def render(frames_dir: str | None, sheet: str | None) -> None:
    from PIL import Image
    diff_lines, report = read_transcript()
    while diff_lines and not diff_lines[-1]:
        diff_lines.pop()
    while report and not report[-1]:
        report.pop()
    frames = build_frames(diff_lines, report)

    pal = shared_palette()
    pframes = [f.quantize(palette=pal, dither=Image.Dither.NONE) for f, _ in frames]
    durations = [ms for _, ms in frames]
    pframes[0].save(GIF, save_all=True, append_images=pframes[1:], duration=durations,
                    loop=0, optimize=False, disposal=1)

    total = sum(durations)
    print(f"wrote {GIF.relative_to(REPO)}: {W}x{H}, {len(frames)} frames, {total / 1000:.1f} s, "
          f"{GIF.stat().st_size / 1024:.0f} KiB")

    if frames_dir:
        os.makedirs(frames_dir, exist_ok=True)
        for i, (f, _) in enumerate(frames):
            f.save(os.path.join(frames_dir, f"frame-{i:03d}.png"))
    if sheet:
        contact_sheet(sheet)


def contact_sheet(path: str, n: int = 8) -> None:
    """n frames decoded back from the written GIF, evenly spaced in time, the last frame included."""
    from PIL import Image
    gif = Image.open(GIF)
    spans, t = [], 0
    for i in range(gif.n_frames):
        gif.seek(i)
        d = gif.info.get("duration", 0)
        spans.append((t, t + d))
        t += d
    picks: list[int] = []
    last_start = spans[-1][0]                    # the last frame is held 4.5 s; sample up to its start
    for k in range(n):
        at = last_start * k / (n - 1)
        i = next(i for i, (a, b) in enumerate(spans) if a <= at < b)
        while i in picks:                        # a long hold spans two sample points: take the next frame
            i += 1
        picks.append(i)
    tw, th = W // 2, H // 2
    sheet = Image.new("RGB", (tw * 2 + 30, (th + 10) * ((n + 1) // 2) + 10), "#30363d")
    for k, i in enumerate(picks):
        gif.seek(i)
        thumb = gif.convert("RGB").resize((tw, th), Image.Resampling.LANCZOS)
        sheet.paste(thumb, (10 + (k % 2) * (tw + 10), 10 + (k // 2) * (th + 10)))
    sheet.save(path)
    print(f"wrote contact sheet: frames {picks} of {gif.n_frames} stored")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("capture", help="rebuild the fixture, run git, copy the report, write the transcript")
    r = sub.add_parser("render", help="render the transcript to demo.gif")
    r.add_argument("--frames", metavar="DIR", help="also write every frame as a PNG into DIR")
    r.add_argument("--contact-sheet", metavar="PNG", help="also write a sheet of 8 frames read back from the GIF")
    ns = ap.parse_args()
    if ns.cmd == "capture":
        capture()
    else:
        render(ns.frames, ns.contact_sheet)


if __name__ == "__main__":
    sys.exit(main())
