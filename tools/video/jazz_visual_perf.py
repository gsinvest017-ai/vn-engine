"""Kalliwoda 爵士三重奏影片「演奏畫面」版：三重奏＋鼓手正在演奏的鏡頭，取代 jazz_visual.py 的氛圍鏡頭。

用法（在 WT 根目錄）：
    python tools/video/jazz_visual_perf.py ratio-test [--size 1280x400]   # 寬比例試生 1 段
    python tools/video/jazz_visual_perf.py storyboard                      # 寫 P/visual/storyboard_perf.json
    python tools/video/jazz_visual_perf.py generate [--only id ...] [--regen id ...]
    python tools/video/jazz_visual_perf.py qc [--only id ...]              # → P/_render/qc_perf/auto_qc.json
    python tools/video/jazz_visual_perf.py report                          # → P/visual/clips_perf.json、contact_perf.png

和 jazz_visual.py 的差別：
- 鏡頭數依 sections.json 的實際秒數分配（每鏡 ≤ 可用長度），鏡頭跟著當下主奏的樂器走。
- 版面：成片上方是 1920×600（3.2:1）的寬帶，主體一律放畫面垂直方向中間帶。
- 每鏡標註出現的樂器，提示詞自動加上樂器防呆（小號≠薩克斯風、直立低音提琴≠電貝斯、刷子≠鼓棒）。
- 輸出全部另開檔名：storyboard_perf.json / _render/clips_perf/ / clips_perf.json / review_notes_perf.json，
  不覆蓋原本的氛圍鏡頭版。
"""
from __future__ import annotations

import argparse
import json
import math
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import jazz_visual as jv  # noqa: E402  — 共用 QC 工具（抽幀、Haar、OCR 過濾、判定）

WT = jv.WT
P = jv.P
VISUAL = P / "visual"
CLIPS = P / "_render" / "clips_perf"
QC_DIR = P / "_render" / "qc_perf"
SECTIONS_JSON = P / "arrangement" / "sections.json"

# 寬比例試生結論見 RATIO_NOTE；ratio-test 指令可重做
WIDTH, HEIGHT = 1280, 400
CLIP_SEC = 10.5
HEAD = 1.0             # 寬比例試生第 0 幀就已是指定構圖（沒有 16:9 版那段 2.5 秒全景開場），只留 1 秒緩衝
USABLE_MAX = 10.4      # snap_length(11.5 s) = 277 幀 = 11.54 s，扣 head 後約 10.54 s 可用
MAX_ATTEMPTS = 3
RATIO_NOTE = ("2026-12-03 試生 1280x400（3.2:1，seed 17201，perf_head_ab_01 提示詞）：構圖完整、主體不變形、"
              "沒有重複主體，第 0 幀就落在指定構圖；直接採用，剪接端只需等比放大到 1920x600、不必裁切。")

STYLE = ("Late-night jazz club performance, like a 1950s cool-jazz record session photographed on the "
         "bandstand. Shot on 35mm film, heavy film grain, almost monochrome: faded, strongly desaturated "
         "colors, only a faint hint of amber and cold teal, deep blacks, soft halation, haze of smoke in the "
         "stage light. Shallow depth of field. Very slow, gentle camera movement, no fast cuts, relaxed "
         "unhurried motion. Never show any face: the musicians stay anonymous, faces always out of frame, "
         "turned away or lost in pure black shadow, and they do not resemble any real person. "
         "No text, no letters, no numbers, no logos, no brand names or engravings on any instrument, "
         "plain unmarked drum heads, no signs, no posters, no music stands with sheet music, no watermark, "
         "no subtitles. Anatomically correct hands with five fingers.")

# 上方寬帶只看得到垂直方向中間約 56%（16:9 生成時），所以主體一律置中
COMPOSITION = ("Wide horizontal composition: the hands and the instrument sit in the middle horizontal band "
               "of the frame, centered vertically, with only dark empty space near the top and bottom edges.")

PEOPLE = {
    "hands": ("Tight framing on the hands and the instrument only: the musician's head, face and shoulders "
              "stay outside the frame for the whole shot."),
    "silhouette": ("The musician is a dark featureless silhouette against strong backlight, seen from behind "
                   "or from the back three-quarter, the head turned away and lost in black shadow; no face, "
                   "no facial features are ever visible, no other people."),
    "band": ("The musicians are small dark featureless silhouettes against hazy backlight, seen from the back "
             "of the dark room; no faces or facial features visible, no audience in focus."),
}

