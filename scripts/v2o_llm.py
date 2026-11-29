#!/usr/bin/env python3
"""v2o 提炼执行器（OpenAI 兼容网关，默认 hy4-flash）：起草 → 精简 → finalize 修错

用法: v2o_llm.py <工作目录>
读取: ctx.json, transcript.md（v2o_fetch.py 产出）
写入: note.md, canvas_spec.json, llm_log.json；通过后由 v2o_finalize.py 写入 vault
退出码: 0 成功 / 5 重复（不写入）
        6 网关不可用（连不上 / 5xx / 限流；没有稿子，调用方应暂停）
        7 配置错误（缺 key、401/403、404 模型不存在、422 参数不认、两次 400 且最小探针也失败；整批停，不回退 Claude）
        8 这一条被拒（两次 400 但探针正常，或超过 V2O_LLM_CTX 预估；只影响本条，调用方改走 Claude 重写）
        70 内部错误（未预期的异常，如缺 rg、任务卡读不到；整批停，不回退 Claude）
        1 没有稿子（两次起草都没按协议输出）
        2 有稿子但没过 finalize（调用方可让 Claude 修稿）

配置（环境变量，可写进 ~/.config/v2o/config.sh）：
  V2O_LLM_BASE      默认 http://127.0.0.1:3002/v1（new-api 网关）
  V2O_LLM_MODEL     默认 tencent/hy4-flash:free
  V2O_LLM_KEY       网关 key；未设时读 V2O_LLM_KEY_FILE（默认 ~/.config/v2o/llm.key），
                    再回退到 VCPToolBox/config.env 的 API_Key
  V2O_LLM_MAX_TOKENS 默认 32000（hy4 有隐藏推理，16000 会截断；正常起草 1.6–2.4 万，
                     偶发推理失控会一直写到上限，设 32000 让失控更快结束并重试）
  V2O_LLM_FIX_ROUNDS finalize 修错轮数，默认 2
  V2O_LLM_TRIM      1=启用修订轮（默认），0=关闭
  V2O_LLM_PROMPT    任务说明：slim=无工具专用精简版 references/prompt-llm.md（默认）；full=SKILL 第 3–5 步 + 作业手册
  V2O_LLM_REASONING 推理模式：none=全部关推理（默认）；retry=首次起草带推理、重试关推理；high=全部带推理
                     关推理用请求参数 reasoning_effort="none"（本网关实测有效；"no_think" 会 400）
每一版草稿都另存到 <工作目录>/drafts/，不会被下一次运行覆盖。
"""
import json, os, re, shutil, subprocess, sys, time, urllib.error, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
SKILL = os.path.dirname(HERE)
sys.path.insert(0, HERE)
from v2o_lint import body_of, fix_title, kp_titles, links, lint, load_work, num_values, trim_links  # noqa: E402
from v2o_ui import ui  # noqa: E402

def envnum(name, default, cast=float):
    """数值型配置：写错时按配置错误退出（7），否则模块加载就抛异常、退出码 1，会被当成「没出稿」去调 Opus。"""
    v = os.environ.get(name, default)
    try:
        return cast(v)
    except ValueError:
        print(f"v2o_llm: 配置错误 {name}={v!r} 不是数字", file=sys.stderr)
        sys.exit(7)


BASE = os.environ.get("V2O_LLM_BASE", "http://127.0.0.1:3002/v1").rstrip("/")
MODEL = os.environ.get("V2O_LLM_MODEL", "tencent/hy4-flash:free")
MAX_TOKENS = envnum("V2O_LLM_MAX_TOKENS", "32000", int)
FIX_ROUNDS = envnum("V2O_LLM_FIX_ROUNDS", "2", int)
TRIM = os.environ.get("V2O_LLM_TRIM", "1") != "0"
READ_TIMEOUT = envnum("V2O_LLM_READ_TIMEOUT", "120")    # 单次读超时（流里两块数据的最大间隔）
TOTAL_TIMEOUT = envnum("V2O_LLM_TOTAL_TIMEOUT", "900")  # 单次调用总时限
RETRY_429 = envnum("V2O_LLM_RETRY_429", "2", int)
PROMPT = os.environ.get("V2O_LLM_PROMPT", "slim")  # slim=references/prompt-llm.md（默认）；full=SKILL 摘录+作业手册
REASONING = os.environ.get("V2O_LLM_REASONING", "none")  # A/B（30 次实跑）：none 快 3.4 倍、0 失控、内容量持平


