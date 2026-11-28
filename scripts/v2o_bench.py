#!/usr/bin/env python3
"""v2o 回归评测：用缓存里的字幕批量跑 hy4 引擎，输出对比表（不下载、不调 Claude、不写真实 vault）

用法: v2o_bench.py <输出目录> <缓存id> [<缓存id> ...] [-j 并发数，默认 3]
  缓存id 是 ~/.cache/v2o/ 下的目录名，如 bilibili-BV1Toxx6nEAd
产出: <输出目录>/<缓存id>/（工作目录副本、drafts、llm_log.json）、<输出目录>/vault/、
      <输出目录>/bench.json 和 bench.md（对比表）
引擎参数沿用 v2o_llm.py 的环境变量（V2O_LLM_MODEL 等），改提示词或阈值后重跑即可对比。
"""
import hashlib, json, os, shutil, subprocess, sys, time
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from v2o_lint import lint, load_work  # noqa: E402

CACHE = os.path.expanduser(os.environ.get("V2O_CACHE", "~/.cache/v2o"))


def run_one(out, cid):
    W = os.path.join(out, cid)
    shutil.rmtree(W, ignore_errors=True)
    os.makedirs(W)
    for f in ("ctx.json", "transcript.md", "meta.json"):
        if os.path.exists(os.path.join(CACHE, cid, f)):
            shutil.copy(os.path.join(CACHE, cid, f), W)
    env = dict(os.environ, V2O_VAULT=os.path.join(out, "vault"), V2O_DEDUPE_DIR=os.path.join(out, "vault"))
    t = time.time()
    p = subprocess.run(["python3", os.path.join(HERE, "v2o_llm.py"), W], env=env, capture_output=True, text=True)
    row = {"id": cid, "rc": p.returncode, "secs": round(time.time() - t)}
    ctx = json.load(open(os.path.join(W, "ctx.json"), encoding="utf-8"))
    tr, lines, dur = load_work(W)
    row.update(duration=ctx.get("duration"), transcript_chars=len("".join(tr.split())))
    try:
        log = json.load(open(os.path.join(W, "llm_log.json"), encoding="utf-8"))
    except (OSError, ValueError):
        log = {"calls": [], "steps": []}
    row["calls"] = len(log["calls"])
    row["finish"] = [c.get("finish_reason") for c in log["calls"]]
    row["completion_tokens"] = [(c.get("usage") or {}).get("completion_tokens") for c in log["calls"]]
    row["reasoning_tokens"] = [((c.get("usage") or {}).get("completion_tokens_details") or {}).get("reasoning_tokens")
                               for c in log["calls"]]
    row["reasoning_mode"] = log.get("reasoning", "")
    draft = next((s for s in log["steps"] if isinstance(s, dict) and "draft_lint" in s), None)
    row["draft_issues"] = len(draft["draft_lint"]) if draft else None
    rev = next((s for s in log["steps"] if isinstance(s, dict) and "revise" in s), None)
    row["revise"] = rev["revise"] if rev else "-"
    row["fin_rounds"] = sum(1 for s in log["steps"] if isinstance(s, dict) and "finalize_round" in s)
    if os.path.exists(os.path.join(W, "note.md")):
        issues, st = lint(open(os.path.join(W, "note.md"), encoding="utf-8").read(), W)
        row.update(points=st["knowledge_points"], body_chars=st["body_chars"], supplement=st["supplement"],
                   boilerplate=st["boilerplate"], dup=st["near_dup_pairs"],
                   coverage=st.get("coverage", ""), ground=st["ground_n"],
                   final_issues=[i[:80] for i in issues])
    if p.returncode not in (0,):
        row["stderr"] = p.stderr.strip()[-300:]
    print(f"done {cid} rc={p.returncode} {row['secs']}s", file=sys.stderr, flush=True)
    return row


COLS = [("id", "视频"), ("duration", "时长"), ("transcript_chars", "字幕字数"), ("rc", "rc"), ("secs", "秒"),
        ("calls", "调用"), ("finish", "结束原因"), ("reasoning_tokens", "推理 tokens"), ("points", "知识点"), ("body_chars", "正文字数"),
        ("supplement", "补充"), ("boilerplate", "套话"), ("dup", "重复句"), ("coverage", "时段覆盖"),
        ("ground", "锚定问题"), ("draft_issues", "初稿问题"), ("revise", "修订"), ("fin_rounds", "finalize 轮")]


def main():
    args, jobs = [], 3
    it = iter(sys.argv[1:])
    for a in it:
        if a == "-j":
            jobs = int(next(it))
        else:
            args.append(a)
    if len(args) < 2:
        print(__doc__); sys.exit(2)
    out, ids = os.path.abspath(args[0]), args[1:]
    os.makedirs(os.path.join(out, "vault"), exist_ok=True)
    with ThreadPoolExecutor(jobs) as ex:
        rows = list(ex.map(lambda c: run_one(out, c), ids))
    import v2o_lint
    lint_ver = {"sha1": hashlib.sha1(open(os.path.join(HERE, "v2o_lint.py"), "rb").read()).hexdigest()[:10],
                "limits": v2o_lint.LIMITS, "reasoning": os.environ.get("V2O_LLM_REASONING", "retry")}
    json.dump({"lint": lint_ver, "rows": rows}, open(os.path.join(out, "bench.json"), "w", encoding="utf-8"),
              ensure_ascii=False, indent=1)
    md = [f"lint {lint_ver['sha1']} · 推理模式 {lint_ver['reasoning']} · 阈值 {json.dumps(lint_ver['limits'], ensure_ascii=False)}\n",
          "| " + " | ".join(h for _, h in COLS) + " |", "|" + "---|" * len(COLS)]
    md += ["| " + " | ".join(str(r.get(k, "")) for k, _ in COLS) + " |" for r in rows]
    for r in rows:
        if r.get("final_issues") or r.get("stderr"):
            md.append(f"\n**{r['id']}** 残留问题：{r.get('final_issues')} {r.get('stderr', '')}")
    open(os.path.join(out, "bench.md"), "w", encoding="utf-8").write("\n".join(md) + "\n")
    print("\n".join(md))


if __name__ == "__main__":
    main()