INSTRUMENT_GUARD = {
    "trumpet": ("The horn is a brass trumpet with three piston valves and a straight flared bell, "
                "not a saxophone, not a trombone."),
    "harmon": ("The trumpet has a metal harmon wah-wah mute pressed into its bell: a round polished metal "
               "mute with a small cup at its center, filling the bell opening."),
    "piano": "The piano is a black grand piano with black and white keys in the correct pattern.",
    "bass": ("The bass is a large upright acoustic double bass standing on its endpin, played by plucking "
             "the gut strings with the fingers, no bow; not an electric bass guitar."),
    "drums": ("The drummer holds wire jazz brushes, not drumsticks; a small jazz kit with a snare drum, "
              "hi-hat and ride cymbal."),
}

AUDIO = "quiet room tone of a small dark jazz club, faint air and soft rustle. No music, no speech, no voices."

# 各段：由誰主奏、伴奏怎麼打（jazz_arrange.PLAN）→ 鏡頭跟主奏走。
# 每鏡：(內容, 運鏡, 人物框法, [樂器], 一句話中文)
SHOTS: dict[str, list[tuple]] = {
    "intro": [
        ("A dim tiny jazz club stage seen from the dark back of the room: a black grand piano lit by one low "
         "amber lamp, an upright double bass and a small drum kit waiting in the shadows beside it, smoke "
         "drifting through the light", "Very slow push-in toward the stage.", "band", ["piano", "bass", "drums"],
         "遠景：昏暗小舞台，只有鋼琴一盞燈，bass 與鼓在暗處"),
        ("Close-up of two hands on the keys of a grand piano, softly pressing a slow quiet chord, warm amber "
         "lamp light on the ivory keys, the rest of the piano dissolving into darkness",
         "Static, extremely slow drift along the keyboard.", "hands", ["piano"], "鋼琴雙手按下輕柔和弦"),
        ("Inside an open grand piano: felt hammers rising and gently striking the steel strings, the golden "
         "cast-iron frame and brass tuning pins in dim warm light", "Macro, very slow push along the hammers.",
         "hands", ["piano"], "琴槌輕敲琴弦"),
    ],
    "head_ab": [
        ("Side close-up of a trumpet held horizontally: the right-hand fingers slowly pressing the three "
         "piston valves, polished brass catching warm amber stage light, deep black background",
         "Static, slow focus breathing.", "hands", ["trumpet"], "小號手指按活塞鍵（側面特寫）"),
        ("The flared bell of a trumpet in profile, pointing slightly to the right while being played, "
         "backlit by a hazy amber spotlight, smoke glowing around the rim", "Very slow lateral drift.",
         "hands", ["trumpet"], "小號喇叭口側影，逆光煙霧"),
        ("A trumpeter seen from behind on a small stage, playing the trumpet toward a single warm spotlight, "
         "his back and shoulders a black silhouette with a thin rim of light, smoke in the beam",
         "Static long lens, soft focus breathing.", "silhouette", ["trumpet"], "小號手背光剪影（背面）"),
        ("Close-up of fingers plucking the thick strings of an upright double bass with slow relaxed strokes, "
         "the strings vibrating, the warm wooden body glowing amber", "Slow tilt along the strings.",
         "hands", ["bass"], "低音提琴撥弦的手"),
        ("Wire jazz brushes sweeping slow circles on the white coated head of a snare drum, the second brush "
         "tapping lightly, the hi-hat soft in the background", "Static low angle.", "hands", ["drums"],
         "刷子在小鼓上畫圈"),
    ],
    "head_a2": [
        ("Low-angle macro of trumpet valves and fingers pressing them slowly, valve caps and slides glinting, "
         "warm amber light from the side, deep shadows", "Static, slow rack focus.", "hands", ["trumpet"],
         "小號活塞鍵與手指（低角度微距）"),
        ("Close-up of the left hand comping soft chords on the lower keys of a grand piano, the right hand "
         "resting lightly, warm lamp light", "Slow glide along the keyboard.", "hands", ["piano"],
         "鋼琴伴奏的左手和弦"),
        ("Wide view from the dark back of a small jazz club: on the low stage a trumpeter, a pianist at a "
         "black grand piano and an upright bass player perform together, all three backlit dark silhouettes "
         "in amber haze, the drummer barely visible behind them", "Very slow push-in.", "band",
         ["trumpet", "piano", "bass", "drums"], "三人同框遠景剪影"),
        ("Close-up of the trumpet bell while it is played, its polished brass reflecting the amber stage lamp "
         "with a soft lens flare, smoke curling past", "Very slow orbit around the bell.", "hands",
         ["trumpet"], "小號喇叭口特寫，燈光耀斑"),
    ],
    "piano_solo": [
        # 第 1 版俯拍把琴蓋名牌板拍進來，模型無視 no-logo 自己寫出仿品牌字 → 改成只拍琴鍵前緣、名牌板不入鏡
        ("Top-down view of two hands playing a flowing melody on the front edge of the keys of a grand piano, "
         "the right hand moving smoothly up the keyboard, warm lamp light. The frame is cropped tight on the "
         "front half of the keys and the hands; the fallboard and nameboard behind the keys are never in frame",
         "Slow glide following the right hand.",
         "hands", ["piano"], "鋼琴獨奏雙手（俯拍）"),
        ("Inside an open grand piano: a row of felt hammers rising and striking the strings in a rippling "
         "pattern, warm light on the golden frame", "Macro, slow push along the hammers.", "hands", ["piano"],
         "琴槌連續起落"),
        ("Close-up of fingers walking along the strings of an upright double bass, plucking a steady walking "
         "line, the left hand moving on the dark fingerboard", "Static, soft focus.", "hands", ["bass"],
         "bass walking 的雙手"),
        ("A wire jazz brush tapping and sliding on a large ride cymbal, the bronze cymbal shimmering in "
         "amber light, the snare drum soft in the background", "Static macro, slow focus pull.", "hands",
         ["drums"], "刷子打 ride cymbal"),
        ("Low angle along the keyboard of a grand piano from its end, fingers in soft focus pressing keys in "
         "a slow run, the lamp glowing behind, smoke in the air", "Static, slow rack focus from keys to hands.",
         "hands", ["piano"], "沿琴鍵低角度，手指跑句"),
    ],
    "interlude": [
        ("Close-up of a right hand playing a slow single-note melody on the keys of a grand piano in cold "
         "blue-grey light, deep shadows swallowing the rest of the keyboard. Low side angle at key level: only "
         "the keys and the hand are lit, the fallboard and nameboard behind the keys are never in frame",
         "Very slow drift.", "hands",
         ["piano"], "冷色光下鋼琴右手單音旋律"),
        ("The raised lid and strings of a black grand piano in darkness, a thin cold blue light sliding "
         "across the strings as hammers strike softly", "Slow lateral dolly.", "hands", ["piano"],
         "陰影中的琴弦與琴槌，冷光滑過"),
    ],
    "theme2": [
        ("Close-up of a trumpet bell fitted with a metal harmon mute, the polished mute catching a single cold "
         "blue-grey light, the trumpet played softly, darkness all around", "Very slow push-in.", "hands",
         ["trumpet", "harmon"], "小號裝 harmon 弱音器特寫，冷光"),
        ("Side close-up of fingers slowly pressing the valves of a trumpet that has a harmon mute in its bell, "
         "cold blue light from one side, deep shadows", "Static, slow focus pull.", "hands",
         ["trumpet", "harmon"], "裝弱音器的小號，手指按鍵"),
        ("A lone trumpeter seen from behind on an empty dark stage, playing a muted trumpet into one narrow "
         "cold blue spotlight, a black silhouette with a faint rim of light", "Static long lens.",
         "silhouette", ["trumpet", "harmon"], "空台上的小號手背影，藍色單一光束"),
        ("Wire jazz brushes moving in very slow circles on a snare drum in cold blue darkness, barely lit",
         "Static low angle.", "hands", ["drums"], "藍色暗處刷子慢慢畫圈"),
    ],
    "link": [
        ("A wire jazz brush tapping the closed hi-hat cymbals softly, the bronze edges catching the first "
         "returning warm light", "Static macro, slow drift.", "hands", ["drums"], "刷子輕點 hi-hat，暖光回來"),
    ],
    "return": [
        ("Side close-up of a trumpet being played, fingers pressing the valves, warm golden stage light "
         "returning on the brass, haze glowing", "Slow lateral drift.", "hands", ["trumpet"],
         "暖光下小號手指按鍵"),
        ("Wide view from the back of a small jazz club: trumpeter, pianist at a grand piano and upright bass "
         "player performing together as backlit silhouettes in warm golden haze", "Very slow pull-back.",
         "band", ["trumpet", "piano", "bass", "drums"], "暖色三人同框遠景剪影"),
        ("Close-up of a hand plucking the strings of an upright double bass in a relaxed two-beat feel, warm "
         "amber light on the wood", "Static, soft focus.", "hands", ["bass"], "bass two-feel 撥弦"),
        ("The trumpet bell in profile while being played, backlit by warm golden light, smoke glowing around "
         "the rim", "Very slow push-in.", "hands", ["trumpet"], "小號喇叭口側影，暖色逆光"),
    ],
    "coda": [
        ("Close-up of trumpet valves pressed very slowly, the fingers lingering, dim warm light fading",
         "Static, slow focus breathing.", "hands", ["trumpet"], "小號手指緩慢按鍵（漸慢）"),
        ("Close-up of two hands holding down a soft final chord on the keys of a grand piano, the sustain "
         "ringing, dim amber light", "Very slow drift.", "hands", ["piano"], "鋼琴雙手按住和弦"),
        ("Close-up of a hand on the strings of an upright double bass letting a low note ring, the strings "
         "still vibrating, dim light", "Static macro.", "hands", ["bass"], "bass 讓低音延長"),
        ("Wire jazz brushes making one last slow sweep across a snare drum, then coming to rest on the drum "
         "head, dim light", "Static low angle.", "hands", ["drums"], "刷子最後一次掃過後停下"),
        ("A trumpeter seen from behind holding a long last note, then slowly lowering the trumpet, a black "
         "silhouette against a dimming amber spotlight", "Static long lens.", "silhouette", ["trumpet"],
         "小號手背影吹完最後一音、放下小號"),
        ("Wide view of the small stage from the back of the dark club: the trio and drummer as faint "
         "silhouettes holding the final chord while the stage light slowly dims toward darkness",
         "Very slow pull-back, fading toward black.", "band", ["trumpet", "piano", "bass", "drums"],
         "遠景：最後延長和弦，舞台燈漸暗"),
    ],
}