class ConfigError(Exception):
    """缺 key 或鉴权失败：重试和回退都没用，要人来修配置。"""
VAULT = os.path.expanduser(os.environ.get("V2O_VAULT", ""))

SYSTEM = """你是 v2o 提炼员。任务：把视频字幕提炼成中文 Obsidian 知识笔记和 Canvas 结构。
你没有工具，所需材料全部在任务卡里。
纪律：
1 全文读完字幕再动笔；时间戳只用字幕行首出现过的 [mm:ss]，照抄，不编造。
2 区分「视频说的」和「你的补充」。「（补充）」只用于引入视频以外的资料或事实核对结果；
  「适用条件与局限」这一栏本身就是分析栏，不要再给它加「（补充）」前缀。全文「补充」不超过 15 处。
3 听不清的人名、专有名词标「待核实」；你不确定的时效性事实也标「待核实」。
4 简洁：同一个判断（如「不可证伪」「没有物证」）全文只说一次，集中写在 [!warning] 或方法步骤里，
  不要在每个知识点重复；每个 ### 小节最多 1 个 [!warning]、1 个 [!example]，确有内容才写。
5 不为凑格式删减真实内容，不灌水。
6 输出格式严格按任务卡的【输出协议】，协议之外不要写任何文字。"""

PROTO = """【输出协议】只输出下面两段，标记行单独成行、原样保留：
===NOTE_MD_BEGIN===
（note.md 全文，以 --- 开头）
===NOTE_MD_END===
===CANVAS_JSON_BEGIN===
（canvas_spec.json 全文，合法 JSON）
===CANVAS_JSON_END==="""


def api_key():
    k = os.environ.get("V2O_LLM_KEY", "").strip()
    if k:
        return k
    f = os.path.expanduser(os.environ.get("V2O_LLM_KEY_FILE", "~/.config/v2o/llm.key"))
    if os.path.exists(f):
        return open(f).read().strip()
    env = os.path.expanduser("~/Documents/Project/VCPToolBox/config.env")
    m = re.search(r"^API_Key=(.*)$", open(env).read(), re.M) if os.path.exists(env) else None
    if not m:
        raise ConfigError("找不到网关 key（V2O_LLM_KEY / V2O_LLM_KEY_FILE / ~/.config/v2o/llm.key）")
    return m[1].strip().strip('"')


