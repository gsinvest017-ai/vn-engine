"""爵士鼓刷 v2：產生候選 SFZ、A/B 渲染、量測（起音／響弦嗡鳴／CLAP／LLM 是非題）。

背景：v1（sound/sfz/brush_jazz.sfz）被人耳評為「像軍樂小鼓」。本腳本不改 tools/video/jazz_arrange.py，
另外產生 sound/sfz/brush_v2_*.sfz 候選，並用定稿 MIDI 的鋼琴獨奏段（bars 36–51）做 A/B。

用法（在 repo 根目錄，Windows 原生 Python 即可；listen 會自動轉進 WSL ~/.venv-listen）：
    python projects/kalliwoda-jazz/sound/make_brush_v2.py build            # 寫候選 SFZ（含音量校準）
    python projects/kalliwoda-jazz/sound/make_brush_v2.py ab               # 渲染＋DSP 量測 → _render/music/brush_ab/
    python projects/kalliwoda-jazz/sound/make_brush_v2.py listen [--no-llm] # CLAP（＋LLM 是非題）
    python projects/kalliwoda-jazz/sound/make_brush_v2.py report           # 彙整成 brush_ab/report.md
    python projects/kalliwoda-jazz/sound/make_brush_v2.py all              # 以上依序全跑

key 對應（所有候選一致）：
    24 / 25  掃刷（no_loop＋sustain，靠 note-off 釋放；兩鍵交替讓前後兩刷能交疊）
    37       很輕的 ghost 刷點（新）
    38       刷點
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
PROJ = HERE.parent
REPO = PROJ.parents[1]
LIB = PROJ / "_assets" / "lib"
SFZ_DIR = HERE / "sfz"
AB = PROJ / "_render" / "music" / "brush_ab"
FINAL = PROJ / "_render" / "music" / "final"
MIDI = FINAL / "kalliwoda_ballad.mid"
CONFIG = PROJ / "arrangement" / "render_config.json"
sys.path.insert(0, str(REPO / "tools" / "video"))

SEG = (108.621, 158.276)          # piano_solo，bars 36–51（16 小節），見 arrangement/sections.json
KEY_SWEEP, KEY_SWEEP2, KEY_GHOST, KEY_TAP = 24, 25, 37, 38
SR = 48000

# 校準目標（相對 v1，同一個探測 MIDI 量 LUFS）：掃刷每刷音量與 v1 key 24 相同；刷點比 v1 小 3 dB；
# ghost（vel 20）比 v1 刷點（vel 30）小 10 dB。理由：使用者要「沙沙的掃刷＋柔軟的刷點」，刷點要退後。
SWEEP_REL_DB, TAP_REL_DB, GHOST_REL_DB = 0.0, -3.0, -10.0

POS_PROMPTS = ["soft jazz brushes swishing on a snare drum, ballad",
               "wire brushes sweeping on a snare drum in a slow jazz trio",
               "gentle brushed drums in a quiet jazz club"]
NEG_PROMPTS = ["military marching snare drum",
               "snare drum played with drumsticks",
               "marching band snare drum cadence"]
LLM_QUESTIONS = [
    "Is this drum played with brushes or sticks? Answer with one word: brushes or sticks.",
    "Does the snare drum here sound like a military marching snare? Answer yes or no.",
]

# ───────────────────────── 候選定義 ─────────────────────────
# 路徑相對於 _assets/lib。sweep：soft 層全力度、loud 層 vel 40→100 交叉淡入（soft 對應淡出）。
# hit：依序為力度層（每層一組 rr）；平均分配到 vel 1–127。ghost：key 37 用的最輕幾層。
# env：刷點包絡（one_shot 下仍有效），用來剪掉響弦尾巴；None = 用樣本原長。
CANDIDATES: dict[str, dict] = {
    "fs": {
        "label": "Frankensnare 重組：14d top 掃刷 ＋ 20\" poplar 一般刷點（top），去掉 oh／btm",
        "sweep": {"soft": "frankensnare/Samples/14d_brush/top/stir_dl1_rr*.wav",
                  "loud": "frankensnare/Samples/14d_brush/top/stir_dl3_rr*.wav"},
        "hit": ["frankensnare/Samples/20_brush/top/sn_vl%d_rr*.flac" % i for i in range(1, 8)],
        "ghost": ["frankensnare/Samples/14d_brush/top/sb_vl1_rr*.flac"],
        "env": {"hold": 0.03, "decay": 0.45},
        "credit": "Karoryfer Samples – Frankensnare (CC0)",
    },
    "unruly": {
        "label": "Karoryfer Unruly Drums 14\" 小鼓：top 掃刷 ＋ brush center 刷點（top），ghost 用 brush dig",
        "sweep": {"soft": "unruly_drums/Samples/s14/top/rr*/s14_stir_dl1_rr*.flac",
                  "loud": "unruly_drums/Samples/s14/top/rr*/s14_stir_dl3_rr*.flac"},
        "hit": ["unruly_drums/Samples/s14/top/rr*/s14_b_center_vl%d_rr*.flac" % i for i in range(1, 7)],
        "ghost": ["unruly_drums/Samples/s14/top/rr*/s14_b_dig_vl1_rr*.flac",
                  "unruly_drums/Samples/s14/top/rr*/s14_b_dig_vl2_rr*.flac"],
        "env": {"hold": 0.03, "decay": 0.45},
        "credit": "Karoryfer Samples – Unruly Drums (CC0)",
    },
    "swirly": {
        "label": "Karoryfer Swirly Drums（整組用刷子錄的鼓組）：skin（top）掃刷 ＋ top 刷點",
        "sweep": {"soft": "swirly_drums/Samples/snare_stir/stir_dl1_skin_rr*.wav",
                  "loud": "swirly_drums/Samples/snare_stir/stir_dl3_skin_rr*.wav"},
        "hit": ["swirly_drums/Samples/snare_main/snare_hit_vl%d_rr*_top.wav" % i for i in range(1, 13)],
        "ghost": ["swirly_drums/Samples/snare_main/snare_hit_vl1_rr*_top.wav",
                  "swirly_drums/Samples/snare_main/snare_hit_vl2_rr*_top.wav"],
        "env": {"hold": 0.03, "decay": 0.45},
        "credit": "Karoryfer Samples – Swirly Drums (CC0)",
    },
    "hybrid": {
        "label": "混搭：Swirly skin 掃刷 ＋ Unruly brush center 刷點（top）＋ Unruly brush dig ghost",
        "sweep": {"soft": "swirly_drums/Samples/snare_stir/stir_dl1_skin_rr*.wav",
                  "loud": "swirly_drums/Samples/snare_stir/stir_dl3_skin_rr*.wav"},
        "hit": ["unruly_drums/Samples/s14/top/rr*/s14_b_center_vl%d_rr*.flac" % i for i in range(1, 7)],
        "ghost": ["unruly_drums/Samples/s14/top/rr*/s14_b_dig_vl1_rr*.flac",
                  "unruly_drums/Samples/s14/top/rr*/s14_b_dig_vl2_rr*.flac"],
        "env": {"hold": 0.03, "decay": 0.45},
        "credit": "Karoryfer Samples – Swirly Drums / Unruly Drums (CC0)",
    },
}
V1_SFZ = SFZ_DIR / "brush_jazz.sfz"


def _files(pattern: str) -> list[str]:
    fs = sorted(glob.glob(str(LIB / pattern)))
    if not fs:
        raise FileNotFoundError(f"找不到樣本：{pattern}（先跑 _assets/lib/fetch.sh）")
    return [Path(f).relative_to(LIB).as_posix() for f in fs]


def sfz_text(name: str, c: dict, vol: dict) -> str:
    """vol = {"sweep": dB, "sweep_hi": dB, "tap": dB, "ghost": dB}（校準後的 volume opcode；sweep = soft 層、sweep_hi = loud 層）。"""
    L = [f"// 爵士刷子 v2 候選「{name}」：{c['label']}",
         f"// 自動產生：projects/kalliwoda-jazz/sound/make_brush_v2.py build；樣本 {c['credit']}",
         "// key 24/25 掃刷（note-off 釋放）、37 ghost 刷點、38 刷點",
         "<control>", "default_path=../../_assets/lib/", "", "<global>", "pitch_keytrack=0", ""]
    soft, loud = _files(c["sweep"]["soft"]), _files(c["sweep"]["loud"])
    common = (f"lokey={KEY_SWEEP} hikey={KEY_SWEEP2} loop_mode=no_loop ampeg_attack=0.16 ampeg_sustain=100 "
              f"ampeg_release=0.35 amp_veltrack=70 offset_random=120000")
    L.append(f"// 掃刷 soft 層（vel 40→100 淡出）")
    L.append(f"<group> {common} volume={vol['sweep']:.1f} xfout_lovel=40 xfout_hivel=100 seq_length={len(soft)}")
    L += [f"<region> sample={f} seq_position={k}" for k, f in enumerate(soft, 1)]
    L.append(f"// 掃刷 loud 層（vel 40→100 淡入）")
    L.append(f"<group> {common} volume={vol['sweep_hi']:.1f} lovel=40 xfin_lovel=40 xfin_hivel=100 seq_length={len(loud)}")
    L += [f"<region> sample={f} seq_position={k}" for k, f in enumerate(loud, 1)]
    env = c.get("env")
    envs = f" ampeg_hold={env['hold']} ampeg_decay={env['decay']} ampeg_sustain=0" if env else ""
    layers = [_files(p) for p in c["hit"]]
    L.append("// 刷點（只用 top 麥克風；包絡剪掉響弦尾巴）")
    for i, fs in enumerate(layers):
        lo, hi = 1 + i * 127 // len(layers), (i + 1) * 127 // len(layers)
        L.append(f"<group> key={KEY_TAP} lovel={lo} hivel={hi} loop_mode=one_shot amp_veltrack=60 "
                 f"volume={vol['tap']:.1f}{envs} seq_length={len(fs)}")
        L += [f"<region> sample={f} seq_position={k}" for k, f in enumerate(fs, 1)]
    g = [_files(p) for p in c["ghost"]]
    L.append("// ghost 刷點（最輕力度層）")
    for i, fs in enumerate(g):
        lo, hi = 1 + i * 127 // len(g), (i + 1) * 127 // len(g)
        L.append(f"<group> key={KEY_GHOST} lovel={lo} hivel={hi} loop_mode=one_shot amp_veltrack=40 "
                 f"volume={vol['ghost']:.1f} ampeg_hold=0.02 ampeg_decay=0.3 ampeg_sustain=0 seq_length={len(fs)}")
        L += [f"<region> sample={f} seq_position={k}" for k, f in enumerate(fs, 1)]
    return "\n".join(L) + "\n"


# ───────────────────────── 渲染工具（借用 jazz_render，不修改它） ─────────────────────────

def _jr():
    import jazz_render as jr
    return jr


def render_sfz(sfz: Path, midi: Path, wav: Path) -> np.ndarray:
    jr = _jr()
    jr.render_stem(sfz, midi, wav, SR, jr.find_sfizz(), ["--use-eot"])
    return jr.load_wav(wav, SR)


def probe_midi(path: Path) -> dict:
    """校準用：6 個掃刷（vel 40、1.2 拍）、8 個刷點（vel 30）、8 個 ghost（vel 20），各自分段。"""
    jr = _jr()
    out = {}
    for kind, key, vel, dur in (("sweep", KEY_SWEEP, 40, 1.2), ("sweep_hi", KEY_SWEEP, 100, 1.2), ("tap", KEY_TAP, 30, 0.35),
                                ("ghost", KEY_GHOST, 20, 0.3)):
        b = jr.MidiBuilder(bpm=58)
        for k in range(6 if kind.startswith("sweep") else 8):
            sw = kind.startswith("sweep")
            b.note("brush", 0.5 + k * (2.0 if sw else 1.0), dur, (KEY_SWEEP if k % 2 == 0 else KEY_SWEEP2) if sw else key, vel)
        b.end(18)
        p = path.with_name(f"probe_{kind}.mid")
        b.save(p)
        out[kind] = p
    return out


def lufs(x: np.ndarray) -> float:
    """BS.1770 integrated LUFS。取樣庫原始電平很小（掃刷常低於 -70 LUFS 絕對門檻），先放大 40 dB 再量、量完扣回。"""
    if np.max(np.abs(x)) < 1e-9:
        return -120.0
    return float(_jr()._bgm.integrated_lufs(x * 100.0, SR)) - 40.0


def probe_levels(sfz: Path, tag: str, tmp: Path) -> dict:
    mids = probe_midi(tmp / "probe.mid")
    res = {}
    for kind, mid in mids.items():
        x = render_sfz(sfz, mid, tmp / f"probe_{tag}_{kind}.wav")
        res[kind] = lufs(x)
    return res


def cmd_build(a) -> dict:
    tmp = AB / "_calib"
    tmp.mkdir(parents=True, exist_ok=True)
    ref = probe_levels(V1_SFZ, "v1", tmp)
    ref["ghost"] = ref["tap"]  # v1 沒有 key 37；ghost 目標以 v1 刷點為基準
    targets = {"sweep": ref["sweep"] + SWEEP_REL_DB, "sweep_hi": ref["sweep_hi"] + SWEEP_REL_DB,
               "tap": ref["tap"] + TAP_REL_DB, "ghost": ref["tap"] + GHOST_REL_DB}
    out = {"v1_probe_lufs": ref, "targets": targets, "candidates": {}}
    names = a.only or list(CANDIDATES)
    for name in names:
        c = CANDIDATES[name]
        p = SFZ_DIR / f"brush_v2_{name}.sfz"
        zero = {"sweep": 0.0, "sweep_hi": 0.0, "tap": 0.0, "ghost": 0.0}
        p.write_text(sfz_text(name, c, zero), encoding="utf-8")
        m0 = probe_levels(p, name + "_0", tmp)
        vol = {k: round(targets[k] - m0[k], 1) for k in zero}
        for _ in range(2):  # sfizz 的 volume 在大增益時不完全線性，再修正一次
            p.write_text(sfz_text(name, c, vol), encoding="utf-8")
            m1 = probe_levels(p, name, tmp)
            vol = {k: round(vol[k] + targets[k] - m1[k], 1) if abs(targets[k] - m1[k]) > 0.3 else vol[k] for k in zero}
        p.write_text(sfz_text(name, c, vol), encoding="utf-8")
        m1 = probe_levels(p, name, tmp)
        out["candidates"][name] = {"sfz": str(p.relative_to(PROJ)), "volume": vol, "probe_lufs": m1,
                                   "err_db": {k: round(m1[k] - targets[k], 2) for k in zero}}
        print(f"{name:8s} volume {vol}  誤差 {out['candidates'][name]['err_db']}")
    # 對照組（不是候選）：棒子小鼓（Unruly 14" center hit，top＋btm 響弦麥克風）、沒有掃刷，刷點音量 = v1。
    # 用來確認 CLAP／LLM 在「刷子 vs 棒子／軍樂」這條軸上分得出來。
    ctl = AB / "sfz" / "ctl_sticks.sfz"
    ctl.parent.mkdir(parents=True, exist_ok=True)
    def ctl_text(v):
        L = ["// 對照組：棒子小鼓（Unruly Drums s14 center，top＋btm），無掃刷", "<control>",
             f"default_path={LIB.as_posix()}/", "<global>", "pitch_keytrack=0"]
        n = 8
        for mic, off in (("top", 0.0), ("btm", -3.0)):
            for i in range(1, n + 1):
                fs = _files(f"unruly_drums/Samples/s14/{mic}/rr*/s14_center_vl{i}_rr*.flac")
                lo, hi = 1 + (i - 1) * 127 // n, i * 127 // n
                L.append(f"<group> key={KEY_TAP} lovel={lo} hivel={hi} loop_mode=one_shot amp_veltrack=60 "
                         f"volume={v + off:.1f} seq_length={len(fs)}")
                L += [f"<region> sample={f} seq_position={k}" for k, f in enumerate(fs, 1)]
        return "\n".join(L) + "\n"
    ctl.write_text(ctl_text(0.0), encoding="utf-8")
    v = round(ref["tap"] - probe_levels(ctl, "ctl0", tmp)["tap"], 1)
    ctl.write_text(ctl_text(v), encoding="utf-8")
    out["control_sticks_volume"] = v
    (AB / "calibration.json").write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    return out


# ───────────────────────── A/B ─────────────────────────

def _filter_keys(mf, idx: int, keys: set[int]):
    jr = _jr()
    trk = [(t, m) for t, m in mf.tracks[idx]
           if not (m[0] & 0xF0 in (0x80, 0x90) and m[1] not in keys)]
    tracks = list(mf.tracks)
    tracks[idx] = trk
    return jr.MidiFile(tpb=mf.tpb, tracks=tracks)


def variants() -> dict[str, Path]:
    v = {"v1": V1_SFZ}
    # 診斷用：v1 原樣本，只把 key 25 補上（定稿的 brush_jazz.sfz 只有 key=24，key 25 的 98 個掃刷是無聲的）
    fix = AB / "sfz" / "v1_key25fix.sfz"
    fix.parent.mkdir(parents=True, exist_ok=True)
    t = V1_SFZ.read_text(encoding="utf-8").replace("<group> key=24 ", "<group> lokey=24 hikey=25 ")
    t = t.replace("default_path=../../_assets/lib/", "default_path=" + (LIB.as_posix() + "/"))
    fix.write_text(t, encoding="utf-8")
    v["v1_key25fix"] = fix
    if (AB / "sfz" / "ctl_sticks.sfz").exists():
        v["ctl_sticks"] = AB / "sfz" / "ctl_sticks.sfz"
    for n in CANDIDATES:
        p = SFZ_DIR / f"brush_v2_{n}.sfz"
        if p.exists():
            v[n] = p
    return v


def seg(x: np.ndarray, pad: float = 0.0) -> np.ndarray:
    return x[int((SEG[0] - pad) * SR): int((SEG[1] + pad) * SR)]


def norm_lufs(x: np.ndarray, target: float) -> np.ndarray:
    return x * 10 ** ((target - lufs(x)) / 20)


def mix_with_final(brush_stem: np.ndarray, cfg: dict, out: Path, other_stems: dict) -> np.ndarray:
    """複製 jazz_render.render() 的尾段：乾聲加總 → 殘響 send → -20 LUFS → bus → target LUFS。"""
    jr = _jr()
    rv = cfg.get("reverb", {})
    sends = {t["name"]: float(t.get("reverb_send", 0.0)) for t in cfg["tracks"]}
    stems = dict(other_stems)
    stems["brush"] = brush_stem
    n = max(len(x) for x in stems.values())
    dry = sum(jr._fit(x, n) for x in stems.values())
    send = sum(jr._fit(x, n) * sends[k] for k, x in stems.items())
    ir = jr._bgm.reverb_ir(np.random.default_rng(int(rv.get("seed", 7))), SR, t60_low=float(rv.get("t60_low", 2.2)),
                           t60_high=float(rv.get("t60_high", 1.0)), predelay=float(rv.get("predelay", 0.025)))
    wet = jr.convolve_reverb(send, ir, SR, use_ffmpeg=rv.get("engine", "ffmpeg") == "ffmpeg")
    wet *= 10 ** (float(rv.get("wet_db", 0.0)) / 20)
    pre = jr._fit(dry, len(wet)) + wet
    lv = np.max(np.abs(pre), axis=1)
    nz = np.where(lv > 10 ** (-80 / 20))[0]
    if nz.size:
        pre = pre[: min(len(pre), nz[-1] + int(0.5 * SR))]
    pre *= 10 ** ((-20.0 - lufs(pre)) / 20)
    bus = cfg.get("bus", {})
    target = float(cfg.get("target_lufs", -16.0))
    comp = bus.get("compressor", "")
    lim = float(bus.get("limit_db", -1.0))
    y = jr.bus_process(pre, comp, target + 20.0, lim, out, SR)
    err = target - lufs(y)
    if abs(err) > 0.3:
        y = jr.bus_process(pre, comp, target + 20.0 + err, lim, out, SR)
    return y


def process_brush(raw: np.ndarray, tc: dict, gain_db: float | None = None, eq=None) -> np.ndarray:
    jr = _jr()
    x = jr.filt(raw, tc.get("hpf_hz", 0), tc.get("lpf_hz", 0), SR)
    x = jr.apply_eq(x, tc.get("eq") if eq is None else eq, SR)
    return jr.pan_gain(x, tc.get("pan", 0.0), tc["gain_db"] if gain_db is None else gain_db)


def cmd_ab(a) -> dict:
    jr = _jr()
    cfg = json.loads(CONFIG.read_text(encoding="utf-8"))
    tc = next(t for t in cfg["tracks"] if t["name"] == "brush")
    mf = jr.read_smf(MIDI)
    bi = jr.find_track(mf, "brush")
    notes = mf.notes(bi)
    tail = float(cfg.get("tail_sec", 5.0))
    mid = AB / "midi"
    mid.mkdir(parents=True, exist_ok=True)
    jr.write_smf(mid / "brush_all.mid", jr.split_track(mf, bi, tail_sec=tail))
    jr.write_smf(mid / "brush_taps.mid", jr.split_track(_filter_keys(mf, bi, {KEY_TAP}), bi, tail_sec=tail))
    jr.write_smf(mid / "brush_sweeps.mid", jr.split_track(_filter_keys(mf, bi, {KEY_SWEEP, KEY_SWEEP2}), bi, tail_sec=tail))
    others = {k: jr.load_wav(FINAL / "stems" / f"{k}.wav", SR) for k in ("trumpet", "piano", "bass", "hihat")}
    taps = [n for n in notes if n[2] == KEY_TAP and SEG[0] <= n[0] < SEG[1]]
    sweeps = [n for n in notes if n[2] in (KEY_SWEEP, KEY_SWEEP2) and SEG[0] <= n[0] < SEG[1]]
    res = {"segment_s": SEG, "midi": str(MIDI.relative_to(PROJ)), "taps_in_segment": len(taps),
           "sweeps_in_segment": len(sweeps), "variants": {}}

    # 檢查：用定稿分軌（含定稿 brush.wav）走這裡的混音流程，應與定稿 mix.wav 幾乎一樣
    chk = mix_with_final(jr.load_wav(FINAL / "stems" / "brush.wav", SR), cfg, AB / "_check_final_remix.wav", others)
    ref = jr.load_wav(FINAL / "mix.wav", SR)
    n = min(len(chk), len(ref))
    res["remix_check_residual_db"] = round(10 * np.log10(np.sum((chk[:n] - ref[:n]) ** 2) / np.sum(ref[:n] ** 2)), 1)
    print("定稿重混殘差", res["remix_check_residual_db"], "dB（越負越接近）")

    for name, sfz in variants().items():
        if a.only and name not in a.only:
            continue
        d = AB / name
        d.mkdir(parents=True, exist_ok=True)
        raw = render_sfz(sfz, mid / "brush_all.mid", d / "brush_raw.wav")
        raw_t = render_sfz(sfz, mid / "brush_taps.mid", d / "taps_raw.wav")
        raw_s = render_sfz(sfz, mid / "brush_sweeps.mid", d / "sweeps_raw.wav")
        r: dict = {"sfz": str(sfz)}
        r["taps"] = hit_table(raw_t.mean(axis=1), SR, [n[0] for n in taps])
        r["sweeps"] = sweep_table(raw_s.mean(axis=1), SR, sweeps)
        r["band_ring_3_8k"] = band_ring_profile(raw_t.mean(axis=1), SR, [n[0] for n in taps])
        st = process_brush(raw, tc)                      # 與 v1 同 gain_db（-1），已校準為同音量 → 同條件比音色
        bseg = seg(st)
        r["stem_segment"] = {"lufs": round(lufs(bseg), 2), **_spec(bseg)}
        r["sweep_to_tap_lufs_db"] = round(lufs(seg(raw_s)) - lufs(seg(raw_t)), 2)
        jr.write_float(d / "brush_seg.wav", norm_lufs(bseg, -23.0), SR)
        for k, x in (("taps_seg", raw_t), ("sweeps_seg", raw_s)):
            if np.max(np.abs(seg(x))) > 1e-7:
                jr.write_float(d / f"{k}.wav", norm_lufs(seg(process_brush(x, tc)), -23.0), SR)
        drums = jr._fit(st, max(len(st), len(others["hihat"]))) + jr._fit(others["hihat"], max(len(st), len(others["hihat"])))
        jr.write_float(d / "drums_seg.wav", norm_lufs(seg(drums), -23.0), SR)
        mix = mix_with_final(st, cfg, d / "mix_full.wav", others)
        ms = seg(mix)
        jr.write_float(d / "mix_seg.wav", ms, SR)
        r["mix_segment"] = {"lufs": round(lufs(ms), 2), "brush_minus_mix_lufs": round(lufs(seg(st)) - lufs(seg(jr._fit(mix, len(st)))), 2)}
        # 建議音量（再 -3 dB）的整首混音也存一份給人耳聽
        mix2 = mix_with_final(process_brush(raw, tc, tc["gain_db"] - 3.0), cfg, d / "mix_full_minus3.wav", others)
        jr.write_float(d / "mix_seg_minus3.wav", seg(mix2), SR)
        res["variants"][name] = r
        print(f"{name:12s} taps rise {r['taps']['rise_ms']} ms  ring30 {r['taps']['ring30_ms']} ms  "
              f"tail(3-8k) {r['band_ring_3_8k']['tail_ms_minus30']} ms  stem {r['stem_segment']}")
    old = AB / "ab_metrics.json"
    if a.only and old.exists():
        prev = json.loads(old.read_text(encoding="utf-8"))
        prev["variants"].update(res["variants"])
        res = {**prev, **{k: v for k, v in res.items() if k != "variants"}, "variants": prev["variants"]}
    old.write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    return res


def _spec(x: np.ndarray) -> dict:
    m = x.mean(axis=1)
    f = np.fft.rfftfreq(len(m), 1 / SR)
    p = np.abs(np.fft.rfft(m)) ** 2
    tot = p.sum() + 1e-30
    return {"centroid_hz": round(float((f * p).sum() / tot)), "band3_8k_pct": round(100 * float(p[(f >= 3000) & (f < 8000)].sum() / tot), 1),
            "band200_1k_pct": round(100 * float(p[(f >= 200) & (f < 1000)].sum() / tot), 1)}


# ───────────────────────── 量測 ─────────────────────────

def _env(x: np.ndarray, win: int) -> np.ndarray:
    return np.sqrt(np.convolve(x * x, np.ones(win) / win, mode="same") + 1e-20)


def _band(x: np.ndarray, sr: int, lo: float = 3000, hi: float = 8000) -> np.ndarray:
    from scipy.signal import butter, sosfiltfilt
    return sosfiltfilt(butter(4, [lo, hi], btype="band", fs=sr, output="sos"), x)


def hit_table(mono: np.ndarray, sr: int, onsets: list[float]) -> dict:
    """刷點（只渲染 key 38）逐個量：
    rise_ms：1 ms 包絡從 10% 到峰值的時間（越短越「啪」、越像棒子）；
    attack15_frac：起音後 15 ms 能量占前 400 ms 的比例（越高越尖）；
    ring20/30_ms：3–8 kHz（響弦帶）5 ms 包絡從峰值掉 20/30 dB 的時間（越長越「嗡」）；
    band3_8k_frac：前 400 ms 頻譜中 3–8 kHz 能量比例。"""
    bx = _band(mono, sr)
    rows = []
    for t0 in onsets:
        a, b = int((t0 - 0.01) * sr), int((t0 + 0.45) * sr)
        x = mono[a:b]
        if len(x) < 0.3 * sr or np.max(np.abs(x)) < 1e-6:
            continue
        e = _env(x, int(0.001 * sr))
        ip = int(np.argmax(e[: int(0.12 * sr)]))
        pk = e[ip]
        i10 = int(np.argmax(e[: ip + 1] > 0.1 * pk))
        s = x[i10: i10 + int(0.4 * sr)]
        E = np.cumsum(s ** 2)
        be = _env(bx[a:b], int(0.005 * sr))[i10:]
        bp = int(np.argmax(be[: int(0.12 * sr)]))
        aft = be[bp:]
        def below(db):
            k = np.where(aft < be[bp] * 10 ** (-db / 20))[0]
            return (k[0] if k.size else len(aft)) / sr * 1000
        sp = np.abs(np.fft.rfft(s * np.hanning(len(s)))) ** 2
        f = np.fft.rfftfreq(len(s), 1 / sr)
        rows.append([(ip - i10) / sr * 1000, E[int(0.015 * sr)] / (E[-1] + 1e-20), below(20), below(30),
                     sp[(f >= 3000) & (f < 8000)].sum() / sp.sum(), (f * sp).sum() / sp.sum()])
    if not rows:
        return {"n": 0}
    m = np.median(np.array(rows), axis=0)
    return {"n": len(rows), "rise_ms": round(float(m[0]), 1), "attack15_frac": round(float(m[1]), 3),
            "ring20_ms": round(float(m[2])), "ring30_ms": round(float(m[3])), "band3_8k_frac": round(float(m[4]), 3),
            "centroid_hz": round(float(m[5]))}


def band_ring_profile(mono: np.ndarray, sr: int, onsets: list[float]) -> dict:
    """所有刷點的 3–8 kHz 包絡（dB）對齊起音後平均，量平均尾巴掉 20／30 dB 所需時間。"""
    bx = _band(mono, sr)
    segs = []
    for t0 in onsets:
        a = int((t0 - 0.01) * sr)
        y = _env(bx[a: a + int(0.6 * sr)], int(0.005 * sr))
        if len(y) == int(0.6 * sr):
            segs.append(20 * np.log10(y))
    if not segs:
        return {}
    p = np.mean(segs, axis=0)
    ip = int(np.argmax(p[: int(0.12 * sr)]))
    def t(db):
        k = np.where(p[ip:] < p[ip] - db)[0]
        return round(float((k[0] if k.size else len(p) - ip) / sr * 1000))
    return {"tail_ms_minus20": t(20), "tail_ms_minus30": t(30), "peak_db": round(float(p[ip]), 1)}


def sweep_table(mono: np.ndarray, sr: int, sweeps: list) -> dict:
    """掃刷（只渲染 key 24/25）：每刷 [起音+0.1 s, 起音+長度] 的頻譜重心、3–8k／200–1k 占比、20 ms 包絡起伏。"""
    rows = []
    for t0, dur, _k, _v in sweeps:
        x = mono[int((t0 + 0.1) * sr): int((t0 + dur) * sr)]
        if len(x) < 0.3 * sr or np.max(np.abs(x)) < 1e-7:
            rows.append([np.nan] * 4)
            continue
        sp = np.abs(np.fft.rfft(x * np.hanning(len(x)))) ** 2
        f = np.fft.rfftfreq(len(x), 1 / sr)
        e = 20 * np.log10(_env(x, int(0.02 * sr))[:: int(0.02 * sr)])
        rows.append([(f * sp).sum() / sp.sum(), sp[(f >= 3000) & (f < 8000)].sum() / sp.sum(),
                     sp[(f >= 200) & (f < 1000)].sum() / sp.sum(), float(np.std(np.diff(e)))])
    a = np.array(rows, dtype=float)
    ok = ~np.isnan(a[:, 0])
    m = np.nanmedian(a, axis=0)
    return {"n": int(len(rows)), "sounding": int(ok.sum()), "centroid_hz": round(float(m[0])),
            "band3_8k_frac": round(float(m[1]), 3), "band200_1k_frac": round(float(m[2]), 3),
            "env_jitter_db": round(float(m[3]), 2)}


# ───────────────────────── 聽音（WSL venv） ─────────────────────────

def _maybe_wsl(argv: list[str]) -> None:
    if os.name != "nt" or os.environ.get("LISTEN_NO_WSL"):
        return
    try:
        import torch  # noqa: F401
        import laion_clap  # noqa: F401
        return
    except ImportError:
        pass
    import listen as L
    cmd = " ".join(["cd", L._q(L._to_wsl_path(str(REPO))), "&&", L.WSL_PY, L._q(L._to_wsl_path(__file__))] + [L._q(x) for x in argv])
    sys.exit(subprocess.run(["wsl", "-e", "bash", "-lc", cmd]).returncode)


def clap_windows(L, path: Path, prompts: list[str], window: float = 10.0) -> dict:
    """每 10 秒窗各自算 CLAP（不平均 embedding），看差值的窗間變異，判斷版本間差距是否大於雜訊。"""
    import torch
    m = L._load_clap()
    y = L.load_audio(str(path), sr=48000)
    step = int(window * 48000)
    ch = [y[i: i + step] for i in range(0, len(y) - step + 1, step)]
    ch = np.stack(ch).astype(np.float32)
    with torch.inference_mode():
        ae = m.get_audio_embedding_from_data(x=ch, use_tensor=False)
        te = m.get_text_embedding(prompts, use_tensor=False)
    ae = ae / np.linalg.norm(ae, axis=1, keepdims=True)
    te = te / np.linalg.norm(te, axis=1, keepdims=True)
    S = ae @ te.T
    npos = len(POS_PROMPTS)
    dm = S[:, 0] - S[:, npos]
    da = S[:, :npos].mean(1) - S[:, npos:].mean(1)
    return {"n": int(len(ch)), "diff_main": [round(float(v), 4) for v in dm],
            "diff_main_mean": round(float(dm.mean()), 4), "diff_main_sd": round(float(dm.std(ddof=1)), 4),
            "diff_mean_mean": round(float(da.mean()), 4), "diff_mean_sd": round(float(da.std(ddof=1)), 4)}


def cmd_listen(a) -> dict:
    import listen as L
    names = [p.name for p in sorted(AB.iterdir()) if (p / "mix_seg.wav").exists()]
    if a.only:
        names = [n for n in names if n in a.only]
    out_p = AB / "listen.json"
    out = json.loads(out_p.read_text(encoding="utf-8")) if out_p.exists() else {}
    prompts = POS_PROMPTS + NEG_PROMPTS
    for n in names:
        o = out.setdefault(n, {})
        for kind in ("brush_seg", "taps_seg", "sweeps_seg", "drums_seg", "mix_seg"):
            f = AB / n / f"{kind}.wav"
            if not f.exists() or a.no_clap:
                continue
            s = L.clap_similarity(str(f), prompts)
            pos = [s[p] for p in POS_PROMPTS]
            neg = [s[p] for p in NEG_PROMPTS]
            w = clap_windows(L, f, prompts)
            o[kind] = {"clap": s, "diff_main": round(s[POS_PROMPTS[0]] - s[NEG_PROMPTS[0]], 4),
                       "diff_mean": round(float(np.mean(pos) - np.mean(neg)), 4), "windows": w}
            print(n, kind, o[kind]["diff_main"], o[kind]["diff_mean"], w["diff_main_mean"], "±", w["diff_main_sd"])
    if not a.no_llm:
        llm = L.AudioLLM("omni")
        for n in names:
            for kind in ("taps_seg", "drums_seg", "mix_seg"):
                if not (AB / n / f"{kind}.wav").exists():
                    continue
                ans = {}
                for q in LLM_QUESTIONS:
                    ans[q] = [{"start_s": round(t0, 1), "answer": llm.ask(y, q, max_new_tokens=20).strip()}
                              for t0, y in L.llm_windows(str(AB / n / f"{kind}.wav"), 0.0, 49.5, 16.5)]
                out[n].setdefault(kind, {})["llm"] = ans
                print(n, kind, {q[:25]: [w["answer"] for w in v] for q, v in ans.items()})
    out_p.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    return out


# ───────────────────────── 報告 ─────────────────────────

def cmd_report(a) -> str:
    m = json.loads((AB / "ab_metrics.json").read_text(encoding="utf-8"))
    li = json.loads((AB / "listen.json").read_text(encoding="utf-8")) if (AB / "listen.json").exists() else {}
    cal = json.loads((AB / "calibration.json").read_text(encoding="utf-8")) if (AB / "calibration.json").exists() else {}
    rows = ["| 版本 | CLAP 差（主句，solo／鼓組／整首） | CLAP 差（3 正 3 反平均，solo／鼓組／整首） | 刷點起音 rise ms | 刷點前 15ms 能量比 | 刷點 3–8k 尾巴 −30 dB ms | 刷點 3–8k 占比 | 掃刷重心 Hz | 掃刷 3–8k 占比 | 掃刷−刷點 LUFS | LLM 刷子/棒子（鼓組；整首） |",
            "|---|---|---|---|---|---|---|---|---|---|---|"]
    for n, r in m["variants"].items():
        l = li.get(n, {})
        def cl(k, key):
            return f"{l[k][key]:+.3f}" if k in l and key in l[k] else "–"
        def llm(k):
            q = LLM_QUESTIONS[0]
            v = l.get(k, {}).get("llm", {}).get(q)
            return "/".join(w["answer"].split()[0].strip(".").lower() if w["answer"] else "?" for w in v) if v else "–"
        t, s, b = r["taps"], r["sweeps"], r["band_ring_3_8k"]
        rows.append(f"| {n} | {cl('brush_seg','diff_main')} / {cl('drums_seg','diff_main')} / {cl('mix_seg','diff_main')} "
                    f"| {cl('brush_seg','diff_mean')} / {cl('drums_seg','diff_mean')} / {cl('mix_seg','diff_mean')} "
                    f"| {t['rise_ms']} | {t['attack15_frac']} | {b['tail_ms_minus30']} | {t['band3_8k_frac']} "
                    f"| {s['centroid_hz']} | {s['band3_8k_frac']} | {r['sweep_to_tap_lufs_db']} | {llm('drums_seg')}；{llm('mix_seg')} |")
    md = "# 鼓刷 v2 A/B 量測\n\n" + f"段落 {m['segment_s']}（bars 36–51，鋼琴獨奏），MIDI {m['midi']}；刷點 {m['taps_in_segment']}、掃刷 {m['sweeps_in_segment']}。\n\n"
    md += f"定稿重混檢查殘差 {m.get('remix_check_residual_db')} dB。\n\n" + "\n".join(rows) + "\n"
    if cal:
        md += "\n## 校準\n\n```\n" + json.dumps(cal, ensure_ascii=False, indent=1) + "\n```\n"
    (AB / "report.md").write_text(md, encoding="utf-8")
    print(md)
    return md


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] == "listen":
        _maybe_wsl(argv)
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    for n in ("build", "ab", "listen", "report", "all"):
        s = sub.add_parser(n)
        s.add_argument("--only", nargs="*")
        if n in ("listen", "all"):
            s.add_argument("--no-llm", action="store_true")
            s.add_argument("--no-clap", action="store_true")
    a = ap.parse_args(argv)
    if a.cmd == "all":
        cmd_build(a); cmd_ab(a)
        r = subprocess.run([sys.executable, __file__, "listen"] + (["--no-llm"] if a.no_llm else []))
        if r.returncode:
            return r.returncode
        cmd_report(a)
        return 0
    {"build": cmd_build, "ab": cmd_ab, "listen": cmd_listen, "report": cmd_report}[a.cmd](a)
    return 0


if __name__ == "__main__":
    sys.exit(main())