def load_sections(path: Path = SECTIONS_JSON) -> tuple[list[dict], float]:
    d = json.loads(path.read_text(encoding="utf-8"))
    return d["sections"], float(d["total_s"])


def n_shots_for(sec_len: float, usable: float = USABLE_MAX) -> int:
    return max(1, math.ceil(sec_len / usable - 1e-9))


def build_prompt(look: str, camera: str, people: str, instruments: list[str], wide: bool) -> str:
    look = look.rstrip()
    look = look if look.endswith(".") else look + "."
    guards = " ".join(INSTRUMENT_GUARD[i] for i in instruments)
    visual = " ".join(x for x in ["The shot opens directly on this framing.", look, PEOPLE[people], guards] if x)
    parts = [STYLE, visual]
    if not wide:
        parts.append(COMPOSITION)
    parts += [camera, "Audio: " + AUDIO]
    return "\n\n".join(parts)


def base_seed(sec_idx: int, idx: int) -> int:
    return 17100 + sec_idx * 100 + idx


def build_storyboard(width: int = WIDTH, height: int = HEIGHT) -> dict:
    sections, total = load_sections()
    wide = width / height >= 2.3
    shots = []
    for si, sec in enumerate(sections):
        name = sec["name"]
        plan = SHOTS[name]
        start, end = float(sec["start_s"]), float(sec["end_s"])
        n = n_shots_for(end - start)
        if len(plan) != n:
            raise ValueError(f"{name}: 秒數 {end - start:.1f} 需要 {n} 鏡，SHOTS 寫了 {len(plan)} 鏡")
        per = (end - start) / n
        for i, (look, camera, people, instr, zh) in enumerate(plan, 1):
            t0 = start + per * (i - 1)
            shots.append({
                "id": f"perf_{name}_{i:02d}", "section": name, "section_zh": sec["label"],
                "lead": sec["lead"], "trumpet": sec.get("trumpet"),
                "music_start": round(t0, 3), "music_end": round(start + per * i, 3), "music_sec": round(per, 3),
                "desc_zh": zh, "look": look, "camera": camera, "people": people, "instruments": instr,
                "seed": base_seed(si, i), "gen_sec": CLIP_SEC + HEAD, "head": HEAD,
                "prompt": build_prompt(look, camera, people, instr, wide),
            })
    return {
        "project": "kalliwoda-jazz", "variant": "performance", "resolution": [width, height],
        "model": "MiniMax H3 t2v turbo", "total_music_sec": round(total, 3), "clip_sec": CLIP_SEC, "head": HEAD,
        "ratio_note": RATIO_NOTE,
        "sections": [{"id": s["name"], "zh": s["label"], "lead": s["lead"], "start_s": s["start_s"],
                      "end_s": s["end_s"], "n_shots": n_shots_for(s["end_s"] - s["start_s"])} for s in sections],
        "shots": shots,
        "notes": ["全部 t2v；剪接時從 head 秒之後取用。",
                  "成片上方 1920×600 寬帶：主體在垂直中間帶；16:9 片段裁掉上下各約 23%。",
                  "畫面只拍手、樂器、背影、剪影；禁止人臉、文字、品牌字。"],
    }


