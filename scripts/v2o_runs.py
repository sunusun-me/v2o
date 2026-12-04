#!/usr/bin/env python3
"""运行记录：每条链接处理到终态时，往 $V2O_STATE/runs.jsonl 追加一行结构化 JSON（第三轮评审 #4）。

状态与缓存分家（2026-12-03 C2）：runs / outcome / canary 这些「丢了就没了」的历史放 V2O_STATE
（默认 ${XDG_DATA_HOME:-~/.local/share}/v2o），$V2O_CACHE 只留可重新下载的缓存。
旧版本放在 $V2O_CACHE 里的状态文件，第一次运行时由 migrate() 自动搬过去（目标已有则不覆盖）。
runs.jsonl 超过 ROTATE_LINES 行时，非当月的行按月归档到 runs-YYYY-MM.jsonl。

用法:
  v2o_runs.py stats   [runs.jsonl] [--days N]      漏斗、原因码 top、各阶段耗时、质量漂移（v2o stats 调它）
  v2o_runs.py backfill <缓存目录> [runs.jsonl]       用现有缓存回灌（默认写 $V2O_STATE/runs.jsonl）（source=backfill，只写还没记过的 id）
  v2o_runs.py revise  <目录>…                       统计 llm_log.json 里修订被守卫拒绝的原因分布

一行记录的字段：ts id url kind status code path stages[{stage,rc,s}] secs
  sub{kind,lang} duration_sec transcript_chars ytdlp model
  draft{kp,chars,over,under,ground,coverage} revise{result,guard} fix_rounds tokens_out source
  r429 r429_wait_s llm_s（2026-12-02 加：限流次数、限流等待秒数、模型调用总耗时，夜间吞吐调参用）
code 是枚举，未覆盖到的失败一律记 unknown——它的占比就是「不了解的失败」的比例。
"""
import collections, glob, json, os, re, shutil, statistics, subprocess, sys, time

CODES = {
    "ok": "成功", "dup": "重复跳过",
    "fetch_no_subs": "无字幕或字幕不完整", "fetch_download": "下载失败", "fetch_cookie": "cookie 过期或站点要求登录", "fetch_bad_url": "不是有效链接",
    "fetch_clone": "仓库克隆失败", "fetch_asr": "语音转写中断或失败", "fetch_other": "抓取其他失败",
    "gateway_down": "网关不可用（暂停）", "config": "网关配置错误（暂停）", "internal": "内部错误（暂停）",
    "claude_streak": "连续多条都要 Claude 重写（成本熔断，暂停）", "interrupted": "被中断（Ctrl-C）",
    "claude_failed": "Claude 兜底后仍未通过", "gateway_reject": "网关拒绝这一条（过长/审核），Claude 也没救回", "unknown": "未分类",
}
FETCH_CODE = {("video", 3): "fetch_no_subs", ("video", 4): "fetch_download", ("video", 5): "fetch_cookie", ("video", 2): "fetch_bad_url",
              ("repo", 2): "fetch_bad_url", ("repo", 4): "fetch_clone"}
_YTDLP = None
DRIFT_MIN = 10  # 漂移比较每半至少多少条实跑
ROTATE_LINES = 5000  # runs.jsonl 超过这么多行就把非当月的行按月归档
STATE_FILES = ("runs.jsonl", "outcome.jsonl", "outcome", "canary.jsonl")  # 从旧 $V2O_CACHE 迁出的状态


def cache_dir():
    return os.path.expanduser(os.environ.get("V2O_CACHE") or "~/.cache/v2o")