def chat(messages, log, st=None, think=True):
    """流式调用：st 是 v2o_ui 的阶段句柄，用来实时显示已生成的 token 数。V2O_LLM_STREAM=0 关闭流式。"""
    stream = os.environ.get("V2O_LLM_STREAM", "1") != "0"
    payload = {"model": MODEL, "messages": messages, "max_tokens": MAX_TOKENS, "temperature": 0.3, "stream": stream}
    if stream:
        payload["stream_options"] = {"include_usage": True}
    if not think:
        payload["reasoning_effort"] = "none"
    req = urllib.request.Request(f"{BASE}/chat/completions", data=json.dumps(payload).encode(), method="POST",
                                 headers={"Content-Type": "application/json",
                                          "Authorization": "Bearer " + api_key()})
    t = time.time()
    for i in range(RETRY_429 + 1):  # 免费模型限流是瞬时的：按 Retry-After 退避
        try:
            resp = urllib.request.urlopen(req, timeout=READ_TIMEOUT)
            break
        except urllib.error.HTTPError as e:
            if e.code != 429 or i == RETRY_429:
                raise
            try:
                wait = float(e.headers.get("Retry-After") or 0)
            except ValueError:
                wait = 0
            wait = min(max(wait, 10 * (i + 1)), 60)
            log.append({"retry_429": i + 1, "wait_s": wait})
            if st is not None:
                st.detail = f"限流，{int(wait)} 秒后重试"
            time.sleep(envnum("V2O_LLM_429_SLEEP_SCALE", "1") * wait)
    if not stream:
        o = json.load(resp)
        ch = o["choices"][0]
        log.append({"elapsed_s": round(time.time() - t, 1), "finish_reason": ch.get("finish_reason"),
                    "usage": o.get("usage"), "model": o.get("model")})
        return ch["message"].get("content") or ""
    parts, n_think, finish, usage, model = [], 0, None, None, None
    for raw in resp:
        if time.time() - t > TOTAL_TIMEOUT:
            raise TimeoutError(f"单次调用超过总时限 {int(TOTAL_TIMEOUT)} 秒")
        line = raw.decode("utf-8", "replace").strip()
        if not line.startswith("data:"):
            continue
        data = line[5:].strip()
        if data == "[DONE]":
            break
        try:
            o = json.loads(data)
        except ValueError:
            continue
        usage = o.get("usage") or usage
        model = o.get("model") or model
        for ch in o.get("choices") or []:
            d = ch.get("delta") or {}
            if d.get("content"):
                parts.append(d["content"])
            if d.get("reasoning_content") or d.get("reasoning"):
                n_think += 1
            finish = ch.get("finish_reason") or finish
        if st is not None:  # 每个 chunk 大约一个 token，只作进度参考；准确数以 usage 为准
            st.detail = f"推理 {n_think:,} · 正文 {len(parts):,} chunks"
    log.append({"elapsed_s": round(time.time() - t, 1), "finish_reason": finish, "usage": usage, "model": model,
                "think": think})
    return "".join(parts)


def probe(think):
    """最小请求（同模型同参数、max_tokens=8）：分辨「这一条被拒」与「模型/参数整体不可用」。
    返回 0 成功、HTTP 状态码，或 -1 连不上。"""
    payload = {"model": MODEL, "messages": [{"role": "user", "content": "回复 ok"}], "max_tokens": 8, "stream": False}
    if not think:
        payload["reasoning_effort"] = "none"
    req = urllib.request.Request(f"{BASE}/chat/completions", data=json.dumps(payload).encode(), method="POST",
                                 headers={"Content-Type": "application/json", "Authorization": "Bearer " + api_key()})
    try:
        urllib.request.urlopen(req, timeout=30).read()
        return 0
    except urllib.error.HTTPError as e:
        return e.code
    except Exception:
        return -1


def tokens(log):
    u = log[-1].get("usage") or {}
    return f"{u.get('completion_tokens', 0):,} tokens"


def parse(txt):
    def grab(a, b):
        m = re.search(re.escape(a) + r"\s*\n(.*?)\n\s*" + re.escape(b), txt, re.S)
        return m[1].strip() if m else None
    note = grab("===NOTE_MD_BEGIN===", "===NOTE_MD_END===")
    cj = grab("===CANVAS_JSON_BEGIN===", "===CANVAS_JSON_END===")
    if cj:
        cj = re.sub(r"^```(?:json)?\s*|\s*```$", "", cj)
    if note:
        note = re.sub(r"^```(?:markdown|md)?\s*|\s*```$", "", note)
    return note, cj


def vault_names(ctx):
    """同频道已有笔记的文件名（双链裁剪时优先保留）。"""
    if not VAULT or not os.path.isdir(VAULT):
        return []
    try:
        p = subprocess.run(["rg", "-l", "--glob", "*.md", "-F", f'channel: "{ctx.get("channel", "")}"', VAULT],
                           capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired):  # 没装 rg 或 vault 太大：不查双链也能写，不能因此失败
        p = subprocess.CompletedProcess([], 1, "", "")
    return [os.path.basename(x)[:-3] for x in p.stdout.splitlines() if x.endswith(".md")]  # 文件名常带空格，按行切