# ---------- 生成 ----------

def meta_path(sid: str) -> Path:
    return CLIPS / f"{sid}.meta.json"


def load_meta(sid: str) -> dict:
    try:
        return json.loads(meta_path(sid).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"attempt": 0, "history": []}


def generate(shots: list[dict], width: int, height: int, only: set[str] | None = None,
             regen: dict[str, str] | None = None, dest_dir: Path = CLIPS) -> list[dict]:
    from comfy_client import ClipJob, ComfyClient
    cl = ComfyClient()
    if not cl.ping():
        raise SystemExit("ComfyUI 沒有回應（http://127.0.0.1:8188）")
    dest_dir.mkdir(parents=True, exist_ok=True)
    regen = regen or {}
    log = []
    for sh in shots:
        sid = sh["id"]
        if only and sid not in only:
            continue
        mp4 = dest_dir / f"{sid}.mp4"
        meta = load_meta(sid)
        if sid in regen and mp4.exists():
            if meta["attempt"] + 1 >= MAX_ATTEMPTS:
                print(f"[skip] {sid} 已達 {MAX_ATTEMPTS} 次上限", flush=True)
                continue
            old = dest_dir / f"{sid}.a{meta['attempt']}.mp4"
            mp4.replace(old)
            meta["history"].append({"attempt": meta["attempt"], "file": old.name, "seed": meta.get("seed"),
                                    "reason": regen[sid] or "regen"})
            meta["attempt"] += 1
        if mp4.exists():
            continue
        seed = jv.seed_for(sh, meta["attempt"])
        prompt = sh["prompt"]
        (dest_dir / f"{sid}.prompt.txt").write_text(prompt + f"\n\n# seed={seed} size={width}x{height}\n",
                                                    encoding="utf-8")
        job = ClipJob(prompt=prompt, first_frame=None, seconds=sh["gen_sec"], width=width, height=height,
                      seed=seed, turbo=True, prefix=f"video/kalliwoda_perf/{sid}")
        t0 = time.time()
        for tries in range(3):
            try:
                cl.run(job, mp4)
                break
            except Exception as e:  # noqa: BLE001
                print(f"[err] {sid} try {tries + 1}: {str(e)[:300]}", flush=True)
                if tries == 2:
                    raise
                time.sleep(60)
        dt = time.time() - t0
        meta.update({"seed": seed, "gen_time_s": round(dt, 1), "size": [width, height]})
        if dest_dir == CLIPS:
            meta_path(sid).write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
        log.append({"id": sid, "seed": seed, "sec": round(dt, 1)})
        print(f"[ok] {sid} seed={seed} {dt:.0f}s", flush=True)
    return log