def state_dir():
    """状态目录：V2O_STATE > $XDG_DATA_HOME/v2o > ~/.local/share/v2o。只算路径，不碰文件系统（HOME 不存在也不报错）。"""
    s = os.environ.get("V2O_STATE")
    if s:
        return os.path.expanduser(s)
    return os.path.join(os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share"), "v2o")


def migrate(cache=None, state=None):
    """把旧版本放在缓存里的状态文件搬到状态目录。幂等：源不存在或目标已存在就跳过（不覆盖，旧文件原样保留）。
    返回搬走的名字列表；出错只打印，不影响处理本身。"""
    cache, state = cache or cache_dir(), state or state_dir()
    moved = []
    try:
        if os.path.realpath(cache) == os.path.realpath(state) or not os.path.isdir(cache):
            return moved
        names = list(STATE_FILES) + sorted(os.path.basename(p) for p in glob.glob(f"{glob.escape(cache)}/runs-????-??.jsonl"))
        for name in names:
            src, dst = os.path.join(cache, name), os.path.join(state, name)
            if not os.path.exists(src) or os.path.exists(dst):
                continue
            os.makedirs(state, exist_ok=True)
            try:
                os.replace(src, dst)
            except OSError:  # 跨文件系统：先完整复制到临时名，再改名、删源
                tmp = dst + ".migrating"
                (shutil.copytree if os.path.isdir(src) else shutil.copy2)(src, tmp)
                os.replace(tmp, dst)
                (shutil.rmtree if os.path.isdir(src) else os.remove)(src)
            moved.append(name)
        if moved:
            print(f"v2o: 运行历史已从 {cache} 迁到 {state}：{'、'.join(moved)}", file=sys.stderr)
    except Exception as e:
        print(f"v2o_runs: 状态迁移失败 {type(e).__name__}: {e}（旧文件原样保留）", file=sys.stderr)
    return moved


def archive_path(runs_file, month):
    root, ext = os.path.splitext(runs_file)
    return f"{root}-{month}{ext or '.jsonl'}"


def archives(runs_file):
    """已有的按月归档，按月份升序。"""
    root, ext = os.path.splitext(runs_file)
    return sorted(glob.glob(f"{glob.escape(root)}-[0-9][0-9][0-9][0-9]-[0-9][0-9]{ext or '.jsonl'}"))


def rotate(runs_file, limit=ROTATE_LINES, month=None):
    """超过 limit 行时，把非当月的行追加到 runs-YYYY-MM.jsonl，主文件只留当月（和无法解析的行）。返回归档行数。"""
    with open(runs_file, encoding="utf-8") as f:
        lines = f.readlines()
    if len(lines) <= limit:
        return 0
    month = month or time.strftime("%Y-%m")
    keep, arch = [], collections.defaultdict(list)
    for line in lines:
        try:
            m = str(json.loads(line).get("ts", ""))[:7]
        except (ValueError, AttributeError):
            m = ""
        (arch[m] if re.fullmatch(r"\d{4}-\d{2}", m) and m != month else keep).append(line)
    if not arch:
        return 0
    for m in sorted(arch):
        with open(archive_path(runs_file, m), "a", encoding="utf-8") as f:
            f.writelines(arch[m])
    tmp = runs_file + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.writelines(keep)
    os.replace(tmp, runs_file)
    return sum(len(v) for v in arch.values())


def ytdlp_version():
    global _YTDLP
    if _YTDLP is None:
        try:
            _YTDLP = subprocess.run(["yt-dlp", "--version"], capture_output=True, text=True, timeout=10).stdout.strip()
        except Exception:
            _YTDLP = ""
    return _YTDLP


def from_llm_log(L):
    """从 v2o_llm 的 llm_log.json 抽出可统计的字段。"""
    out = {"model": None, "draft": None, "revise": None, "fix_rounds": 0, "tokens_out": 0, "llm_note": None,
           "r429": 0, "r429_wait_s": 0, "llm_s": 0}
    for c in L.get("calls", []):
        out["model"] = c.get("model") or out["model"]
        out["tokens_out"] += ((c.get("usage") or {}).get("completion_tokens") or 0)
        if "retry_429" in c:
            out["r429"] += 1
            out["r429_wait_s"] += c.get("wait_s") or 0
        out["llm_s"] = round(out["llm_s"] + (c.get("elapsed_s") or 0), 1)
    for s in L.get("steps", []):
        if isinstance(s, dict):
            if "draft_lint" in s and isinstance(s.get("stats"), dict):
                st = s["stats"]
                out["draft"] = {"kp": st.get("knowledge_points"), "chars": st.get("body_chars"),
                                "over": st.get("over_n"), "under": st.get("under_n"),
                                "ground": st.get("ground_n"), "coverage": st.get("coverage")}
            if "revise" in s:
                out["revise"] = {"result": s["revise"], "guard": s.get("guard")}
            if "finalize_round" in s:
                out["fix_rounds"] = max(out["fix_rounds"], s["finalize_round"])
        elif isinstance(s, str):
            out["llm_note"] = s.split(":")[0][:20]
    return out


def base_fields(W):
    r = {"sub": None, "duration_sec": None, "transcript_chars": None}
    try:
        ctx = json.load(open(f"{W}/ctx.json", encoding="utf-8"))
        r["sub"], r["duration_sec"] = ctx.get("subtitle"), ctx.get("duration_sec")
    except Exception:
        pass
    if os.path.exists(f"{W}/transcript.md"):
        r["transcript_chars"] = len(open(f"{W}/transcript.md", encoding="utf-8", errors="replace").read())
    try:
        r.update(from_llm_log(json.load(open(f"{W}/llm_log.json", encoding="utf-8"))))
    except Exception:
        pass
    return r


def record(runs_file, **kw):
    """追加一行；任何异常都吞掉并返回 False——记录失败不能影响处理本身。"""
    try:
        W = kw.pop("W", "") or ""
        rec = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "id": os.path.basename(W.rstrip("/")) if W else None}
        if W and os.path.isdir(W):
            rec.update(base_fields(W))
        rec.update(kw)
        rec.setdefault("code", "unknown")
        if rec["code"] not in CODES:
            rec["code"] = "unknown"
        rec["ytdlp"] = ytdlp_version()
        os.makedirs(os.path.dirname(runs_file) or ".", exist_ok=True)
        with open(runs_file, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        try:
            rotate(runs_file)
        except Exception as e:
            print(f"v2o_runs: 归档失败 {type(e).__name__}: {e}", file=sys.stderr)
        return True
    except Exception as e:
        print(f"v2o_runs: 记录失败 {type(e).__name__}: {e}", file=sys.stderr)
        return False


def load(path, days=None, with_archives=False):
    """默认只读主文件；with_archives=True 时先按月份读归档（有 days 时只读覆盖到的月份）。"""
    rows = []
    cut = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(time.time() - days * 86400)) if days else ""
    files = [a for a in archives(path) if a[-13:-6] >= cut[:7]] if with_archives else []
    if os.path.exists(path):
        files.append(path)
    lines = []
    for fp in files:
        with open(fp, encoding="utf-8") as fh:
            lines += fh.readlines()
    for line in lines:
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if r.get("ts", "") >= cut:
            rows.append(r)
    return rows


