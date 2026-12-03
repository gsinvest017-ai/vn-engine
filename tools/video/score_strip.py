"""影片下方的「跟著音樂走的總譜」：把總譜重排成寬版、一頁一行（4 小節），算出每小節在圖上的位置與秒數，
再渲染成 1920×480 的樂譜條影片（深底淺墨、目前小節金色標亮、播放游標跟著拍子走、換行時交叉淡化）。

用法（在 WT 根目錄）：
    python tools/video/score_strip.py layout     # MusicXML → 寬版 PNG＋.mpos → _render/strip/index.json
    python tools/video/score_strip.py render     # index.json → _render/strip/strip.mkv（幀數＝成片時間軸）
    python tools/video/score_strip.py preview --t 30 60 120   # 抽幾個時間點存 PNG 檢查

做法：
- 來源是 notation/full_score.musicxml（與 PDF 同一份，已驗證跟渲染 MIDI 逐音一致）。影片版拿掉標題／署名框與
  原本的頁面設定，改在「每段開頭＋段內每 4 小節」強制換頁（段尾只剩 1–2 小節就併進上一行），所以每頁一行、
  段落標記一定在行首；hideEmptyStaves 關掉，讓每行高度一致。
- 小節位置用 MuseScore 的 .mpos（座標 ÷ MPOS_PER_PX ＝ PNG 像素；page 欄位 0 起算、對應 page-(p+1).png，
  page-1.png 是空白首頁）。
- 小節秒數用 arrangement/leadsheet.json 的 start_s（與渲染 MIDI 同一份 tempo map，含尾聲漸慢）。
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).parent))
from jazz_score import find_mscore  # noqa: E402

WT = Path(__file__).resolve().parents[2]
P = WT / "projects" / "kalliwoda-jazz"
OUT = P / "_render" / "strip"
FPS = 24
W, H = 1920, 480
DPI = 160
MPOS_PER_PX = 90.0            # 實測：12 吋頁寬、160 dpi → 1920 px，最後一小節右緣 170640 ÷ 90 ≈ 1896 px（＝右邊界）
BARS_PER_SYSTEM = 4
XFADE = 0.25                  # 換行交叉淡化（秒）
BG = np.array([13, 12, 11], np.float32)          # 近黑、偏暖
INK = np.array([232, 222, 200], np.float32)      # 米白墨色
GOLD = np.array([201, 162, 76], np.float32)

STYLE = """<?xml version="1.0" encoding="UTF-8"?>
<museScore version="4.70"><Style>
<spatium>1.35</spatium><pageWidth>12</pageWidth><pageHeight>3.5</pageHeight><pagePrintableWidth>11.7</pagePrintableWidth>
<pageEvenTopMargin>0.12</pageEvenTopMargin><pageEvenBottomMargin>0.05</pageEvenBottomMargin>
<pageOddTopMargin>0.12</pageOddTopMargin><pageOddBottomMargin>0.05</pageOddBottomMargin>
<pageEvenLeftMargin>0.15</pageEvenLeftMargin><pageOddLeftMargin>0.15</pageOddLeftMargin>
<enableVerticalSpread>0</enableVerticalSpread><minSystemDistance>40</minSystemDistance>
<staffDistance>4</staffDistance><akkoladeDistance>4</akkoladeDistance><hideEmptyStaves>0</hideEmptyStaves>
<showHeader>0</showHeader><showFooter>0</showFooter><headerFirstPage>0</headerFirstPage><footerFirstPage>0</footerFirstPage>
</Style></museScore>
"""


def system_starts(sections: list[dict], per: int = BARS_PER_SYSTEM) -> list[int]:
    """每段從段首起每 per 小節一行；段尾剩 1–2 小節就併進上一行（避免很空的一行）。"""
    starts: list[int] = []
    for s in sections:
        a, b = s["bars"]
        g = list(range(a, b + 1, per))
        if len(g) > 1 and b - g[-1] + 1 <= 2:
            g.pop()
        starts += g
    return starts


def video_musicxml(src: str, starts: list[int]) -> str:
    x = re.sub(r"<credit\b.*?</credit>", "", src, flags=re.S)
    x = re.sub(r"<defaults>.*?</defaults>", "", x, flags=re.S)
    x = re.sub(r"<work>.*?</work>", "", x, flags=re.S)
    x = re.sub(r"<movement-title>.*?</movement-title>", "", x, flags=re.S)
    x = re.sub(r'<print new-(system|page)="yes"\s*/>', "", x)
    ss = set(starts)

    def brk(m):
        n = int(m.group(1))
        return m.group(0) + ('<print new-page="yes"/>' if n in ss and n > 1 else "")
    return re.sub(r'<measure number="(\d+)"[^>]*>', brk, x)


def parse_mpos(text: str) -> list[dict]:
    els = re.findall(r'id="(\d+)" x="([\d.]+)" y="([\d.]+)" sx="([\d.]+)" sy="([\d.]+)" page="(\d+)"', text)
    out = []
    for i, x, y, sx, sy, pg in els:
        out.append({"bar": int(i) + 1, "page": int(pg), "png": f"page-{int(pg) + 1}.png",
                    "box": [round(float(v) / MPOS_PER_PX, 1) for v in (x, y, sx, sy)]})
    return sorted(out, key=lambda e: e["bar"])


def bar_times(leadsheet: dict, total_s: float, last_bpm: float = 40.0) -> list[tuple[float, float]]:
    st = [b["start_s"] for b in leadsheet["bars"]]
    ends = st[1:] + [min(total_s, st[-1] + 3 * 60.0 / last_bpm)]
    return list(zip(st, ends))


def layout(out: Path = OUT, mscore: str | None = None) -> dict:
    out.mkdir(parents=True, exist_ok=True)
    for f in out.glob("page-*.png"):
        f.unlink()
    sections = json.loads((P / "arrangement" / "sections.json").read_text(encoding="utf-8"))
    lead = json.loads((P / "arrangement" / "leadsheet.json").read_text(encoding="utf-8"))
    starts = system_starts(sections["sections"])
    src = (P / "notation" / "full_score.musicxml").read_text(encoding="utf-8")
    (out / "video.musicxml").write_text(video_musicxml(src, starts), encoding="utf-8")
    (out / "style.mss").write_text(STYLE, encoding="utf-8")
    ms = str(find_mscore(mscore))
    for args in (["-S", "style.mss", "-o", "video.mscz", "video.musicxml"], ["-r", str(DPI), "-o", "page.png", "video.mscz"],
                 ["-o", "video.mpos", "video.mscz"]):
        r = subprocess.run([ms, *args], cwd=out, capture_output=True, text=True, timeout=900)
        if r.returncode != 0:
            raise RuntimeError(f"MuseScore {' '.join(args)} 失敗：{r.stderr[-800:]}")
    bars = parse_mpos((out / "video.mpos").read_text(encoding="utf-8"))
    times = bar_times(lead, float(sections["total_s"]))
    if len(bars) != len(times):
        raise RuntimeError(f".mpos 小節數 {len(bars)} ≠ leadsheet {len(times)}")
    for b, (t0, t1) in zip(bars, times):
        b["t0"], b["t1"] = round(t0, 3), round(t1, 3)
        if not (out / b["png"]).exists():
            raise RuntimeError(f"缺 {b['png']}")
    starts_seen = sorted({b["bar"] for b in bars if b["bar"] == 1 or bars[b["bar"] - 2]["page"] != b["page"]})
    idx = {"fps": FPS, "size": [W, H], "dpi": DPI, "total_s": sections["total_s"], "system_starts": starts,
           "system_starts_rendered": starts_seen, "bars": bars}
    (out / "index.json").write_text(json.dumps(idx, ensure_ascii=False, indent=1), encoding="utf-8")
    return idx


# ───────────────────────── 渲染 ─────────────────────────

def load_page(path: Path) -> tuple[np.ndarray, tuple[float, int, int]]:
    """白底黑字 PNG → 墨量圖（0＝紙、1＝墨），等比縮放到放得進 1920×480 並置中。

    回傳（墨量圖, (縮放, x 偏移, y 偏移)）：.mpos 換算出來的原圖像素要經過同一組轉換。"""
    from PIL import Image
    im = Image.open(path).convert("L")
    k = min(W / im.width, H / im.height)
    if abs(k - 1) > 1e-3:
        im = im.resize((round(im.width * k), round(im.height * k)), Image.LANCZOS)
    ink = 1.0 - np.asarray(im, np.float32) / 255.0
    canvas = np.zeros((H, W), np.float32)
    x0, y0 = (W - ink.shape[1]) // 2, (H - ink.shape[0]) // 2
    canvas[y0:y0 + ink.shape[0], x0:x0 + ink.shape[1]] = ink
    return canvas, (k, x0, y0)


def compose(ink: np.ndarray, box: list[float] | None, frac: float, tf: tuple[float, int, int]) -> np.ndarray:
    img = BG[None, None, :] + ink[..., None] * (INK - BG)[None, None, :]
    if box is not None:
        k, xo, yo = tf
        x, y, sx, sy = (box[0] * k + xo, box[1] * k + yo, box[2] * k, box[3] * k)
        x0, x1 = int(round(x)), int(round(x + sx))
        y0, y1 = max(0, int(round(y)) - 6), min(H, int(round(y + sy)) + 6)
        img[y0:y1, x0:x1] = img[y0:y1, x0:x1] * 0.82 + GOLD * 0.18                 # 目前小節
        px = int(round(x + 10 + max(0.0, min(1.0, frac)) * (sx - 20)))
        img[y0:y1, max(0, px - 1):px + 2] = img[y0:y1, max(0, px - 1):px + 2] * 0.15 + GOLD * 0.85   # 游標
    return img


def frame_at(t: float, idx: dict, pages: dict) -> np.ndarray:
    bars = idx["bars"]
    cur = None
    for b in bars:
        if b["t0"] <= t < b["t1"]:
            cur = b
            break
    if cur is None:
        cur = bars[0] if t < bars[0]["t0"] else bars[-1]
    ink, off = pages[cur["png"]]
    frac = (t - cur["t0"]) / max(1e-6, cur["t1"] - cur["t0"])
    img = compose(ink, cur["box"], frac if t < cur["t1"] else 1.0, off)
    # 換行前 XFADE 秒淡入下一行（沒有標亮）
    nxt = next((b for b in bars if b["bar"] == cur["bar"] + 1), None)
    if nxt is not None and nxt["png"] != cur["png"] and cur["t1"] - t < XFADE:
        a = 1 - (cur["t1"] - t) / XFADE
        ink2, off2 = pages[nxt["png"]]
        img = img * (1 - a) + compose(ink2, None, 0.0, off2) * a
    return img


def render(out: Path = OUT, total_frames: int | None = None) -> Path:
    idx = json.loads((out / "index.json").read_text(encoding="utf-8"))
    pages = {b["png"]: load_page(out / b["png"]) for b in idx["bars"]}
    n = total_frames or int(round(float(idx["total_s"]) * FPS))
    dst = out / "strip.mkv"
    p = subprocess.Popen(["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}",
                          "-r", str(FPS), "-i", "-", "-c:v", "libx264", "-crf", "10", "-preset", "medium",
                          "-pix_fmt", "yuv444p", str(dst)], stdin=subprocess.PIPE)
    for f in range(n):
        img = frame_at(f / FPS, idx, pages)
        p.stdin.write(np.clip(img, 0, 255).astype(np.uint8).tobytes())
    p.stdin.close()
    if p.wait() != 0:
        raise RuntimeError("ffmpeg 編碼樂譜條失敗")
    return dst


def preview(times: list[float], out: Path = OUT) -> list[Path]:
    from PIL import Image
    idx = json.loads((out / "index.json").read_text(encoding="utf-8"))
    pages = {b["png"]: load_page(out / b["png"]) for b in idx["bars"]}
    res = []
    for t in times:
        img = frame_at(t, idx, pages)
        dst = out / f"preview_{t:06.1f}.png"
        Image.fromarray(np.clip(img, 0, 255).astype(np.uint8)).save(dst)
        res.append(dst)
    return res


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=["layout", "render", "preview"])
    ap.add_argument("--mscore")
    ap.add_argument("--frames", type=int, help="總幀數（預設 total_s × FPS 四捨五入）")
    ap.add_argument("--t", type=float, nargs="*", default=[5.0, 30.0, 140.0, 190.0, 305.0])
    a = ap.parse_args(argv)
    if a.cmd == "layout":
        idx = layout(mscore=a.mscore)
        print(f"{len(idx['bars'])} 小節、{len(idx['system_starts'])} 行 → {OUT / 'index.json'}")
    elif a.cmd == "render":
        print(render(total_frames=a.frames))
    else:
        for p in preview(a.t):
            print(p)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