# ---------- QC ----------

def _ocr_batch(script: Path, batch: list[Path]) -> dict[str, list] | None:
    import subprocess
    try:
        out = subprocess.run([str(jv.OCR_PY), str(script), *map(str, batch)], capture_output=True, text=True,
                             encoding="utf-8", errors="replace", timeout=3600)
    except subprocess.TimeoutExpired:
        print(f"[ocr] 逾時：{batch[0].name} 等 {len(batch)} 張", flush=True)
        return None
    line = next((ln for ln in out.stdout.splitlines() if ln.startswith("@@JSON@@")), None)
    if line is None:
        print(f"[ocr] 失敗 rc={out.returncode}：{batch[0].name} 等 {len(batch)} 張\n{out.stderr[-800:]}", flush=True)
        return None
    return {Path(k).name: v for k, v in json.loads(line[8:]).items()}


def run_ocr(images: list[Path], workers: int = 3, batch: int = 8) -> dict[str, list]:
    """CPU 版 OCR 每張約 40–50 秒（含 2x 與鏡像兩遍）。小批平行跑，逐張以內容雜湊快取，
    重跑只補沒做過的；失敗的批次拆成單張再試一次，仍失敗才中止。"""
    import hashlib
    from concurrent.futures import ThreadPoolExecutor
    if not images:
        return {}
    QC_DIR.mkdir(parents=True, exist_ok=True)
    script = QC_DIR / "_ocr.py"
    script.write_text(jv.OCR_SCRIPT, encoding="utf-8")
    cache_path = QC_DIR / "ocr_cache.json"
    cache = json.loads(cache_path.read_text(encoding="utf-8")) if cache_path.exists() else {}
    digest = {p.name: hashlib.md5(p.read_bytes()).hexdigest() for p in images}
    todo = [p for p in images if digest[p.name] not in cache]
    print(f"[ocr] {len(images)} 張，快取命中 {len(images) - len(todo)}，待跑 {len(todo)}", flush=True)

    def save(found: dict[str, list]) -> None:
        for name, v in found.items():
            cache[digest[name]] = v
        cache_path.write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8")

    batches = [todo[i:i + batch] for i in range(0, len(todo), batch)]
    failed: list[Path] = []
    with ThreadPoolExecutor(max_workers=workers) as ex:
        for b, found in zip(batches, ex.map(lambda b: _ocr_batch(script, b), batches)):
            if found is None:
                failed += b
            else:
                save(found)
    for p in failed:
        found = _ocr_batch(script, [p])
        if found is None:
            raise RuntimeError(f"OCR 單張重試仍失敗：{p.name}")
        save(found)
    return {p.name: cache[digest[p.name]] for p in images}