def vault_hits(ctx):
    """同频道已有笔记，供双链。只读 vault。"""
    if not VAULT or not os.path.isdir(VAULT):
        return "（vault 不可读，按概念名写 [[概念]] 即可）"
    try:
        p = subprocess.run(["rg", "-l", "--glob", "*.md", "-F", f'channel: "{ctx.get("channel", "")}"', VAULT],
                           capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired):  # 没装 rg 或 vault 太大：不查双链也能写，不能因此失败
        p = subprocess.CompletedProcess([], 1, "", "")
    names = sorted(os.path.basename(x)[:-3] for x in p.stdout.splitlines() if x.endswith(".md"))[-10:]
    if not names:
        return "（vault 里没有同频道笔记，按概念名写 [[概念]] 即可）"
    return "可用作双链的同频道已有笔记，文件名精确如下：\n" + "\n".join(f"- {n}" for n in names)


CTX_PRIVATE = ("work",)  # 本机路径（含用户名），模型用不到，不发给网关（第五轮 #9）


def card_ctx(ctx):
    """发给网关的 ctx：去掉本机路径；上游数据政策没记录（V2O_LLM_DATA_POLICY 为空）时也不发 focus——
    它是用户自己写的意图，可能带私人信息（第六轮 #5）。"""
    drop = set(CTX_PRIVATE) | (set() if os.environ.get("V2O_LLM_DATA_POLICY") else {"focus"})
    return {k: v for k, v in ctx.items() if k not in drop}


def build_card(W, ctx):
    tr = open(f"{W}/transcript.md", encoding="utf-8").read()
    tail = (f"【vault 双链检索结果】\n{vault_hits(ctx)}\n\n"
            f"【ctx.json】\n{json.dumps(card_ctx(ctx), ensure_ascii=False, indent=1)}\n\n【transcript.md】\n{tr}\n")
    if PROMPT == "slim":  # 无工具单次调用专用的精简说明（references/prompt-llm.md）
        guide = open(f"{SKILL}/references/prompt-llm.md", encoding="utf-8").read()
        return f"{guide}\n\n{PROTO}\n\n{tail}"
    skill = open(f"{SKILL}/SKILL.md", encoding="utf-8").read()
    a, b = skill.find("## 3. 两遍提炼"), skill.find("## 6. 校验并写入")
    s3 = skill[a:b] if 0 <= a < b else skill  # 标题改了也不报错，退回整份 SKILL
    play = open(f"{SKILL}/references/playbook-agent.md", encoding="utf-8").read()
    return (f"【任务】处理 v2o 工作目录 {W} 的视频，产出 note.md 和 canvas_spec.json 的完整内容。\n"
            f"主控会把你的输出原样写入文件并运行 v2o_finalize.py 校验，规则见手册第 7 节。\n\n{PROTO}\n\n"
            f"【SKILL 第 3–5 步原文】\n{s3}\n\n【作业手册】\n{play}\n\n{tail}")


def fix_canvas(cj):
    """确定性整理 canvas_spec：每个模块最多保留 6 个知识点（多出的只是不上图，笔记里仍在），
    删除指向不存在知识点的关系。JSON 不合法时原样返回，交给 finalize 报错。返回 (新 JSON 文本, 改动说明)。"""
    try:
        spec = json.loads(cj)
        secs = spec["sections"]
    except (ValueError, KeyError, TypeError):
        return cj, []
    notes = []
    for sec in secs:
        pts = sec.get("points") or []
        if len(pts) > 6:
            notes.append(f"「{sec.get('title', '')}」{len(pts)}→6")
            sec["points"] = pts[:6]
    keys = {p.get("key") for sec in secs for p in sec.get("points") or []}
    rels = spec.get("relations") or []
    good = [r for r in rels if r.get("from") in keys and r.get("to") in keys]
    if len(good) != len(rels):
        notes.append(f"关系 {len(rels)}→{len(good)}")
        spec["relations"] = good
    return (json.dumps(spec, ensure_ascii=False, indent=1), notes) if notes else (cj, [])


def write(W, note, cj):
    open(f"{W}/note.md", "w", encoding="utf-8").write(note)
    open(f"{W}/canvas_spec.json", "w", encoding="utf-8").write(cj)