def stats(rows):
    """返回给人看的多行文本。"""
    if not rows:
        return "还没有运行记录。"
    out = []
    live = [r for r in rows if r.get("source") != "backfill"]
    out.append(f"记录 {len(rows)} 条（实跑 {len(live)}，回灌 {len(rows) - len(live)}），"
               f"{rows[0].get('ts', '')[:10]} → {rows[-1].get('ts', '')[:10]}")
    c = collections.Counter(r.get("code", "unknown") for r in rows)
    cl = collections.Counter(r.get("code", "unknown") for r in live)
    out.append("\n原因码（全部 / 其中实跑）：")
    for k, n in c.most_common():
        out.append(f"  {n:4d}  {n / len(rows):5.1%}  实跑 {cl.get(k, 0):3d}  {k:15s} {CODES.get(k, '')}")
    fc = collections.Counter((r.get("code"), r.get("fail_class")) for r in rows if r.get("fail_class"))
    if fc:
        out.append("\n抓取失败归类（实跑才有）：")
        for (code, cls), n in fc.most_common():
            ex = next(r.get("fail_line", "") for r in reversed(rows) if r.get("fail_class") == cls and r.get("code") == code)
            out.append(f"  {n:4d}  {code:15s} {cls:16s} 例：{ex[:90]}")
    ok = [r for r in rows if r.get("code") == "ok"]
    if ok:
        p = collections.Counter(r.get("path") or "?" for r in ok)
        out.append("\n成功路径：" + "，".join(f"{k} {n}" for k, n in p.most_common()))
    st = collections.defaultdict(list)
    for r in live:
        for s in r.get("stages") or []:
            st[s["stage"]].append(s)
    if st:
        out.append("\n阶段（实跑）：      次数  非零退出  中位耗时")
        for k in ("dedupe", "fetch", "hy4", "claude_repair", "claude_rewrite"):
            if k in st:
                v = st[k]
                out.append(f"  {k:16s} {len(v):5d}  {sum(1 for s in v if s.get('rc')):7d}  "
                           f"{statistics.median(s.get('s', 0) for s in v):6.0f}s")
    rej = [r for r in rows if any((s.get("stage"), s.get("rc")) == ("hy4", 8) for s in r.get("stages") or [])]
    if rej:
        saved = sum(1 for r in rej if r.get("code") == "ok")
        out.append(f"\n网关拒绝的条目：{len(rej)}（Claude 接手成功 {saved}）")
    rv = collections.Counter((r.get("revise") or {}).get("result") for r in rows if r.get("revise"))
    if rv:
        out.append("\n修订：" + "，".join(f"{k} {n}" for k, n in rv.items()))
    out += throughput(live)
    out += drift(ok)
    models = collections.Counter(r.get("model") for r in rows if r.get("model"))
    if len(models) > 1:
        out.append("\n网关返回的模型：" + "，".join(f"{k} {n}" for k, n in models.most_common()))
    return "\n".join(out)


NIGHT_HOURS = float(os.environ.get("V2O_NIGHT_HOURS", "8"))


