import jazz_visual as jv
from comfy_client import build_prompt as graph_of, ClipJob, snap_length


def test_storyboard_shape():
    sb = jv.build_storyboard()
    shots = sb["shots"]
    assert 26 <= len(shots) <= 32
    for sec in sb["sections"]:
        assert 2 <= sec["n_shots"] <= 6
    ids = [s["id"] for s in shots]
    assert len(set(ids)) == len(ids)
    assert len({s["seed"] for s in shots}) == len(shots)
    # 分鏡總長對齊編曲計畫（~5 分鐘）
    assert 280 <= sb["total_music_sec"] <= 360


def test_music_timeline_contiguous():
    shots = jv.build_storyboard()["shots"]
    t = 0.0
    for s in shots:
        assert abs(s["music_start"] - t) < 0.05
        t += s["music_sec"]


def test_prompt_has_guards():
    for s in jv.build_storyboard()["shots"]:
        p = s["prompt"]
        assert "Never show any face" in p
        assert s["people"] in jv.PEOPLE and jv.PEOPLE[s["people"]] in p
        assert "no text" in p.lower() and "plain unmarked signs" in p
        assert "No music, no speech" in p
        assert "The shot opens directly on this framing." in p


def test_t2v_graph_and_length():
    s = jv.build_storyboard()["shots"][0]
    g = graph_of(ClipJob(prompt=s["prompt"], first_frame=None, seconds=s["gen_sec"], seed=s["seed"]))
    assert g["7"]["class_type"] == "MiniMaxH3ImageToVideo"
    assert "first_frame" not in g["7"]["inputs"]
    n = snap_length(s["gen_sec"])
    assert n % 17 == 5 and n / 24 >= jv.CLIP_SEC + jv.HEAD


def test_seed_for_attempts_distinct():
    s = {"seed": 7101}
    assert [jv.seed_for(s, a) for a in range(3)] == [7101, 8101, 9101]


def test_sample_times_skip_head():
    ts = jv.sample_times(12.96, 2.5)
    assert len(ts) == 3 and ts[0] == 2.5 and ts[-1] <= 12.66
    assert jv.sample_times(1.0, 2.5)[0] == 0.5


def test_ocr_hits_filter():
    items = [["A", 0.99], ["BAR", 0.9], ["~", 0.95], ["JAZZ", 0.3]]
    assert jv.ocr_hits(items) == [["BAR", 0.9]]


def test_verdict_priority():
    assert jv.verdict({}, {}) == ("ok", [])
    q, iss = jv.verdict({"ocr_hits": [["BAR", 0.9]]}, {})
    assert q == "review" and "BAR" in iss[0]
    q, iss = jv.verdict({"face_flag": True}, {"verdict": "ok", "issues": []})
    assert q == "ok" and iss == []
    q, _ = jv.verdict({}, {"verdict": "reject", "issues": ["face"]})
    assert q == "reject"


def test_ocr_hits_mirror_tag_not_counted():
    assert jv.ocr_hits([["[mirror] A", 0.9]]) == []
    assert jv.ocr_hits([["[mirror] EXIT", 0.9]]) == [["[mirror] EXIT", 0.9]]


# ---------- 演奏畫面版（jazz_visual_perf.py） ----------
import jazz_visual_perf as jp  # noqa: E402


def test_perf_storyboard_follows_sections():
    sb = jp.build_storyboard()
    secs, total = jp.load_sections()
    shots = sb["shots"]
    assert 28 <= len(shots) <= 36
    # 段落順序與 sections.json 一致，每段鏡頭首尾對齊段落秒數
    assert [s["id"] for s in sb["sections"]] == [s["name"] for s in secs]
    for sec in secs:
        mine = [s for s in shots if s["section"] == sec["name"]]
        assert mine, sec["name"]
        assert abs(mine[0]["music_start"] - sec["start_s"]) < 0.01
        assert abs(mine[-1]["music_end"] - sec["end_s"]) < 0.01
        assert all(s["music_sec"] <= jp.USABLE_MAX for s in mine)
    assert abs(shots[-1]["music_end"] - total) < 0.01
    t = 0.0
    for s in shots:
        assert abs(s["music_start"] - t) < 0.01
        t = s["music_end"]
    ids = [s["id"] for s in shots]
    assert len(set(ids)) == len(ids)
    assert len({s["seed"] for s in shots}) == len(shots)
    # 與氛圍版的 seed 區間不重疊
    assert not {s["seed"] for s in shots} & {s["seed"] for s in jv.build_storyboard()["shots"]}


def test_perf_n_shots_for():
    assert jp.n_shots_for(9.31) == 1
    assert jp.n_shots_for(10.4) == 1
    assert jp.n_shots_for(10.5) == 2
    assert jp.n_shots_for(55.05) == 6


def test_perf_camera_follows_lead():
    shots = jp.build_storyboard()["shots"]
    for sec in ("head_ab", "head_a2", "return", "coda"):
        assert any("trumpet" in s["instruments"] for s in shots if s["section"] == sec)
    for sec in ("intro", "piano_solo", "interlude"):
        mine = [s for s in shots if s["section"] == sec]
        assert sum("piano" in s["instruments"] for s in mine) * 2 > len(mine)
    theme2 = [s for s in shots if s["section"] == "theme2"]
    assert sum("harmon" in s["instruments"] for s in theme2) >= 2
    # 只有 theme2 用弱音器
    assert all("harmon" not in s["instruments"] for s in shots if s["section"] != "theme2")


def test_perf_prompt_guards():
    for s in jp.build_storyboard()["shots"]:
        p = s["prompt"]
        assert "Never show any face" in p and "do not resemble any real person" in p
        assert "no brand names" in p and "no logos" in p
        assert jp.PEOPLE[s["people"]] in p
        for ins in s["instruments"]:
            assert jp.INSTRUMENT_GUARD[ins] in p
        if "trumpet" in s["instruments"]:
            assert "not a saxophone" in p
        if "bass" in s["instruments"]:
            assert "not an electric bass guitar" in p
        if "drums" in s["instruments"]:
            assert "not drumsticks" in p
        assert "No music, no speech" in p


def test_perf_composition_only_for_16x9():
    p169 = jp.build_storyboard(1056, 608)["shots"][0]["prompt"]
    pwide = jp.build_storyboard(1280, 400)["shots"][0]["prompt"]
    assert jp.COMPOSITION in p169 and jp.COMPOSITION not in pwide


def test_perf_outputs_do_not_touch_original():
    assert jp.CLIPS != jv.CLIPS and jp.QC_DIR != jv.QC_DIR
    assert jp.CLIPS.name == "clips_perf"