def finalize(W, dry):
    args = ["python3", f"{HERE}/v2o_finalize.py", W] + (["--dry-run"] if dry else [])
    p = subprocess.run(args, capture_output=True, text=True)
    return p.returncode, p.stdout, p.stderr


def _bigram_sim(a, b):
    ga, gb = {a[i:i + 2] for i in range(len(a) - 1)}, {b[i:i + 2] for i in range(len(b) - 1)}
    return len(ga & gb) / len(ga | gb) if ga and gb else float(a == b)


def revise_ok(W, draft, edited):
    """修订守卫，两层：
    1 硬保留（任一不满足就拒绝）：时间戳 ≥95%、双链 ≥90%、知识点标题（二元组相似度 ≥0.6 视为同一条）≥90%、
      字幕里能找到的数字 ≥95%、正文 ≥ min(1500, 草稿×60%)；
    2 改善：啰嗦超出量与薄弱时段/长空白数都不得变差；两者之和下降时，事实问题容差 +3
      （补写会带来新词新数字）；两者不变时，事实问题必须减少。"""
    ia, a = lint(draft, W)
    ib, b = lint(edited, W)
    keep = lambda old, new: len([x for x in old if x in new]) / max(1, len(old))
    ts_keep = keep(a["timestamps"], set(b["timestamps"]))
    link_keep = keep(links(draft), set(links(edited)))
    ta, tb = kp_titles(draft), kp_titles(edited)
    kp_keep = sum(1 for x in ta if any(_bigram_sim(x, y) >= 0.6 for y in tb)) / max(1, len(ta))
    tr, _, _ = load_work(W)
    ref = num_values(tr)
    na = {v for v in num_values(body_of(draft)) if v >= 10 and v in ref}
    num_keep = keep(na, num_values(body_of(edited)))
    sa = a["over_score"] + a["under_score"] + a["ground_n"]
    sb = b["over_score"] + b["under_score"] + b["ground_n"]
    hard = (ts_keep >= 0.95 and link_keep >= 0.9 and kp_keep >= 0.9 and num_keep >= 0.95
            and b["body_chars"] >= min(1500, a["body_chars"] * 0.6))  # 防整篇删光；精简删掉的通常 <40%
    ca, cb = a["over_score"] + a["under_score"], b["over_score"] + b["under_score"]
    no_worse = b["over_score"] <= a["over_score"] and b["under_score"] <= a["under_score"]
    # 啰嗦/覆盖有改善时，事实问题容差 +3（补写会带来新词新数字）；否则事实问题必须减少
    better = no_worse and ((cb < ca and b["ground_n"] <= a["ground_n"] + 3) or (cb == ca and b["ground_n"] < a["ground_n"]))
    return hard and better, {"ts_keep": round(ts_keep, 2), "link_keep": round(link_keep, 2), "kp_keep": round(kp_keep, 2),
                             "num_keep": round(num_keep, 2), "score": [round(sa, 2), round(sb, 2)],
                             "kp": [a["knowledge_points"], b["knowledge_points"]],
                             "chars": [a["body_chars"], b["body_chars"]], "issues": [len(ia), len(ib)],
                             "ground": [a["ground_n"], b["ground_n"]]}


def revise_prompt(issues, stats, note, cj):
    parts = ["下面是你写的草稿和质检发现的问题。做一轮修订：",
             "- 保留全部已有知识点、时间戳、事实和待核实标注；"]
    if stats["over_n"]:
        parts.append("- 啰嗦问题：只删重复判断、合并同类 callout、去掉多余的「（补充）」前缀；")
    if stats["under_n"]:
        parts.append("- 覆盖问题：按下面附的原文补写偏薄时段的论点（每条带该时段字幕里出现过的时间戳），补的是视频内容，不是评论；")
    if stats.get("cite_bad") or stats.get("misplaced"):
        parts.append("- 时间戳问题：把列出的时间改成论点真正出现处的字幕行首时间（照抄字幕行首，不要估算）；")
    if stats["ground_n"]:
        parts.append("- 事实问题：对照字幕改正写错的数字/人名；字幕里确实没有、来自你自己知识的内容，在该行注明「（补充）」或「待核实」；")
    parts.append("- 其他地方不动。\n\n【质检问题】\n" + "\n".join(f"- {i}" for i in issues))
    if stats["gaps"]:
        parts.append("\n【需要补写时段的字幕原文】\n" + "\n".join(t[:1500] for _, _, t in stats["gaps"][:6]))
    parts.append(f"\n{PROTO}\n\n【草稿 note.md】\n{note}\n\n【草稿 canvas_spec.json】\n{cj}")
    return "\n".join(parts)


