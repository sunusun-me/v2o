#!/usr/bin/env python3
"""v2o nightbench：基线取 Nemotron 日常初稿、选题分层+热度权重、免费模型过滤、tick 门控、续跑/限流跳过/协议短板、报告领域判定（不联网、临时目录）"""
import datetime, importlib.util, json, os, shutil, sys, tempfile, time, unittest
from unittest import mock

SKILL = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(SKILL, "scripts"))
NIGHT = datetime.datetime(2026, 12, 3, 23, 30)
NEMO = "nvidia/nemotron-3-ultra-550b-a55b:free"
DRAFT = "---\ntitle: x\n---\n## 知识点\n- **{tag}** [00:10] 内容\n"


def load_nb(**env):
    with mock.patch.dict(os.environ, env):
        spec = importlib.util.spec_from_file_location("nb_under_test", os.path.join(SKILL, "scripts", "v2o_nightbench.py"))
        m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(m)
    return m


def cand(i, plat="youtube", dom="技术/AI", mins=20, ch=None, lang="zh", views=None, likes=None, age=None, w=None):
    c = {"id": f"{plat}-v{i:02d}", "title": f"t{i}", "channel": ch or f"ch{i}", "minutes": mins, "domain": dom,
         "bucket": "短" if mins < 15 else ("中" if mins < 60 else "长"), "lang": lang, "platform": plat, "chars": 9000,
         "pop": {"views": views, "likes": likes, "comments": None, "shares": None, "favs": None,
                 "like_rate": (likes / views) if views and likes is not None else None, "share_rate": None, "age_days": age}}
    if w is not None:
        c["weight"] = w
    return c


