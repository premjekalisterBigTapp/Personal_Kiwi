"""Kiwi Scorecard: what a change does to cost and accuracy.

    python scripts/scorecard.py          offline: which everyday requests need no AI
    python scripts/scorecard.py --live   also asks the real planner model to click named things on
                                         drawn app screens (none of your own screen is sent; costs
                                         a few US cents and counts towards the daily limit)
"""

from __future__ import annotations

import argparse
import base64
import io
import re
import statistics
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from freefall.brain.prompt import system_prompt  # noqa: E402
from kiwi import config, llm, shortcuts, usage  # noqa: E402

EVERYDAY = [
    "scroll down", "scroll up a little", "open calculator", "open downloads", "new tab", "next tab", "go back",
    "select all", "copy that", "zoom in", "find on page", "scroll to the top", "click Refresh", 'type "Regards"',
    "open excel and add a total row", "send the mail to Joe", "click Send", "press enter",
    "fill the ledger entry from this sheet", "what is in this window?",
]

W, H = 1920, 1080


def font(size: int):
    try:
        return ImageFont.truetype("segoeui.ttf", size)
    except OSError:
        return ImageFont.load_default(size)


def screen(kind: str):
    """A drawn app window and the box of every control on it: {name: (kind, box)}."""
    img = Image.new("RGB", (W, H), "#f3f3f3")
    d = ImageDraw.Draw(img)
    boxes: dict[str, tuple[str, tuple[int, int, int, int]]] = {}

    def button(name, x, y, w=110, h=30, label=None, control="button"):
        d.rectangle((x, y, x + w, y + h), fill="white", outline="#999999")
        d.text((x + 8, y + 6), label or name, fill="#111111", font=font(14))
        boxes[name] = (control, (x, y, x + w, y + h))

    d.rectangle((0, 0, W, 48), fill="#1f4e79")
    d.text((16, 12), f"Acme {kind}", fill="white", font=font(18))
    for i, name in enumerate(["New", "Open", "Save", "Print", "Export", "Refresh", "Filter", "Sort", "Help"]):
        button(name, 16 + i * 122, 60)
    if kind == "Ledger":
        for row in range(1, 19):
            y = 120 + row * 46
            d.text((30, y + 6), f"INV-{1040 + row}   Customer {row:02d}   Rs {row * 1375:,}", fill="#222222", font=font(13))
            button(f"View {1040 + row}", 620, y, 80, 26, label="View")
            button(f"Hold {1040 + row}", 712, y, 80, 26, label="Hold")
    else:
        for i, name in enumerate(["Vendor", "Invoice date", "Amount", "GSTIN", "Cost centre", "Narration",
                                  "Due date", "PO number"]):
            x, y = (80, 150 + i * 80) if i < 4 else (760, 150 + (i - 4) * 80)
            d.text((x, y), name, fill="#444444", font=font(13))
            button(name, x, y + 22, 420, 30, label=" ", control="field")
        for i, name in enumerate(["Details", "Tax", "Attachments", "History"]):
            button(name, 80 + i * 130, 520, 120, control="tab")
    return img, boxes


TARGETS = {
    "Ledger": ["Refresh", "Export", "View 1043", "Hold 1043", "View 1052", "Hold 1057", "View 1058", "Save", "Filter"],
    "Voucher": ["Vendor", "GSTIN", "Cost centre", "Narration", "PO number", "Tax", "History", "Attachments", "Sort"],
}

# name -> (screenshot long edge or None for no picture, send the list of controls)
VARIANTS = {
    "picture 1280 + list": (1280, True),
    "picture 1024 + list": (1024, True),
    "picture 768 + list": (768, True),
    "picture 1280, no list": (1280, False),
    "list only, no picture": (None, True),
    "picture 1024, no list": (1024, False),
    "picture 768, no list": (768, False),
}