def throughput(live):
    """夜间吞吐（2026-12-02）：每条耗时、每分钟视频耗时、限流，换算一晚能跑多少条。只看实跑。"""
    rows = [r for r in live if r.get("secs") and r.get("code") == "ok"]  # 失败/重复几秒就结束，会把平均值拉低
    if not rows:
        return []
    out = [f"\n吞吐（实跑成功的 {len(rows)} 条；失败/重复 {sum(1 for r in live if r.get('code') != 'ok')} 条不计）："]
    secs = [r["secs"] for r in rows]
    med, avg = statistics.median(secs), statistics.mean(secs)
    out.append(f"  每条耗时：中位 {med / 60:.1f} 分钟，平均 {avg / 60:.1f} 分钟，最快 {min(secs) / 60:.1f}，最慢 {max(secs) / 60:.1f}（{len(rows)} 条）")
    dur = [r for r in rows if r.get("duration_sec")]
    if dur:
        ratio = sum(r["secs"] for r in dur) / (sum(r["duration_sec"] for r in dur) / 60)
        vmin = statistics.median(r["duration_sec"] / 60 for r in dur)
        out.append(f"  每 1 分钟视频耗时 {ratio:.1f} 秒（{len(dur)} 条有时长；视频中位长度 {vmin:.0f} 分钟）")
    out.append(f"  按平均耗时，{NIGHT_HOURS:g} 小时约能跑 {int(NIGHT_HOURS * 3600 / avg)} 条（串行；不含站点限流停顿）")
    hit = [r for r in rows if r.get("r429")]
    if any("r429" in r for r in rows):
        wait = sum(r.get("r429_wait_s") or 0 for r in rows)
        out.append(f"  模型限流 429：{len(hit)} 条遇到，共 {sum(r['r429'] for r in hit)} 次，累计等待 {wait / 60:.1f} 分钟")
        bym = collections.Counter(r.get("model") or "?" for r in hit)
        if bym:
            out.append("    按模型：" + "，".join(f"{k} {n}" for k, n in bym.most_common()))
    return out


DRIFT_BUCKETS = ((0, 30, "<30 分钟"), (30, 90, "30–90 分钟"), (90, 10 ** 6, "≥90 分钟"))
DRIFT_METRICS = (  # (名字, 取值函数, 绝对变化下限)：用密度而不是总数，长短视频才可比
    ("知识点/分钟", lambda r, m: r["draft"]["kp"] / m if r["draft"].get("kp") is not None else None, 0.15),
    ("字/知识点", lambda r, m: r["draft"]["chars"] / r["draft"]["kp"] if r["draft"].get("kp") and r["draft"].get("chars") else None, 60),
    ("事实问题/小时", lambda r, m: r["draft"]["ground"] / m * 60 if r["draft"].get("ground") is not None else None, 2),
)


def drift(ok):
    """质量漂移（第四轮评审 #3）：只比实跑；按时长分桶；每桶前后两半各至少 DRIFT_MIN 条才比较；
    指标用密度；相对变化 >30% 且绝对变化够大才告警。返回输出行。"""
    rows = [r for r in ok if r.get("draft") and r.get("source") != "backfill" and r.get("duration_sec")]
    out, compared = [], False
    for lo, hi, lab in DRIFT_BUCKETS:
        b = [r for r in rows if lo <= r["duration_sec"] / 60 < hi]
        if len(b) < 2 * DRIFT_MIN:
            continue
        compared = True
        h = len(b) // 2
        out.append(f"\n初稿质量漂移 · {lab}（前 {h} 条 → 后 {len(b) - h} 条，中位数）：")
        for name, f, min_abs in DRIFT_METRICS:
            va = [x for x in (f(r, r["duration_sec"] / 60) for r in b[:h]) if x is not None]
            vb = [x for x in (f(r, r["duration_sec"] / 60) for r in b[h:]) if x is not None]
            if va and vb:
                ma, mb = statistics.median(va), statistics.median(vb)
                flag = "  ⚠️ 偏移" if abs(mb - ma) >= min_abs and (not ma or abs(mb - ma) / ma > 0.3) else ""
                out.append(f"  {name}: {ma:.2f} → {mb:.2f}{flag}")
    if not compared:
        n = collections.Counter(lab for r in rows for lo, hi, lab in DRIFT_BUCKETS if lo <= r["duration_sec"] / 60 < hi)
        out.append(f"\n初稿质量漂移：按时长分桶，每桶满 {2 * DRIFT_MIN} 条实跑才比较（现在 " +
                   ("、".join(f"{k} {v}" for k, v in n.items()) or "0 条") + "）")
    return out