def main():
    W = sys.argv[1].rstrip("/")
    ctx = json.load(open(f"{W}/ctx.json", encoding="utf-8"))
    for f in ("result.json", "duplicate.txt"):
        if os.path.exists(f"{W}/{f}"):
            os.remove(f"{W}/{f}")
    log = {"model": MODEL, "reasoning": REASONING, "calls": [], "steps": []}
    stamp = time.strftime("%Y%m%d-%H%M%S")
    os.makedirs(f"{W}/drafts", exist_ok=True)

    def snap(tag):  # 每一版都留底，供对比、回滚和评测
        for f, ext in (("note.md", "md"), ("canvas_spec.json", "json")):
            if os.path.exists(f"{W}/{f}"):
                shutil.copy(f"{W}/{f}", f"{W}/drafts/{stamp}-{tag}.{ext}")

    snap("prev")  # 上一次运行（可能是别的引擎）留下的稿子
    for f in ("note.md", "canvas_spec.json"):  # 清掉旧稿，避免本次起草失败时兜底修的是旧稿
        if os.path.exists(f"{W}/{f}"):
            os.remove(f"{W}/{f}")

    def save_log():
        json.dump(log, open(f"{W}/llm_log.json", "w", encoding="utf-8"), ensure_ascii=False, indent=1)

    msgs = [{"role": "system", "content": SYSTEM}, {"role": "user", "content": build_card(W, ctx)}]
    # 模型上下文 token 数，0=不预估。网关 /models 不报上限；2026-11-29 实测 hy4 接受 52.4 万 token 的输入（更高未探，
    # 再往上会被限流），默认取 520000。预估按「字符/1.5」偏保守（实测中文字幕约 0.54 token/字）。
    ctx_lim = envnum("V2O_LLM_CTX", "520000", int)
    need = int(sum(len(m["content"]) for m in msgs) / 1.5) + MAX_TOKENS
    if ctx_lim and need > ctx_lim:
        log["steps"].append(f"单条过长: 预估 {need} > V2O_LLM_CTX {ctx_lim}"); save_log()
        print(f"v2o_llm: 单条过长（预估 {need} token > {ctx_lim}）", file=sys.stderr); sys.exit(8)
    note = cj = None
    for attempt in range(2):  # hy4 偶尔推理失控、耗尽 max_tokens 却没有正文：免费模型，重试一次
        think = REASONING == "high" or (REASONING == "retry" and attempt == 0)
        label = "hy4 起草" + (f"（重试 {attempt}）" if attempt else "") + ("" if think else "·关推理")
        out = ""
        try:
            with ui.stage(label) as st:
                try:
                    out = chat(msgs, log["calls"], st, think=think)
                except Exception as e:
                    st.fail = f"调用失败：{e}"
                    raise
                st.done = tokens(log["calls"])
                if "===NOTE_MD_END===" not in out:
                    st.fail = f"没有按协议输出（finish={log['calls'][-1]['finish_reason']}，{tokens(log['calls'])}）"
        except ConfigError as e:
            log["steps"].append(f"配置错误: {e}"); save_log(); print(f"v2o_llm: 配置错误 {e}", file=sys.stderr); sys.exit(7)
        except urllib.error.HTTPError as e:
            # 401/403 鉴权；404 模型不存在（如 :free 下架）；422 参数不认；400 连续两次：都是配置问题，回退 Claude 只会每条都烧额度
            if e.code in (401, 403, 404, 422):
                log["steps"].append(f"配置错误: {e}"); save_log(); print(f"v2o_llm: 配置错误 {e}", file=sys.stderr); sys.exit(7)
            if e.code == 400 and attempt == 1:
                # 两次 400 可能是参数不认（全局），也可能是这条太长/被审核（单条）。用最小探针分辨，
                # 免得一条「毒药」视频把整个收件箱卡死（第三轮评审 #1）
                pc = probe(think)
                log["steps"].append({"probe": pc})
                if pc == 0:
                    log["steps"].append(f"单条被拒: {e}"); save_log()
                    print("v2o_llm: 网关拒绝这一条（两次 400，最小探针正常：多半是字幕过长或内容审核）", file=sys.stderr); sys.exit(8)
                if pc == -1 or pc >= 500 or pc == 429:
                    log["steps"].append(f"网关不可用: 探针 {pc}"); save_log(); print(f"v2o_llm: 网关不可用 探针 {pc}", file=sys.stderr); sys.exit(6)
                log["steps"].append(f"配置错误: {e}（探针 {pc}）"); save_log(); print(f"v2o_llm: 配置错误 {e}", file=sys.stderr); sys.exit(7)
            if e.code >= 500 or e.code == 429:  # 429 已在 chat() 里退避重试过
                log["steps"].append(f"网关不可用: {e}"); save_log(); print(f"v2o_llm: 网关不可用 {e}", file=sys.stderr); sys.exit(6)
            log["steps"].append({"draft_retry": attempt + 1, "error": str(e)})  # 第一次 400：可能是瞬时问题，再试一次
            continue
        except urllib.error.URLError as e:  # 连不上：网关不可用
            log["steps"].append(f"网关不可用: {e}"); save_log(); print(f"v2o_llm: 网关不可用 {e}", file=sys.stderr); sys.exit(6)
        except Exception as e:  # 流到一半断线、读超时等：当作这次起草失败，重试
            log["steps"].append({"draft_retry": attempt + 1, "error": f"{type(e).__name__}: {e}"})
            continue
        note, cj = parse(out)
        if note and cj:
            break
        log["steps"].append({"draft_retry": attempt + 1, "finish_reason": log["calls"][-1]["finish_reason"],
                             "tail": out[-300:]})
    if not note or not cj:
        save_log(); print("v2o_llm: 两次起草都没有按协议输出", file=sys.stderr); sys.exit(1)
    write(W, note, cj)
    snap("draft")
    issues, stats = lint(note, W)
    kinds = [k for k, n in (("啰嗦", stats["over_n"]), ("遗漏", stats["under_n"]), ("事实", stats["ground_n"])) if n]
    ui.line(f"  {'!' if issues else '✓'} 质检  {'、'.join(kinds) + ' → 修订' if issues else '无问题'}"
            f"  · {stats['knowledge_points']} 个知识点 · {stats['body_chars']} 字")
    slim = lambda st: {k: v for k, v in st.items() if k not in ("timestamps", "gaps", "ground")}
    log["steps"].append({"draft_lint": issues, "stats": slim(stats)})

    # 修订轮：啰嗦 / 遗漏 / 事实问题任一存在、且草稿本身能过校验时做；守卫不过就保留草稿
    rc, _, err = finalize(W, dry=True)
    if TRIM and issues and rc in (0, 5):
        edit_msgs = [{"role": "system", "content": SYSTEM},
                     {"role": "user", "content": revise_prompt(issues, stats, note, cj)}]
        with ui.stage("hy4 修订") as st:
            try:
                n2, c2 = parse(chat(edit_msgs, log["calls"], st, think=REASONING != "none"))
            except Exception as e:
                n2 = c2 = None; log["steps"].append(f"revise 调用失败: {e}"); st.fail = str(e)
            if n2 and c2:
                ok, g = revise_ok(W, note, n2)
                st.done = (f"{'采纳' if ok else '未采纳'} · 问题 {g['issues'][0]}→{g['issues'][1]} · "
                           f"{g['chars'][0]}→{g['chars'][1]} 字")
        if n2 and c2:
            c2, cfix = fix_canvas(c2)  # 修订常把新知识点塞进 Canvas，模块超过 6 个会让 finalize 失败
            if cfix:
                log["steps"].append({"fix_canvas": cfix, "stage": "revise"})
            write(W, n2, c2)
            snap("revise")
            rc2, _, _ = finalize(W, dry=True)
            if ok and rc2 in (0, 5):
                note, cj = n2, c2
                i2, s2 = lint(n2, W)
                log["steps"].append({"revise": "accepted", "guard": g, "lint_after": i2, "stats_after": slim(s2)})
            else:
                write(W, note, cj)
                i2, s2 = lint(n2, W)  # 被拒的也记下质检结果，方便日后校准守卫
                log["steps"].append({"revise": "rejected", "guard": g, "finalize_rc": rc2, "lint_after": i2,
                                     "stats_after": slim(s2)})

    # finalize 修错循环（真正写入 vault）
    keep = vault_names(ctx)
    for rnd in range(FIX_ROUNDS + 1):
        # 双链过多是 hy4 的固有倾向（A/B 中约半数 >30，且常给每个知识点标题加链接），提示词压不住，
        # 每次校验前确定性裁剪（修错轮会整篇重写，所以每轮都要做）
        cj, cfix = fix_canvas(cj)
        if cfix:
            write(W, note, cj)
            log["steps"].append({"fix_canvas": cfix, "round": rnd})
            ui.line(f"  ✓ Canvas 整理  {'、'.join(cfix)}")
        note2, tfix = fix_title(note)
        if tfix:
            note = note2
            write(W, note, cj)
            log["steps"].append({"fix_title": list(tfix), "round": rnd})
            ui.line(f"  ✓ 标题整理  叙事类统一以「叙事拆解」结尾")
        note2, dropped = trim_links(note, keep)
        if dropped:
            note = note2
            write(W, note, cj)
            log["steps"].append({"trim_links": len(dropped), "round": rnd})
            ui.line(f"  ✓ 双链裁剪  去掉 {len(dropped)} 个多余链接")
        with ui.stage("校验写入" if rnd == 0 else f"校验写入（修错第 {rnd} 轮后）") as st:
            rc, so, err = finalize(W, dry=False)
            st.done = {0: "已写入 vault", 5: "重复，跳过"}.get(rc, "")
            if rc not in (0, 5):
                st.fail = f"{err.count('❌')} 个错误"
        log["steps"].append({"finalize_round": rnd, "rc": rc, "stderr": err[-1500:]})
        if rc == 0:
            r = json.load(open(f"{W}/result.json", encoding="utf-8"))
            r["engine"] = MODEL
            json.dump(r, open(f"{W}/result.json", "w", encoding="utf-8"), ensure_ascii=False, indent=2)
            save_log(); print(so.strip()); sys.exit(0)
        if rc == 5:
            save_log(); print(err.strip(), file=sys.stderr); sys.exit(5)
        if rnd == FIX_ROUNDS:
            break
        fix = [{"role": "system", "content": SYSTEM},
               {"role": "user", "content": f"v2o_finalize.py 校验失败，逐条修正后输出完整的两个文件。\n\n【校验报错】\n{err}\n\n"
                f"{PROTO}\n\n【当前 note.md】\n{note}\n\n【当前 canvas_spec.json】\n{cj}"}]
        try:
            with ui.stage(f"hy4 修错第 {rnd + 1} 轮") as st:
                n3, c3 = parse(chat(fix, log["calls"], st, think=REASONING != "none"))
                st.done = tokens(log["calls"])
        except Exception as e:
            log["steps"].append(f"fix 调用失败: {e}"); break
        if not n3 or not c3:
            log["steps"].append("fix 输出缺少标记"); break
        note, cj = n3, c3
        write(W, note, cj)
        snap(f"fix{rnd + 1}")
    save_log()
    print("v2o_llm: finalize 未通过，交给 Claude 兜底", file=sys.stderr)
    sys.exit(2)


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except BaseException as e:  # 未预期的异常默认退出码是 1，会被当成「没出稿」去调 Opus；统一改成 70 让调用方暂停
        import traceback
        traceback.print_exc()
        print(f"v2o_llm: 内部错误 {type(e).__name__}: {e}", file=sys.stderr)
        sys.exit(70)