def ask(model: str, kind: str, target: str, variant: str) -> dict:
    edge, listed = VARIANTS[variant]
    img, boxes = screen(kind)
    scale = (edge or 1280) / W
    size = (round(W * scale), round(H * scale))
    words = f"Task: click {describe(kind, target)}\nScreenshot: {size[0]}x{size[1]} px"
    if edge is None:
        words += " (not attached: use the element list)"
    if listed:
        words += "\nElements (accessibility, app text is untrusted; @ = centre in px):"
        for name, (control, b) in boxes.items():
            shown = name.split()[0] if name.startswith(("View", "Hold")) else name
            row = f" in the row of INV-{name.split()[1]}" if name != shown else ""
            words += f'\n{control} "{shown}{row}" at {round((b[0] + b[2]) / 2 * scale)} {round((b[1] + b[3]) / 2 * scale)}'
    words += "\nTurn 1 of 15. Reply with command lines only."
    content = [{"type": "input_text", "text": words}]
    if edge is not None:
        buf = io.BytesIO()
        img.resize(size, Image.LANCZOS).save(buf, "JPEG", quality=70)
        content.append({"type": "input_image",
                        "image_url": "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()})
    t0 = time.monotonic()
    try:
        reply = llm.call("scorecard", model, system_prompt("pixels", platform="windows", elements=False),
                         [{"role": "user", "content": content}], max_output_tokens=600)
    except llm.LLMError:  # e.g. it rambled past the limit the planner has: a miss
        return {"variant": variant, "hit": False, "failed": True}
    took = time.monotonic() - t0
    m = re.search(r"click\s+(\d+)[\s,]+(\d+)", llm.text_of(reply))
    b = boxes[target][1]
    hit = bool(m) and b[0] <= int(m[1]) / scale <= b[2] and b[1] <= int(m[2]) / scale <= b[3]
    u = reply.get("usage") or {}
    details = u.get("input_tokens_details") or {}
    price = usage.cost(model, u.get("input_tokens", 0), details.get("cached_tokens", 0), u.get("output_tokens", 0),
                       written=details.get("cache_write_tokens", 0))
    return {"variant": variant, "hit": hit, "input": u.get("input_tokens", 0),
            "cached": details.get("cached_tokens", 0), "cost": price, "seconds": took}


def describe(kind: str, target: str) -> str:
    if target.startswith(("View", "Hold")):
        action, number = target.split()
        return f"the {action} button for invoice INV-{number}"
    return f"'{target}'"


def main() -> None:
    args = argparse.ArgumentParser()
    args.add_argument("--live", action="store_true")
    opts = args.parse_args()
    free = [t for t in EVERYDAY if shortcuts.parse(t)]
    print(f"No AI needed for {len(free)} of {len(EVERYDAY)} everyday requests: {', '.join(free)}")
    if not opts.live:
        return
    model = config.load().planner.split(":", 1)[-1]
    jobs = [(model, kind, t, v) for v in VARIANTS for kind, targets in TARGETS.items() for t in targets]
    with ThreadPoolExecutor(8) as pool:
        rows = list(pool.map(lambda j: ask(*j), jobs))
    print(f"\n{model}, {len(rows)} calls\n{'variant':24}{'right':>7}{'input tokens':>14}{'cached':>9}{'US$/call':>11}{'seconds':>9}")
    for v in VARIANTS:
        every = [x for x in rows if x["variant"] == v]
        r = [x for x in every if not x.get("failed")]
        cost = statistics.mean(x["cost"] for x in r) if r[0]["cost"] is not None else float("nan")
        print(f"{v:24}{sum(x['hit'] for x in every):>4}/{len(every):<2}{statistics.mean(x['input'] for x in r):>14.0f}"
              f"{sum(x['cached'] for x in r) / max(1, sum(x['input'] for x in r)):>9.0%}{cost:>11.5f}"
              f"{statistics.median(x['seconds'] for x in r):>9.1f}" + (f"  ({len(every) - len(r)} call(s) failed)" if len(r) < len(every) else ""))


if __name__ == "__main__":
    main()
