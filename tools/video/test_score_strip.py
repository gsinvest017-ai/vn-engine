"""score_strip.py 的測試：分行規則、MusicXML 改寫、.mpos 解析、小節秒數、合成（標亮／游標／換行淡化）。"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).parent))
import score_strip as ss  # noqa: E402


def test_system_starts_break_at_sections_and_every_four_bars():
    secs = [{"bars": [1, 8]}, {"bars": [9, 35]}, {"bars": [36, 37]}]
    st = ss.system_starts(secs)
    assert st[:2] == [1, 5]                       # 前奏 8 小節 → 兩行
    assert 9 in st and 36 in st                   # 每段都從新的一行開始
    assert 33 in st                               # 段尾剩 33–35（3 小節）→ 自成一行；只剩 1–2 小節才併
    assert ss.system_starts([{"bars": [1, 6]}]) == [1]          # 1–4＋5–6 → 併成一行 6 小節


def test_video_musicxml_strips_header_and_forces_pages():
    src = ('<score-partwise><work><work-title>T</work-title></work><defaults><page-layout/></defaults>'
           '<credit page="1">X</credit><part id="P1"><measure number="1"><note/></measure>'
           '<measure number="2"><print new-system="yes"/><note/></measure><measure number="3"><note/></measure>'
           '</part></score-partwise>')
    out = ss.video_musicxml(src, [1, 3])
    assert "<credit" not in out and "<defaults>" not in out and "<work>" not in out
    assert 'new-system' not in out
    assert out.count('<print new-page="yes"/>') == 1
    assert '<measure number="3"><print new-page="yes"/>' in out


def test_parse_mpos_scales_and_maps_pages():
    txt = ('<element id="1" x="900" y="180" sx="9000" sy="4500" page="2"></element>'
           '<element id="0" x="90" y="90" sx="90" sy="90" page="1"></element>')
    bars = ss.parse_mpos(txt)
    assert [b["bar"] for b in bars] == [1, 2]
    assert bars[1]["png"] == "page-3.png"                       # page 0 起算，page-1.png 是空白首頁
    assert bars[1]["box"] == [10.0, 2.0, 100.0, 50.0]


def test_bar_times_last_bar_capped():
    lead = {"bars": [{"start_s": 0.0}, {"start_s": 3.1}, {"start_s": 6.2}]}
    t = ss.bar_times(lead, total_s=8.0)
    assert t[0] == (0.0, 3.1) and t[1] == (3.1, 6.2)
    assert t[2] == (6.2, 8.0)                                  # 最後一小節不超過全長


def _fake_idx():
    return {"bars": [
        {"bar": 1, "png": "a", "box": [100, 50, 400, 300], "t0": 0.0, "t1": 2.0},
        {"bar": 2, "png": "b", "box": [100, 50, 400, 300], "t0": 2.0, "t1": 4.0},
    ]}


def test_frame_highlights_current_bar_and_moves_playhead():
    ink = np.zeros((ss.H, ss.W), np.float32)
    pages = {"a": (ink, (1.0, 0, 0)), "b": (ink, (1.0, 0, 0))}
    idx = _fake_idx()
    f0 = ss.frame_at(0.2, idx, pages)
    f1 = ss.frame_at(1.6, idx, pages)
    bg = ss.BG
    assert np.allclose(f0[10, 10], bg)                          # 小節框外是底色
    assert f0[200, 300].mean() > bg.mean() + 5                  # 框內被金色標亮

    def cursor_x(f):
        row = f[200, :, 0]
        return int(np.argmax(row))
    assert cursor_x(f1) > cursor_x(f0) + 100                     # 游標往右走


def test_crossfade_before_system_change():
    on = np.zeros((ss.H, ss.W), np.float32)
    off = np.zeros((ss.H, ss.W), np.float32)
    off[400:420, 1500:1600] = 1.0                               # 下一行才有的墨
    pages = {"a": (on, (1.0, 0, 0)), "b": (off, (1.0, 0, 0))}
    idx = _fake_idx()
    early = ss.frame_at(1.0, idx, pages)[410, 1550].mean()
    late = ss.frame_at(2.0 - ss.XFADE / 4, idx, pages)[410, 1550].mean()
    assert late > early + 50


@pytest.mark.skipif(not (ss.OUT / "index.json").exists(), reason="尚未跑 layout")
def test_rendered_index_consistent():
    idx = json.loads((ss.OUT / "index.json").read_text(encoding="utf-8"))
    bars = idx["bars"]
    assert len(bars) == 96
    assert idx["system_starts"] == idx["system_starts_rendered"]   # MuseScore 真的照我們的分行排
    assert all(a["t1"] == pytest.approx(b["t0"]) for a, b in zip(bars, bars[1:]))
    for b in bars:
        x, y, sx, sy = b["box"]
        assert 0 <= x and x + sx <= 1925 and sx > 100