def backfill(cache, path):
    seen = {r.get("id") for r in load(path)}
    n = 0
    for W in sorted(glob.glob(f"{cache}/*/")):
        W = W.rstrip("/")
        vid = os.path.basename(W)
        if vid in seen or vid.startswith("."):
            continue
        kind = "repo" if vid.startswith("github-") else "video"
        if os.path.exists(f"{W}/result.json"):
            try:
                res = json.load(open(f"{W}/result.json", encoding="utf-8"))
            except ValueError:
                res = {}
            eng = res.get("engine") or ""
            path_ = ("hy4+claude_repair" if "修稿" in eng else "hy4" if eng else "claude_rewrite")
            code = "ok"
        elif os.path.exists(f"{W}/transcript.md") or os.path.exists(f"{W}/repomap.md"):
            code, path_ = "unknown", None  # 抓到了但没有结果：当时为什么停下已无从得知
        else:  # 按留下的痕迹推断当时停在哪一步
            files = [f for f in os.listdir(W) if not f.startswith(".")]
            if not files:
                code = "fetch_download"   # 连元数据都没拿到
            elif any(f.startswith("audio.") or f == "asr" for f in files):
                code = "fetch_asr"        # 下了音频但没转写完
            elif files == ["meta.json"]:
                code = "fetch_no_subs"    # 有元数据、没字幕
            else:
                code = "fetch_other"
            path_ = None
        ts = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(os.path.getmtime(W)))
        if record(path, W=W, kind=kind, code=code, path=path_, status="ok" if code == "ok" else "fail",
                  source="backfill", ts=ts):
            n += 1
    return n


GUARD_KEYS = ("ts_keep", "link_keep", "kp_keep", "num_keep")


def revise_report(dirs):
    """修订被拒原因：硬保留哪一项不达标，还是「没有改善」。"""
    acc = rej = 0
    why = collections.Counter()
    for d in dirs:
        for p in glob.glob(f"{d}/**/llm_log.json", recursive=True):
            try:
                L = json.load(open(p, encoding="utf-8"))
            except ValueError:
                continue
            for s in L.get("steps", []):
                if not (isinstance(s, dict) and "revise" in s):
                    continue
                if s["revise"] == "accepted":
                    acc += 1; continue
                if s["revise"] != "rejected":
                    why[f"其他:{s['revise']}"] += 1; continue
                rej += 1
                g = s.get("guard") or {}
                hard = [k for k in GUARD_KEYS if isinstance(g.get(k), (int, float)) and g[k] < {"ts_keep": .95, "link_keep": .9, "kp_keep": .9, "num_keep": .95}[k]]
                if isinstance(g.get("chars"), list) and len(g["chars"]) == 2 and g["chars"][1] < min(1500, .6 * g["chars"][0]):
                    hard.append("chars")
                for k in hard:
                    why[f"硬保留:{k}"] += 1
                if not hard and any(k not in g for k in GUARD_KEYS):
                    why["旧日志缺守卫字段，无法判定"] += 1
                elif not hard:
                    why["没有改善/改善不足"] += 1
    lines = [f"修订 {acc + rej} 次：采纳 {acc}，拒绝 {rej}"]
    for k, n in why.most_common():
        lines.append(f"  {n:4d}  {k}")
    return "\n".join(lines)


def last_ok(path):
    """最近一次实跑成功的时间与笔记（v2o status 用）。"""
    rows = [r for r in load(path) if r.get("source") != "backfill"]
    ok = [r for r in rows if r.get("code") == "ok"]
    if not rows:
        return "运行记录：还没有实跑记录"
    s = f"最近一次实跑：{rows[-1].get('ts', '')[:16]}（{rows[-1].get('code')}）"
    return s + (f"；最近一次成功：{ok[-1].get('ts', '')[:16]}" if ok else "；还没有成功过")


def main():
    a = sys.argv[1:]
    if not a:
        print(__doc__); sys.exit(2)
    migrate()
    runs_file = os.path.join(state_dir(), "runs.jsonl")
    if a[0] == "stats":
        days = None
        if "--days" in a:
            i = a.index("--days"); days = float(a[i + 1]); del a[i:i + 2]
        print(stats(load(a[1] if len(a) > 1 else runs_file, days, with_archives=True)))
    elif a[0] == "backfill":
        n = backfill(a[1], a[2] if len(a) > 2 else runs_file)
        print(f"回灌 {n} 条")
    elif a[0] == "revise":
        print(revise_report(a[1:]))
    elif a[0] == "last":
        print(last_ok(a[1] if len(a) > 1 else runs_file))
    else:
        print(__doc__); sys.exit(2)


if __name__ == "__main__":
    main()