class Base(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(prefix="v2o-nb-")
        self.addCleanup(shutil.rmtree, self.d, True)
        self.cache, self.state, self.vault = (os.path.join(self.d, x) for x in ("cache", "state", "vault"))
        for p in (self.cache, self.state, self.vault):
            os.makedirs(p)
        self.env = dict(V2O_CACHE=self.cache, V2O_STATE=self.state, V2O_VAULT=self.vault, V2O_INBOX="",
                        V2O_PAID_MODELS="", V2O_BENCH_RESULTS="", V2O_NB_MODELS="", V2O_NB_SET_SIZE="4")
        self.p = mock.patch.dict(os.environ, self.env)
        self.p.start()
        self.addCleanup(self.p.stop)

    def video(self, cid, title="How AI agents work", channel="c", mins=20, views=1000, chars=4000, base=NEMO, served=None,
              tag="基线要点"):
        """一条缓存视频；base=起草模型（写 drafts/*-draft.md + .meta.json，模拟真实运行），None=没有网关初稿。"""
        W = os.path.join(self.cache, cid)
        os.makedirs(W)
        json.dump({"title": title, "channel": channel, "duration_sec": mins * 60, "subtitle": {"lang": "en"}},
                  open(os.path.join(W, "ctx.json"), "w"))
        json.dump({"view_count": views, "like_count": views // 20, "upload_date": "20261101"}, open(os.path.join(W, "meta.json"), "w"))
        open(os.path.join(W, "transcript.md"), "w").write("[00:00] " + "字" * chars + "\n")
        if base:
            self.draft(W, base, served, tag)
        return W

    def draft(self, W, model, served=None, tag="基线要点", stamp="20261203-120000", meta=True):
        os.makedirs(os.path.join(W, "drafts"), exist_ok=True)
        open(os.path.join(W, "drafts", f"{stamp}-draft.md"), "w").write(DRAFT.format(tag=tag))
        if meta:
            json.dump({"model": model, "served": served, "stamp": stamp}, open(os.path.join(W, "drafts", f"{stamp}-draft.meta.json"), "w"))


class Selection(Base):
    def test_stratified_and_frozen(self):
        nb = load_nb()
        doms = ["技术/AI", "财经", "历史人文", "科学", "访谈对谈"]
        cs = [cand(i, dom=doms[i % 5], ch="same" if i < 6 else None, mins=[10, 30, 90][i % 3]) for i in range(20)]
        got = nb.pick_set(cs, 12)
        self.assertEqual(len(got), 12)
        self.assertEqual({c["domain"] for c in got}, set(doms))
        self.assertLessEqual(sum(c["channel"] == "same" for c in got), nb.CHANNEL_MAX)
        self.assertLessEqual(sum(c["bucket"] == "长" for c in got), nb.LONG_MAX)
        # 候选集只来自有 Nemotron 基线初稿的视频，随日常积累更新（不再永久冻结）
        self.video("youtube-a1"); self.video("youtube-a2", title="股票 投资"); self.video("youtube-nob", base=None)
        s1 = nb.get_set(self.state + "/nightbench", self.cache)
        self.assertEqual(sorted(v["id"] for v in s1["videos"]), ["youtube-a1", "youtube-a2"])
        self.video("youtube-a3", title="历史 王朝")
        s2 = nb.get_set(self.state + "/nightbench", self.cache)
        self.assertEqual(s2["n_base"], 3)
        self.assertIn("youtube-a3", [v["id"] for v in s2["videos"]])
        self.assertIn("weight", s1["videos"][0])

    def test_short_transcript_and_repo_skipped(self):
        nb = load_nb()
        self.video("youtube-ok"); self.video("youtube-short", chars=100)
        os.makedirs(os.path.join(self.cache, "github-x")); json.dump({}, open(os.path.join(self.cache, "github-x", "ctx.json"), "w"))
        self.assertEqual([c["id"] for c in nb.candidates(self.cache)], ["youtube-ok"])

    def test_classify(self):
        nb = load_nb()
        self.assertEqual(nb.classify({"title": "美股估值与利率"}), "财经")
        self.assertEqual(nb.classify({"title": "Claude agent coding"}), "技术/AI")
        self.assertEqual(nb.classify({"title": "随便聊聊"}), "其他")


class Baseline(Base):
    def test_only_nemotron_drafts_count(self):
        nb = load_nb()
        self.video("youtube-n1")                                         # 请求名就是 Nemotron
        self.video("youtube-n2", base="some-alias", served="nemotron-3-ultra-550b-a55b")  # 网关返回名不同但是它
        self.video("youtube-g1", base="grok-4.7-free", served="grok-4.7")  # 别的模型写的初稿不算
        self.assertEqual(sorted(c["id"] for c in nb.candidates(self.cache)), ["youtube-n1", "youtube-n2"])
        self.assertTrue(nb.is_baseline("NVIDIA/Nemotron-3-Ultra-550B-A55B"))
        self.assertFalse(nb.is_baseline("nvidia/nemotron-3.5-super-vl:free"))
        nb2 = load_nb(V2O_NB_BASELINE_ALIASES="nemo-ultra")
        self.assertTrue(nb2.is_baseline("nemo-ultra"))

    def test_claude_final_note_never_used(self):
        nb = load_nb()
        W = self.video("youtube-c1", tag="网关初稿")
        open(os.path.join(W, "note.md"), "w").write(DRAFT.format(tag="CLAUDE终稿"))  # 经 Claude 修稿/重写的终稿
        Wc = self.video("youtube-c2", base=None)                                     # 只有终稿、没有网关初稿
        open(os.path.join(Wc, "note.md"), "w").write(DRAFT.format(tag="CLAUDE终稿"))
        self.assertEqual([c["id"] for c in nb.candidates(self.cache)], ["youtube-c1"])
        root = self.state + "/nightbench"
        row = nb.baseline_row(root, self.cache, "youtube-c1")
        self.assertTrue(row["has_note"])
        self.assertIn("网关初稿", open(os.path.join(root, "baseline", "youtube-c1", "draft.md")).read())
        self.assertNotIn("CLAUDE", open(os.path.join(root, "baseline", "youtube-c1", "draft.md")).read())

    def test_legacy_draft_without_meta(self):
        nb = load_nb()
        W = self.video("youtube-l1", base=None)
        self.draft(W, None, meta=False)
        self.assertIsNone(nb.baseline_draft(W))  # 没有任何证据说是谁写的
        json.dump({"model": NEMO, "calls": [{"model": "nemotron-3-ultra-550b-a55b"}]}, open(os.path.join(W, "llm_log.json"), "w"))
        self.assertIsNotNone(nb.baseline_draft(W))  # 最近一次 llm_log 是 Nemotron
        json.dump({"model": "grok-4.7-free", "calls": []}, open(os.path.join(W, "llm_log.json"), "w"))
        self.assertIsNone(nb.baseline_draft(W))
        os.makedirs(self.state, exist_ok=True)
        ts = time.strftime("%Y-%m-%dT%H:%M:%S")
        open(os.path.join(self.state, "runs.jsonl"), "w").write(json.dumps({"ts": ts, "id": "youtube-l1", "model": NEMO, "llm_s": 80, "fix_rounds": 1}) + "\n")
        got = nb.baseline_draft(W)
        self.assertIsNotNone(got)  # runs.jsonl 说是 Nemotron
        self.assertEqual(got[1]["llm_s"], 80)
        row = nb.baseline_row(self.state + "/nightbench", self.cache, "youtube-l1")
        self.assertEqual((row["secs"], row["fin_rounds"]), (80, 1))  # 日常运行的耗时、修错轮数一起带上

    def test_not_enough_baseline_does_not_run(self):
        nb = load_nb(V2O_NB_MODELS="m1:free")
        self.video("youtube-b1"); self.video("youtube-b2"); self.video("youtube-x", base=None)
        root = self.state + "/nightbench"
        self.assertIn("等日常使用积累 Nemotron 基线（现有 2 条", nb.work(root, NIGHT, lambda *a: self.fail("不该跑")))
        self.assertIn("等日常使用积累 Nemotron 基线", nb.tick(["--now"]))
        self.assertIn("等日常使用积累 Nemotron 基线", nb.status(root))


class Weights(Base):
    def test_higher_popularity_wins_within_stratum(self):
        nb = load_nb()
        cs = nb.add_weights([cand(1, views=1000, likes=10), cand(2, views=1_000_000, likes=50_000)])
        self.assertGreater(cs[1]["weight"], cs[0]["weight"])
        self.assertEqual(nb.pick_set(cs, 1)[0]["id"], "youtube-v02")  # 同层只取 1 条：热度高的入选

    def test_cross_platform_normalized(self):
        nb = load_nb()
        cs = nb.add_weights([cand(1, views=10_000_000, likes=1), cand(2, views=20_000_000, likes=2),
                             cand(3, plat="bilibili", views=5_000, likes=500), cand(4, plat="bilibili", views=50, likes=1)])
        w = {c["id"]: c["weight_parts"]["views"] for c in cs}
        # B 站播放量远小于 YouTube，但它在本平台内是第一，分位与 YouTube 的第一相同
        self.assertEqual(w["bilibili-v03"], w["youtube-v02"])
        self.assertGreater(w["bilibili-v03"], w["youtube-v01"])

    def test_missing_fields_are_neutral(self):
        nb = load_nb()
        cs = nb.add_weights([cand(1), cand(2, views=100, likes=1), cand(3, views=10 ** 6, likes=10 ** 4)])
        self.assertTrue(all(v == 0.5 for v in cs[0]["weight_parts"].values()))
        self.assertGreater(cs[0]["weight"], cs[1]["weight"])  # 缺失不惩罚：中位，高于真实的低热度
        self.assertLess(cs[0]["weight"], cs[2]["weight"])

    def test_freshness_decay(self):
        nb = load_nb()
        cs = nb.add_weights([cand(1, views=100, likes=5, age=10), cand(2, views=100, likes=5, age=1500)])
        self.assertGreater(cs[0]["fresh"], cs[1]["fresh"])
        self.assertGreaterEqual(cs[1]["fresh"], nb.FRESH_FLOOR)

    def test_pop_raw_from_meta(self):
        nb = load_nb()
        r = nb.pop_raw({"view_count": 200, "like_count": 20, "repost_count": 4, "favorite_count": 3, "coin_count": 2,
                        "upload_date": "20261123"}, {}, today=datetime.date(2026, 12, 3))
        self.assertEqual((r["views"], r["favs"], r["age_days"]), (200, 5, 10))
        self.assertAlmostEqual(r["like_rate"], 0.1)
        self.assertIsNone(nb.pop_raw({}, {})["views"])


class Discover(Base):
    def test_free_only_paid_and_nontext_excluded(self):
        paid = os.path.join(self.d, "paid.json")
        json.dump({"models": ["deepseek-flash", "x:free"]}, open(paid, "w"))
        nb = load_nb(V2O_PAID_MODELS=paid)
        st = {}
        nb.discover(st, NIGHT, lister=lambda: [nb.BASELINE, "nemotron-3-ultra-550b-a55b", "grok-4.7-free", "deepseek-flash", "x:free",
                                                 "sora-2:free", "foo/bar:free", "gpt-4o"])
        self.assertEqual(sorted(st["models"]), ["foo/bar:free", "grok-4.7-free"])

    def test_recheck_after_days(self):
        nb = load_nb()
        st = {"models": {"a:free": {"status": "done", "done_at": NIGHT.timestamp() - 3 * 86400}}}
        nb.discover(st, NIGHT, lister=lambda: ["a:free"])
        self.assertEqual(st["models"]["a:free"]["status"], "done")
        st["models"]["a:free"]["done_at"] = NIGHT.timestamp() - 20 * 86400
        nb.discover(st, NIGHT, lister=lambda: ["a:free"])
        self.assertEqual(st["models"]["a:free"]["status"], "queued")

    def test_gateway_down_no_crash(self):
        nb = load_nb()
        st = {}
        nb.discover(st, NIGHT, lister=lambda: (_ for _ in ()).throw(OSError("refused")))
        self.assertIn("refused", st["discover_err"])


class Gate(Base):
    def test_window_and_cutoff(self):
        nb = load_nb()
        self.assertIsNone(nb.gate(NIGHT))
        self.assertIn("夜窗", nb.gate(datetime.datetime(2026, 12, 4, 7, 5)))
        self.assertIn("夜窗", nb.gate(datetime.datetime(2026, 12, 4, 15, 0)))
        self.assertIsNone(nb.gate(datetime.datetime(2026, 12, 4, 15, 0), force=True))
        ai = os.path.join(self.d, "inbox")
        os.makedirs(ai)
        open(os.path.join(ai, ".night_until"), "w").write("2026-12-05T07:00:00")
        self.assertIsNone(nb.gate(datetime.datetime(2026, 12, 4, 15, 0), ai))

    def test_v2o_running_blocks(self):
        nb = load_nb()
        os.makedirs(os.path.join(self.cache, ".lock"))
        open(os.path.join(self.cache, ".lock", "pid"), "w").write(str(os.getpid()))
        self.assertIn("v2o 正在跑", nb.gate(NIGHT))
        open(os.path.join(self.cache, ".lock", "pid"), "w").write("999999")  # 残留锁不算
        self.assertIsNone(nb.gate(NIGHT))

    def test_inbox_and_agent_work_block(self):
        inbox = os.path.join(self.d, "videos.md")
        open(inbox, "w").write("# 待处理视频\n\n- https://www.youtube.com/watch?v=abcdefghijk\n")
        nb = load_nb(V2O_INBOX=inbox)
        self.assertIn("收件箱", nb.gate(NIGHT))
        open(inbox, "w").write("# 待处理视频\n\n")
        ai = os.path.join(self.d, "inbox")
        for x in ("todo", "doing"):
            os.makedirs(os.path.join(ai, x))
        self.assertIsNone(nb.gate(NIGHT, ai))
        open(os.path.join(ai, "todo", "c.md"), "w").write("---\ncard: X\nstatus: new\n---\n")
        self.assertIn("新卡", nb.gate(NIGHT, ai))
        os.remove(os.path.join(ai, "todo", "c.md"))
        open(os.path.join(ai, "doing", "d.md"), "w").write("x")
        self.assertIn("施工卡", nb.gate(NIGHT, ai))
        os.remove(os.path.join(ai, "doing", "d.md"))
        open(os.path.join(ai, "v2o_queue.txt"), "w").write("https://x\n")
        self.assertIn("队列", nb.gate(NIGHT, ai))
        open(os.path.join(ai, ".v2o_fed"), "w").write(nb.night_key(NIGHT))
        self.assertIsNone(nb.gate(NIGHT, ai))


class Work(Base):
    def setUp(self):
        super().setUp()
        for i, t in enumerate(["AI agent", "美股 投资", "历史 王朝", "量子 物理"]):
            self.video(f"youtube-w{i}", title=t, channel=f"c{i}")
        self.rc = {}

    def runner(self, nb):
        def run(model, cid, root, cache):
            rc = self.rc.get(model, 0)
            W = os.path.join(root, "runs", nb.slug(model), cid)
            os.makedirs(W, exist_ok=True)
            row = {"model": model, "id": cid, "rc": rc, "secs": 5, "has_note": rc in (0, 2), "points": 10, "coverage": 1,
                   "depth": 100, "ground": 0, "verbose": 0, "fin_rounds": 1, "issues": 0, "err": ""}
            json.dump(row, open(os.path.join(W, "row.json"), "w"))
            return row
        return run

    def test_candidates_with_busy_skip_and_resume(self):
        nb = load_nb(V2O_NB_MODELS="m1:free,m2:free")
        root, run = self.state + "/nightbench", None
        run = self.runner(nb)
        self.rc["m1:free"] = 6  # 限流：本夜跳过 m1，换 m2
        out = nb.work(root, NIGHT, run)
        self.assertIn("m1:free", out)
        self.assertIn("busy", out)
        out = nb.work(root, NIGHT, run)
        self.assertIn("m2:free", out)
        st = json.load(open(root + "/state.json"))
        self.assertEqual(st["models"]["m1:free"]["skip_night"], nb.night_key(NIGHT))
        self.assertFalse(os.path.exists(f"{root}/runs/{nb.slug('m1:free')}/youtube-w0/row.json"))  # 限流的那条不留结果
        for _ in range(3):
            nb.work(root, NIGHT, run)
        st = json.load(open(root + "/state.json"))
        self.assertEqual(st["models"]["m2:free"]["status"], "done")
        self.assertFalse(os.path.isdir(os.path.join(root, "runs", nb.slug(nb.BASELINE))))  # 基线从不单独跑
        self.assertIn("今晚没有可跑的", nb.work(root, NIGHT, run))  # m1 本夜被跳过
        self.rc["m1:free"] = 0
        tomorrow = NIGHT + datetime.timedelta(days=1)
        self.assertIn("m1:free", nb.work(root, tomorrow, run))  # 第二晚续跑
        self.assertTrue(os.path.exists(os.path.join(self.vault, "_v2o", "模型效能报告.md")))

    def test_protocol_streak_ends_model(self):
        nb = load_nb(V2O_NB_MODELS="bad:free")
        root, run = self.state + "/nightbench", self.runner(nb)
        self.rc["bad:free"] = 1
        for _ in range(3):
            nb.work(root, NIGHT, run)
        st = json.load(open(root + "/state.json"))
        self.assertEqual(st["models"]["bad:free"]["status"], "done")
        self.assertIn("协议", st["models"]["bad:free"]["end_reason"])

    def test_gone_model_unusable(self):
        nb = load_nb(V2O_NB_MODELS="gone:free")
        root, run = self.state + "/nightbench", self.runner(nb)
        self.rc["gone:free"] = 7
        nb.work(root, NIGHT, run)
        self.assertEqual(json.load(open(root + "/state.json"))["models"]["gone:free"]["status"], "unusable")

    def test_set_fixed_per_challenger(self):
        nb = load_nb(V2O_NB_MODELS="m1:free,m2:free", V2O_NB_SET_SIZE="12")
        root, run = self.state + "/nightbench", self.runner(nb)
        self.assertIn("m1:free", nb.work(root, NIGHT, run))
        set1 = [v["id"] for v in json.load(open(root + "/state.json"))["models"]["m1:free"]["set"]]
        self.assertEqual(len(set1), 4)
        self.video("youtube-new", title="宇宙 物理", channel="cn")  # 白天又积累了一条 Nemotron 基线
        for _ in range(3):
            self.assertIn("m1:free", nb.work(root, NIGHT, run))
        st = json.load(open(root + "/state.json"))
        self.assertEqual([v["id"] for v in st["models"]["m1:free"]["set"]], set1)  # m1 整轮不变
        self.assertEqual(st["models"]["m1:free"]["status"], "done")
        self.assertIn("m2:free", nb.work(root, NIGHT, run))
        set2 = [v["id"] for v in json.load(open(root + "/state.json"))["models"]["m2:free"]["set"]]
        self.assertIn("youtube-new", set2)  # 新挑战者按当时的基线重选
        self.assertIn("对比集合", open(nb.report(root), encoding="utf-8").read())

    def test_lock_prevents_overlap(self):
        nb = load_nb()
        root = self.state + "/nightbench"
        held = nb.lock(root)
        self.addCleanup(held.close)
        self.assertIn("还在跑", nb.work(root, NIGHT, self.runner(nb)))
        self.assertIn("还在跑", nb.tick(["--now"]))


class Measure(Base):
    def test_measure_real_fixture_note(self):
        nb = load_nb()
        W = os.path.join(self.d, "w")
        shutil.copytree(os.path.join(SKILL, "tests", "fixture"), W)
        os.makedirs(os.path.join(W, "drafts"))
        shutil.copy(os.path.join(W, "good_note.md"), os.path.join(W, "drafts", "20261203-1-draft.md"))
        open(os.path.join(W, "note.md"), "w").write("---\ntitle: 修订后终稿\n---\n")  # 终稿不量
        json.dump({"calls": [{"retry_429": 1}, {"model": "served-x"}], "steps": [{"finalize_round": 1}]},
                  open(os.path.join(W, "llm_log.json"), "w"))
        r = nb.measure(W, "m", "vid", 0, 12)
        self.assertTrue(r["has_note"])
        self.assertGreater(r["points"], 0)
        self.assertGreater(r["depth"], 0)
        self.assertEqual((r["r429"], r["served"], r["fin_rounds"]), (1, "served-x", 1))
        self.assertTrue(os.path.exists(os.path.join(W, "row.json")))
        self.assertFalse(nb.measure(W, "m", "vid", 6, 3)["has_note"])  # 限流：不算
        shutil.rmtree(os.path.join(W, "drafts"))
        self.assertFalse(nb.measure(W, "m", "vid", 1, 3)["has_note"])  # 没按协议：没有初稿


class Report(Base):
    def test_domain_verdicts(self):
        nb = load_nb()
        root = self.state + "/nightbench"
        vids = [{"id": "a1", "domain": "技术/AI", "title": "x", "minutes": 20, "platform": "youtube"},
                {"id": "a2", "domain": "技术/AI", "title": "y", "minutes": 20, "platform": "youtube"},
                {"id": "b1", "domain": "财经", "title": "z", "minutes": 20, "platform": "youtube"}]
        nb.save(root + "/set.json", {"videos": vids})
        nb.save(root + "/state.json", {"models": {"c:free": {"status": "done", "busy_n": 1, "set": vids}}})
        good = dict(has_note=True, points=10, coverage=0.6, depth=90, ground=4, verbose=4, fin_rounds=2, issues=3, secs=100, rc=0)
        for cid in ("a1", "a2", "b1"):
            nb.save(f"{root}/baseline/{cid}/row.json", dict(good, id=cid))  # 缓存已清：沿用上次量过的基线
            open(f"{root}/baseline/{cid}/draft.md", "w").write(DRAFT.format(tag="基线要点"))
        better = dict(good, points=16, coverage=1.0, depth=130, ground=0, verbose=0, fin_rounds=1, issues=0, secs=60)
        for cid in ("a1", "a2"):
            nb.save(f"{root}/runs/c_free/{cid}/row.json", dict(better, id=cid))
        nb.save(f"{root}/runs/c_free/b1/row.json", dict(rc=1, has_note=False, id="b1", secs=30, issue_text=[]))
        out = nb.report(root)
        lat = json.load(open(root + "/latest.json"))["models"]["c:free"]
        self.assertEqual(lat["domains"]["技术/AI"]["verdict"], "擅长")
        self.assertEqual(lat["domains"]["财经"]["verdict"], "掉链子")
        self.assertIn("知识点数", lat["domains"]["技术/AI"]["strong"])
        self.assertTrue(out.endswith(os.path.join("_v2o", "模型效能报告.md")))
        txt = open(out, encoding="utf-8").read()
        self.assertIn("基线要点", txt)
        self.assertIn("掉链子", txt)


if __name__ == "__main__":
    unittest.main()