def qc(shots: list[dict], n_frames: int = 4) -> dict:
    frames_dir = QC_DIR / "frames"
    per, imgs = {}, []
    for sh in shots:
        mp4 = CLIPS / f"{sh['id']}.mp4"
        if not mp4.exists():
            continue
        dur = jv.probe_duration(mp4)
        fr = jv.extract_frames(mp4, jv.sample_times(dur, sh["head"], n_frames), frames_dir)
        imgs += fr
        per[sh["id"]] = {"duration": round(dur, 3), "frames": [f.name for f in fr],
                         "faces": {f.name: jv.detect_faces(f) for f in fr}}
    ocr = run_ocr(imgs)
    for sid, d in per.items():
        d["ocr"] = {f: ocr.get(f, []) for f in d["frames"]}
        d["ocr_hits"] = [h for f in d["frames"] for h in jv.ocr_hits(ocr.get(f, []))]
        d["face_flag"] = any(d["faces"].values())
    path = QC_DIR / "auto_qc.json"
    merged = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    merged.update(per)
    path.write_text(json.dumps(merged, ensure_ascii=False, indent=1), encoding="utf-8")
    return per


# ---------- 報告 ----------

def contact_sheet(rows: list[dict], dest: Path, width: int, height: int, cols: int = 5, tw: int = 384) -> None:
    import cv2
    import numpy as np
    th = round(tw * height / width)
    band = round(tw * 600 / 1920)       # 成片上方 3.2:1 寬帶實際看得到的範圍
    y0 = (th - band) // 2
    cells = []
    for r in rows:
        f = QC_DIR / "frames" / r["frames"][len(r["frames"]) // 2] if r.get("frames") else None
        img = cv2.imread(str(f)) if f else None
        img = np.zeros((th, tw, 3), np.uint8) if img is None else cv2.resize(img, (tw, th), interpolation=cv2.INTER_AREA)
        if band < th:   # 寬帶外的區域壓暗，看得出裁切後剩什麼
            img[:y0] = (img[:y0] * 0.35).astype(np.uint8)
            img[y0 + band:] = (img[y0 + band:] * 0.35).astype(np.uint8)
            cv2.rectangle(img, (0, y0), (tw - 1, y0 + band), (90, 160, 200), 1)
        lab = np.full((24, tw, 3), 20, np.uint8)
        col = {"ok": (120, 200, 120), "fix": (60, 180, 230), "reject": (80, 80, 230)}.get(r["quality"], (200, 200, 200))
        cv2.putText(lab, f"{r['id'][5:]}  {r['quality']}  a{r['attempts']}", (6, 17), cv2.FONT_HERSHEY_SIMPLEX,
                    0.45, col, 1, cv2.LINE_AA)
        cells.append(np.vstack([lab, img]))
    while len(cells) % cols:
        cells.append(np.zeros_like(cells[0]))
    grid = np.vstack([np.hstack(cells[i:i + cols]) for i in range(0, len(cells), cols)])
    dest.parent.mkdir(parents=True, exist_ok=True)
    ok, buf = cv2.imencode(".png", grid)
    dest.write_bytes(buf.tobytes())


def report(sb: dict) -> list[dict]:
    auto = json.loads((QC_DIR / "auto_qc.json").read_text(encoding="utf-8"))
    mpath = VISUAL / "review_notes_perf.json"
    manual = json.loads(mpath.read_text(encoding="utf-8")) if mpath.exists() else {}
    rows = []
    for sh in sb["shots"]:
        sid = sh["id"]
        a = auto.get(sid)
        if a is None:
            continue
        meta = load_meta(sid)
        m = manual.get(sid, {})
        q, issues = jv.verdict(a, m)
        head = m.get("head", sh["head"])
        rows.append({
            "id": sid, "file": f"_render/clips_perf/{sid}.mp4", "section": sh["section"],
            "section_zh": sh["section_zh"], "lead": sh["lead"], "instruments": sh["instruments"],
            "desc": sh["look"], "desc_zh": sh["desc_zh"], "camera": sh["camera"], "duration": a["duration"],
            "head": head, "usable_sec": round(a["duration"] - head, 2), "music_start": sh["music_start"],
            "music_end": sh["music_end"], "music_sec": sh["music_sec"], "seed": meta.get("seed"),
            "attempts": meta.get("attempt", 0) + 1, "gen_time_s": meta.get("gen_time_s"),
            "size": meta.get("size", sb["resolution"]), "quality": q, "issues": issues,
            "note": m.get("note", ""), "frames": a["frames"],
        })
    (VISUAL / "clips_perf.json").write_text(json.dumps({"variant": "performance", "resolution": sb["resolution"],
                                                       "ratio_note": sb["ratio_note"], "clips": rows},
                                                      ensure_ascii=False, indent=1), encoding="utf-8")
    contact_sheet(rows, VISUAL / "contact_perf.png", *sb["resolution"])
    return rows


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["ratio-test", "storyboard", "generate", "qc", "report"])
    ap.add_argument("--only", nargs="*")
    ap.add_argument("--regen", nargs="*", help="換 seed 重生；可寫 id=原因")
    ap.add_argument("--size", default=None, help="ratio-test 用，例如 1280x400")
    a = ap.parse_args(argv)
    if a.cmd == "ratio-test":
        w, h = map(int, (a.size or "1280x400").split("x"))
        sb = build_storyboard(w, h)
        sh = next(s for s in sb["shots"] if s["id"] == "perf_head_ab_01")
        sh = dict(sh, id=f"ratio_{w}x{h}")
        generate([sh], w, h, dest_dir=CLIPS / "_ratio_test")
        return 0
    sb = build_storyboard()
    if a.cmd == "storyboard":
        VISUAL.mkdir(parents=True, exist_ok=True)
        (VISUAL / "storyboard_perf.json").write_text(json.dumps(sb, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"{len(sb['shots'])} shots, {sb['total_music_sec']}s, {sb['resolution']}")
    elif a.cmd == "generate":
        regen = dict((x.split("=", 1) + [""])[:2] for x in (a.regen or []))
        only = set(a.only or []) | set(regen) or None
        generate(sb["shots"], *sb["resolution"], only, regen)
    elif a.cmd == "qc":
        qc([s for s in sb["shots"] if not a.only or s["id"] in a.only])
    else:
        report(sb)
    return 0


if __name__ == "__main__":
    sys.exit(main())
