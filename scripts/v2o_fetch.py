#!/usr/bin/env python3
"""v2o 第 1-2 步（确定性）：取元数据 + 字幕 → 清洗成带时间戳的 transcript.md + ctx.json

用法: v2o_fetch.py <URL> [--focus "我关心的角度"]
输出: 打印工作目录路径（stdout 最后一行）。已缓存则直接复用，不重新下载。
退出码: 0 成功 / 2 参数错误 / 3 无字幕且无法转写 / 4 下载失败

B 站备用来源：yt-dlp 取不到元数据或字幕时，改用 Agent Reach 自带的 bili-cli（沿用它的登录态，
需先运行一次 `agent-reach login bilibili` 扫码）。顺序：yt-dlp 字幕 → Agent Reach 字幕 → 本地 ASR。
"""
import argparse, glob, html, json, os, random, re, shutil, subprocess, sys, time, urllib.parse
from datetime import date

from v2o_dedupe import cookie_args

CACHE = os.path.expanduser(os.environ.get("V2O_CACHE", "~/.cache/v2o"))
MANUAL_PRI = ["zh-Hans", "zh-CN", "zh", "zh-Hant", "zh-TW", "en", "en-US", "en-GB"]


AR_BILI = os.path.expanduser(os.environ.get("V2O_AR_BILI", "~/.agent-reach/tools/bili-cli/venv/bin/bili"))
AR_HOME = os.path.expanduser(os.environ.get("V2O_AR_BILI_HOME", "~/.agent-reach/sessions/bili-cli"))


def log(*a):
    print("[v2o-fetch]", *a, file=sys.stderr)


TRANSIENT = re.compile(r"HTTP Error (412|429|567)|Too Many Requests|rate.?limit", re.I)
COOKIE_ERR = re.compile(r"cookies? (?:are|is) (?:no longer valid|expired|invalid)|"
                        r"account cookies|login required|需要登录|登录后", re.I)
COOKIE_BAD = []  # 本次抓取中发现的 cookie 问题（过期 / 站点要求登录）；最终失败时据此报退出码 5
# 失败归类（第五轮评审 #2），按顺序匹配第一个；YouTube「确认不是机器人」单独成类，不再算 cookie 过期
FAIL_CLASSES = [
    ("rate_limit", re.compile(r"HTTP Error (412|429|567)|Too Many Requests|rate.?limit", re.I)),
    ("bot_check", re.compile(r"not a bot|confirm you.?re not|bot detection|captcha", re.I)),
    # 第六轮 #1：去掉过宽的 premium / 付费 / 仅.*可见 / 大会员（B 站真实报错文案未核对，不凭猜测写）
    ("age_or_member", re.compile(r"confirm your age|age.?restrict|members.?only|join this channel", re.I)),
    ("private", re.compile(r"Private video", re.I)),  # 补 cookie 可能就能抓，不算永久失败
    ("unavailable", re.compile(r"Video unavailable|has been removed|available in your country|geo.?restrict|"
                               r"does not exist|404: Not Found|视频不见了|稿件不可见", re.I)),
    ("extractor_broken", re.compile(r"Unable to extract|nsig|Requested format is not available|player response|"
                                    r"KeyError|n challenge|signature", re.I)),
    ("network", re.compile(r"timed? ?out|Temporary failure in name resolution|Name or service not known|"
                           r"Connection (?:reset|refused)|Network is unreachable|SSL", re.I)),
    ("cookie", COOKIE_ERR),
]
def atomic_write(p, text):
    """写满、fsync 后再替换（外部评审 #4）：中途被杀也不会留下半截文件。"""
    with open(p + ".tmp", "w", encoding="utf-8") as f:
        f.write(text); f.flush(); os.fsync(f.fileno())
    os.replace(p + ".tmp", p)


def cache_problems(work):
    """命中缓存前的完整性检查；返回问题列表，空表示可以复用（没有缓存也返回空，走正常抓取）。"""
    t, m = f"{work}/transcript.md", f"{work}/meta.json"
    if not os.path.exists(t):
        return []
    bad = []
    try:
        meta = json.load(open(m, encoding="utf-8"))
        if not isinstance(meta, dict) or not (meta.get("id") or meta.get("title")):
            bad.append("meta.json 缺 id / title")
    except (OSError, ValueError) as e:
        bad.append(f"meta.json 读不出（{type(e).__name__}）")
    if os.path.getsize(t) == 0:
        bad.append("transcript.md 是空的")
    return bad


LAST_FAIL = {}  # 最近一次 yt-dlp 失败的归类，die() 时写到 V2O_FETCH_FAIL 指定的文件，供 runs.jsonl 记录
STALE_DAYS = 30


def classify(stderr):
    """→ (类别, 关键行)。先只在 ERROR 行里按 FAIL_CLASSES 顺序匹配（WARNING 不参与，第六轮 #1），
    没有 ERROR 行才退回全部行。关键行取匹配行（没有就取最后一条 ERROR 行或最后一行），截断到 200 字符，
    去掉 cookie 值和本机家目录。"""
    lines = [l.strip() for l in (stderr or "").splitlines() if l.strip()]
    errs = [l for l in lines if l.startswith("ERROR")] or lines
    cls, key = "other", None
    for name, rx in FAIL_CLASSES:
        hit = next((l for l in errs if rx.search(l)), None)
        if hit:
            cls, key = name, hit
            break
    if key is None:
        key = next((l for l in reversed(lines) if "ERROR" in l), lines[-1] if lines else "")
    key = re.sub(r"(SESSDATA|bili_jct|SID|HSID|SSID|APISID|SAPISID|__Secure-[\w-]+|cookie)=\S+", r"\1=<…>", key, flags=re.I)
    key = key.replace(os.path.expanduser("~"), "~")
    return cls, key[:200]


def ytdlp_age_days(ver):
    """yt-dlp 版本号是日期（2026.10.26）→ 距今天数；认不出返回 None。"""
    m = re.match(r"(\d{4})\.(\d{1,2})\.(\d{1,2})", ver or "")
    return (date.today() - date(*map(int, m.groups()))).days if m else None


def write_fail(code, msg=()):
    p = os.environ.get("V2O_FETCH_FAIL")
    if not p:
        return
    if not LAST_FAIL and msg:  # 不是 yt-dlp 报错（无字幕、ASR 失败等）：用 die 的说明归类
        cls, key = classify(" ".join(str(m) for m in msg))
        LAST_FAIL.update(fail_class=cls, fail_line=key)
    if not LAST_FAIL:
        return
    try:
        rec = dict(LAST_FAIL, fail_exit=code)
        with open(p, "w", encoding="utf-8") as f:
            json.dump(rec, f, ensure_ascii=False)
    except OSError:
        pass


def die(code, *msg):
    """抓取失败退出：若发现过 cookie 问题，把 3（无字幕）/ 4（下载失败）改报 5，原因码记 fetch_cookie。"""
    if msg:
        log(*msg)
    if code in (3, 4) and COOKIE_BAD:
        log("cookie 问题：", "；".join(COOKIE_BAD), "——重新导出 cookies.txt 或运行 agent-reach login bilibili 后重试")
        code = 5
    write_fail(code, msg)
    sys.exit(code)  # exit: 3,4,5


def ytdlp(args, check=True):
    """调 yt-dlp。遇到 412/429/567 限流按指数退避（带抖动）重试，最多 FETCH_RETRIES 次（第四轮评审 #7）。"""
    cmd = ["yt-dlp", "--no-playlist"] + cookie_args()  # 不加 --no-warnings：失败归类要看 warning（第五轮 #2）
    retries = int(os.environ.get("V2O_FETCH_RETRIES", "3"))
    base = float(os.environ.get("V2O_FETCH_BACKOFF", "20"))
    for i in range(retries + 1):
        r = subprocess.run(cmd + args, capture_output=True, text=True)
        if r.returncode == 0 or not TRANSIENT.search(r.stderr or "") or i == retries:
            break
        wait = base * 2 ** i * random.uniform(0.8, 1.2)
        log(f"站点限流（{TRANSIENT.search(r.stderr)[0]}），{wait:.0f} 秒后第 {i + 1} 次重试")
        time.sleep(wait)
    if r.returncode != 0:
        cls, key = classify(r.stderr)
        LAST_FAIL.clear(); LAST_FAIL.update(fail_class=cls, fail_line=key)
        if cls == "cookie":
            COOKIE_BAD.append("站点要求登录或 cookie 无效")
        elif cls == "bot_check":
            log("站点要求验证不是机器人：设 V2O_COOKIES_BROWSER=chrome（用浏览器登录态）或升级 yt-dlp 后重试")
        if cls in ("bot_check", "extractor_broken"):
            try:
                ver = subprocess.run(["yt-dlp", "--version"], capture_output=True, text=True, timeout=10).stdout.strip()
            except Exception:
                ver = ""
            age = ytdlp_age_days(ver)
            LAST_FAIL.update(ytdlp=ver, ytdlp_age_days=age)
            if age is not None and age > STALE_DAYS:
                log(f"yt-dlp {ver} 已发布 {age} 天，站点改版后旧版常会失效：brew upgrade yt-dlp 或 pip install -U yt-dlp")
    if check and r.returncode != 0:
        die(4, r.stderr.strip()[-800:])
    return r


def bili_cookie_expired():
    """V2O_COOKIES_FILE 里 B 站 SESSDATA 的过期时间已过 → 返回说明，否则 None（没有文件或没有该 cookie 也返回 None）。"""
    p = os.path.expanduser(os.environ.get("V2O_COOKIES_FILE") or "~/.config/v2o/cookies.txt")
    try:
        for line in open(p, encoding="utf-8", errors="ignore"):
            t = line.rstrip("\n").split("\t")
            if len(t) >= 7 and "bilibili.com" in t[0] and t[5] == "SESSDATA":
                exp = int(t[4] or 0)
                if 0 < exp < time.time():
                    return f"B 站 SESSDATA 已于 {time.strftime('%Y-%m-%d', time.localtime(exp))} 过期（{p}）"
                return None
    except (OSError, ValueError):
        return None
    return None


def pick_lang(meta):
    manual = meta.get("subtitles") or {}
    auto = meta.get("automatic_captions") or {}
    manual = {k: v for k, v in manual.items() if k != "live_chat"}
    for k in MANUAL_PRI:
        if k in manual:
            return k, "manual"
    if manual:  # 有人工字幕但不在列表里，取第一个（原语言）
        return next(iter(manual)), "manual"
    # 自动字幕：原语言 ASR（-orig）优先，避免机器翻译过的中文
    orig = [k for k in auto if k.endswith("-orig")]
    if orig:
        return orig[0], "auto"
    vlang = meta.get("language")
    for k in [vlang, "en", "zh-Hans", "zh"]:
        if k and k in auto:
            return k, "auto"
    return None, None


def ts(sec):
    sec = int(sec)
    h, m, s = sec // 3600, sec % 3600 // 60, sec % 60
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


def parse_srt(path):
    txt = open(path, encoding="utf-8", errors="ignore").read()
    cues = []
    for block in re.split(r"\n\s*\n", txt.replace("\r", "")):
        m = re.search(r"(\d+):(\d+):(\d+)[,.](\d+)\s*-->", block)
        if not m:
            continue
        start = int(m[1]) * 3600 + int(m[2]) * 60 + int(m[3])
        lines = block.split("\n")
        idx = next(i for i, l in enumerate(lines) if "-->" in l)
        text = [html.unescape(re.sub(r"<[^>]+>", "", l)).strip() for l in lines[idx + 1:]]
        cues.append((start, [t for t in text if t]))
    return cues


def dedupe(cues):
    """YouTube 自动字幕的滚动重复：一行会在相邻 cue 里重复出现。"""
    out, last = [], ""
    for start, lines in cues:
        for line in lines:
            if line == last or (last and last.endswith(line)):
                continue
            if last and line.startswith(last):  # 增长型重复
                out[-1] = (out[-1][0], line)
            else:
                out.append((start, line))
            last = line
    return out


def build_transcript(lines, chapters, duration, step=60):
    joiner = "" if sum(len(re.findall(r"[一-鿿]", l)) for _, l in lines[:50]) > 30 else " "
    # 分块：有章节按章节，否则长视频每 15 分钟一块
    if chapters:
        blocks = [(c.get("start_time", 0), c.get("title", "")) for c in chapters]
    elif duration and duration > 40 * 60:
        blocks = [(t, f"第 {i+1} 块") for i, t in enumerate(range(0, int(duration), 900))]
    else:
        blocks = [(0, "")]
    out, seg_start, buf, bi = [], None, [], -1

    def flush():
        if buf:
            out.append(f"[{ts(seg_start)}] " + joiner.join(buf))

    for start, line in lines:
        while bi + 1 < len(blocks) and start >= blocks[bi + 1][0]:
            flush(); buf, seg_start = [], None
            bi += 1
            if blocks[bi][1]:
                out.append(f"\n## [{ts(blocks[bi][0])}] {blocks[bi][1]}\n")
        if seg_start is None:
            seg_start = start
        if start - seg_start >= step:
            flush(); buf, seg_start = [], start
        buf.append(line)
    flush()
    return "\n".join(out).strip() + "\n"


def cookie_credential():
    """从 V2O_COOKIES_FILE（Netscape 格式）取 B 站登录 cookie，拼成 bili-cli 的 credential；没有 SESSDATA 返回 None。"""
    p = os.path.expanduser(os.environ.get("V2O_COOKIES_FILE") or "~/.config/v2o/cookies.txt")
    want = {"SESSDATA": "sessdata", "bili_jct": "bili_jct", "buvid3": "buvid3", "buvid4": "buvid4",
            "DedeUserID": "dedeuserid"}
    cred = {v: "" for v in want.values()}
    try:
        for line in open(p, encoding="utf-8", errors="ignore"):
            t = line.rstrip("\n").split("\t")
            if len(t) >= 7 and "bilibili.com" in t[0] and t[5] in want:
                cred[want[t[5]]] = t[6]
    except OSError:
        return None
    if not cred["sessdata"]:
        return None
    cred["saved_at"] = time.time()  # 不带 saved_at 会被 bili-cli 当作过期，转去读本机浏览器 cookie
    return cred


def ar_bili(bvid, subtitle=False):
    """调用 Agent Reach 安装的 bili-cli，返回其 data 字段；没装、失败或超时返回 None。
    登录态优先用 Agent Reach 自己的；它没登录（扫码可能存下空凭证）就用 v2o cookies.txt 临时造一份，用完即删。"""
    if not os.access(AR_BILI, os.X_OK):
        return None
    cmd = [AR_BILI, "video", bvid, "--json"] + (["--subtitle"] if subtitle else [])
    home, tmp = AR_HOME, None
    if subtitle and not ar_logged_in():
        cred = cookie_credential()
        if cred:
            import tempfile
            tmp = tempfile.mkdtemp(prefix="v2o-bili-")
            os.makedirs(f"{tmp}/.bilibili-cli", mode=0o700)
            fd = os.open(f"{tmp}/.bilibili-cli/credential.json", os.O_WRONLY | os.O_CREAT, 0o600)
            with os.fdopen(fd, "w") as f:
                json.dump(cred, f)
            home = tmp
            log("Agent Reach 未登录，借用 v2o cookies.txt 的 B 站登录")
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=180,
                           env=dict(os.environ, HOME=home, USERPROFILE=home))
        d = json.loads(r.stdout[r.stdout.index("{"):])
    except subprocess.TimeoutExpired:
        log("Agent Reach bili-cli 超时"); return None
    except OSError as e:
        log("Agent Reach bili-cli 无法运行:", e); return None
    except ValueError:
        log("Agent Reach bili-cli 输出不是 JSON（格式可能变了）:", (r.stdout or r.stderr)[:200]); return None
    finally:
        if tmp:
            shutil.rmtree(tmp, ignore_errors=True)
    if not d.get("ok"):
        log("Agent Reach bili-cli:", (d.get("error") or {}).get("message", "失败"))
        return None
    return d.get("data") or {}


def ar_bili_meta(bvid, url):
    v = (ar_bili(bvid) or {}).get("video")
    if not v:
        return None
    log("元数据来自 Agent Reach（yt-dlp 失败）")
    return {"id": v.get("bvid") or bvid, "title": v.get("title"), "uploader": (v.get("owner") or {}).get("name"),
            "duration": v.get("duration_seconds") or 0, "description": v.get("description") or "",
            "webpage_url": v.get("url") or url, "extractor": "BiliBili", "v2o_source": "agent-reach",
            **_ar_stats(v)}


def _ar_stats(v):
    """Agent Reach 的热度字段 → yt-dlp 同名字段（只补存，缺的不写；供 v2o nightbench 选题加权）。"""
    st = v.get("stat") if isinstance(v.get("stat"), dict) else {}
    g = lambda *ks: next((x for x in (v.get(k, st.get(k)) for k in ks) if isinstance(x, (int, float))), None)
    out = {"view_count": g("view", "view_count", "play"), "like_count": g("like", "like_count"),
           "comment_count": g("reply", "comment_count"), "repost_count": g("share", "repost_count"),
           "favorite_count": g("favorite", "favorite_count"), "coin_count": g("coin", "coin_count"),
           "danmaku_count": g("danmaku", "danmaku_count"), "timestamp": g("pubdate", "timestamp")}
    return {k: x for k, x in out.items() if x is not None}


def ar_logged_in():
    """扫码流程可能「成功退出」却存下空凭证，所以要看 sessdata 是否非空，不能只看文件在不在。"""
    try:
        d = json.load(open(f"{AR_HOME}/.bilibili-cli/credential.json", encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return bool(str(d.get("sessdata") or "").strip())


def ar_bili_srt(bvid, work):
    """用 Agent Reach 取 B 站字幕（带时间轴），写成 srt；取不到返回 None。"""
    sub = (ar_bili(bvid, subtitle=True) or {}).get("subtitle") or {}
    raw = [i for i in sub.get("items") or [] if isinstance(i, dict)]
    if raw and not all({"from", "to", "content"} <= set(i) for i in raw):  # 上游改了字段名：明确报错，不用默认值糊过去
        log("Agent Reach 字幕格式变了（条目缺 from/to/content 字段：" + ",".join(sorted(raw[0])) + "），请升级或检查 bili-cli")
        return None
    items = [i for i in raw if (i.get("content") or "").strip()]
    if not items:
        log("Agent Reach 也没取到字幕" + ("" if ar_logged_in() or cookie_credential() else
                                     "（未登录或登录没完成：运行 agent-reach login bilibili，扫码后在手机上点「确认登录」）"))
        return None

    def t(x):
        ms = int(round(float(x) * 1000))
        return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"
    path = f"{work}/sub.agent-reach.srt"
    with open(path, "w", encoding="utf-8") as f:
        for n, i in enumerate(items, 1):
            f.write(f"{n}\n{t(i['from'])} --> {t(i['to'])}\n{i['content'].strip()}\n\n")
    log(f"字幕来自 Agent Reach：{len(items)} 条")
    return path


def sanity(lines, dur):
    """字幕完整性闸门（对 yt-dlp / Agent Reach / ASR 三个来源都生效）。返回问题描述，没问题返回 None。
    门槛来自 44 篇缓存字幕的实测：正常字幕最后一句都在时长的 94% 以后、约每分钟 1 个起点、没有倒序。"""
    st = [int(t) for t, _ in lines]
    if not st:
        return "字幕为空"
    if dur and max(st) < 0.8 * dur:
        return f"字幕只到 {ts(max(st))}，视频长 {ts(dur)}（不足 80%），可能被截断"
    if dur and len(set(st)) < max(3, dur / 300):
        return f"只有 {len(set(st))} 个不同起点（{ts(dur)} 的视频至少应有 {int(max(3, dur / 300))} 个），时间轴可能丢失"
    back = sum(1 for a, b in zip(st, st[1:]) if b < a)
    if back > 0.05 * len(st):
        return f"{back} 处时间倒序（共 {len(st)} 条），时间轴可能错乱"
    return None


def ytdlp_srt(url, work, lang, kind):
    """yt-dlp 字幕写到固定前缀 sub.ytdlp.*，先清旧文件，避免选到上次的或别的来源的 srt。"""
    for f in glob.glob(f"{work}/sub.ytdlp*.srt"):
        os.remove(f)
    log(f"字幕: {lang} ({'人工' if kind == 'manual' else '自动'})")
    flag = "--write-subs" if kind == "manual" else "--write-auto-subs"
    ytdlp(["--skip-download", flag, "--sub-langs", lang, "--convert-subs", "srt",
           "-o", f"{work}/sub.ytdlp.%(ext)s", url], check=False)
    found = sorted(glob.glob(f"{work}/sub.ytdlp*.srt"))
    return found[0] if found else None


def pick_source(srcs, dur):
    """按顺序试字幕来源 [(kind, lang, 取 srt 路径的函数)]：每个都过 sanity，不合格就降级到下一个（第三轮评审 #5）。
    返回 (lines, kind, lang, None) 或 (None, None, None, 原因)。"""
    bad = []
    for kind, lang, get in srcs:
        try:
            srt = get()
        except Exception as e:  # 某个来源出错（如 ASR 下载失败）不影响尝试下一个
            log(f"字幕来源 {kind} 出错: {type(e).__name__}: {e}")
            srt = None
        if not srt:
            continue
        lines = dedupe(parse_srt(srt))
        why = sanity(lines, dur)
        if not why:
            return lines, kind, lang, None
        log(f"字幕不完整（来源 {kind}，{srt}）: {why}，试下一个来源")
        bad.append(f"{kind}: {why}")
    if bad:
        return None, None, None, "字幕不完整: " + "；".join(bad)
    return None, None, None, "没有字幕，也没有安装 mlx_whisper（pip install mlx-whisper）"


def ts_link_base(url, extractor):
    p = urllib.parse.urlparse(url)
    q = [(k, v) for k, v in urllib.parse.parse_qsl(p.query) if k not in ("t", "start")]
    base = urllib.parse.urlunparse(p._replace(query=urllib.parse.urlencode(q)))
    sep = "&" if q else "?"
    if "youtube" in extractor.lower():
        return base + sep + "t={sec}s"
    return base + sep + "t={sec}"


def local_id(url):
    """常见链接本地解析出缓存键，命中缓存时完全不联网。"""
    m = re.search(r"(?:youtube\.com/(?:watch\?.*?v=|shorts/|live/)|youtu\.be/)([\w-]{11})", url)
    if m:
        return f"youtube-{m[1]}"
    m = re.search(r"bilibili\.com/video/(BV\w{10})", url)
    if m:
        p = re.search(r"[?&]p=(\d+)", url)
        return f"bilibili-{m[1]}" + (f"_p{p[1]}" if p and p[1] != "1" else "")
    return None


def audio_duration(path):
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=nw=1:nk=1", path],
                       capture_output=True, text=True)
    try:
        return float(r.stdout.strip())
    except ValueError:
        return 0.0


def srt_ts(sec):
    return f"{int(sec // 3600):02d}:{int(sec % 3600 // 60):02d}:{int(sec % 60):02d},000"


def transcribe_chunks(audio, work, run_chunk, chunk=600):
    """把音频按 chunk 秒切块逐块转写，每块的 srt 落盘做检查点：中途失败或被杀，重跑只转写缺的块（第四轮评审 #7）。
    run_chunk(块音频, 输出目录) 负责转写一块并在输出目录写出同名 .srt。返回合并后的 audio.srt 路径。"""
    dur = audio_duration(audio)
    d = f"{work}/asr_chunks"
    os.makedirs(d, exist_ok=True)
    n = max(1, -(-int(dur) // chunk)) if dur > chunk * 1.2 else 1
    merged = []
    for i in range(n):
        base = f"{d}/chunk-{i:03d}"
        if not (os.path.exists(base + ".srt") and os.path.getsize(base + ".srt")):
            if n == 1:
                src = audio
            else:
                src = base + ".m4a"
                if not os.path.exists(src):
                    subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", str(i * chunk), "-t", str(chunk),
                                    "-i", audio, "-c", "copy", src + ".tmp.m4a"], check=True)
                    os.replace(src + ".tmp.m4a", src)
            log(f"转写第 {i + 1}/{n} 块")
            run_chunk(src, d, base)
            os.remove(src) if src != audio and os.path.exists(src) else None
        for t, lines in parse_srt(base + ".srt"):
            merged.append((t + i * chunk, lines))
    out = f"{work}/audio.srt"
    with open(out + ".tmp", "w", encoding="utf-8") as f:
        for k, (t, lines) in enumerate(merged):
            end = merged[k + 1][0] if k + 1 < len(merged) else t + 2
            f.write(f"{k + 1}\n{srt_ts(t)} --> {srt_ts(max(end, t + 1))}\n" + "\n".join(lines) + "\n\n")
    os.replace(out + ".tmp", out)
    return out


def transcribe_audio(url, work):
    exe = shutil.which("mlx_whisper")
    if not exe or not shutil.which("ffmpeg"):
        return None
    log("无字幕，下载音频用 mlx_whisper 本机转写（较慢，按 10 分钟分块，可断点续转）…")
    if not os.path.exists(f"{work}/audio.m4a"):  # 已下好的音频直接复用；yt-dlp 自己会续传 .part
        ytdlp(["-x", "--audio-format", "m4a", "-o", f"{work}/audio.%(ext)s", url])
    model = os.environ.get("V2O_WHISPER_MODEL", "mlx-community/whisper-large-v3-turbo")

    def run_chunk(src, outdir, base):
        # 关闭上文依赖并过滤静音幻听，否则可能用重复的幻听文本吞掉片尾内容
        subprocess.run([exe, src, "--model", model, "--condition-on-previous-text", "False",
                        "--word-timestamps", "True", "--hallucination-silence-threshold", "2",
                        "--output-format", "srt", "--output-dir", outdir, "--output-name", os.path.basename(base)],
                       check=True)
    return transcribe_chunks(f"{work}/audio.m4a", work, run_chunk, int(os.environ.get("V2O_ASR_CHUNK", "600")))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("url")
    ap.add_argument("--focus", default="")
    ap.add_argument("--refresh", action="store_true", help="忽略缓存重新下载")
    a = ap.parse_args()
    if not re.match(r"https?://", a.url):
        log("不是合法链接:", a.url); sys.exit(2)

    vid = local_id(a.url) or ytdlp(["--print", "%(extractor)s-%(id)s", "--skip-download", a.url]
                                   ).stdout.strip().splitlines()[-1]
    vid = re.sub(r"[^\w.-]", "_", vid)
    work = os.path.join(CACHE, vid)
    os.makedirs(work, exist_ok=True)
    meta_p = f"{work}/meta.json"
    bm = re.match(r"bilibili-(BV\w{10})$", vid)  # 分 P 视频不走备用来源（bili-cli 只取第一 P 字幕）
    bvid = bm[1] if bm else None
    exp = bvid and bili_cookie_expired()
    if exp:  # 不拦：公开视频不登录也能抓；只在最终失败时把原因归到 cookie
        log("提醒：" + exp + "，B 站字幕可能取不到")
        COOKIE_BAD.append(exp)

    bad = [] if a.refresh else cache_problems(work)
    if bad:  # 外部评审 #4：命中缓存也要核对，损坏的文件删掉重抓，不把坏数据交给后面
        log("缓存损坏，重新抓取:", "；".join(bad))
        for f in ("transcript.md", "ctx.json") + (("meta.json",) if any(b.startswith("meta.json") for b in bad) else ()):
            if os.path.exists(f"{work}/{f}"):
                os.remove(f"{work}/{f}")
    if a.refresh or not os.path.exists(f"{work}/transcript.md"):
        if a.refresh or not os.path.exists(meta_p) or os.path.getsize(meta_p) == 0:
            r = ytdlp(["--skip-download", "--dump-single-json", a.url], check=False)
            if r.returncode == 0:
                raw = r.stdout
                json.loads(raw)
            else:  # B 站新页面常让 yt-dlp 解析失败：改用 Agent Reach 取元数据
                log(r.stderr.strip()[-400:])
                m = bvid and ar_bili_meta(bvid, a.url)
                if not m:
                    die(4)  # 不留空缓存
                raw = json.dumps(m, ensure_ascii=False)
            atomic_write(meta_p, raw)
        meta = json.load(open(meta_p))
        lang, kind = pick_lang(meta)
        dur = int(meta.get("duration") or 0)
        srcs = []
        if lang and meta.get("v2o_source") != "agent-reach":
            srcs.append((kind, lang, lambda l=lang, k=kind: ytdlp_srt(a.url, work, l, k)))
        if bvid:
            srcs.append(("agent-reach", "zh", lambda: ar_bili_srt(bvid, work)))
        srcs.append(("asr", "auto", lambda: transcribe_audio(a.url, work)))
        lines, kind, lang, why = pick_source(srcs, dur)
        if lines is None:  # 不写 transcript.md，下次重跑会重新抓取，不会把残缺字幕留在缓存里
            die(3, why)
        atomic_write(f"{work}/transcript.md", build_transcript(lines, meta.get("chapters"), meta.get("duration")))
        sub_info = {"lang": lang, "kind": kind}
    else:
        log("命中缓存:", work)
        meta = json.load(open(meta_p))
        try:
            sub_info = json.load(open(f"{work}/ctx.json", encoding="utf-8")).get("subtitle") or {}
        except (OSError, ValueError, AttributeError):
            sub_info = {}

    up = meta.get("upload_date") or ""
    ctx = {
        "url": meta.get("webpage_url") or a.url,
        "id": meta.get("id"),
        "title": meta.get("title"),
        "channel": meta.get("uploader") or meta.get("channel"),
        "published": f"{up[:4]}-{up[4:6]}-{up[6:]}" if len(up) == 8 else "",
        "duration_sec": int(meta.get("duration") or 0),
        "duration": ts(meta.get("duration") or 0),
        "chapters": [{"start": ts(c.get("start_time", 0)), "title": c.get("title")}
                     for c in (meta.get("chapters") or [])],
        "description": (meta.get("description") or "")[:3000],
        "ts_link": ts_link_base(meta.get("webpage_url") or a.url, meta.get("extractor", "")),
        "subtitle": sub_info,
        "focus": a.focus,
        "today": date.today().isoformat(),
        "work": work,
        "transcript_chars": os.path.getsize(f"{work}/transcript.md"),
    }
    atomic_write(f"{work}/ctx.json", json.dumps(ctx, ensure_ascii=False, indent=2))
    try:  # C4：vault 链接索引在这里统一生成一次，hy4 卡片与 Claude 兜底共用（只读 vault；失败不影响抓取）
        import v2o_vindex
        v2o_vindex.write(work, os.path.expanduser(os.environ.get("V2O_VAULT", "")))
    except Exception as e:  # noqa: BLE001
        log("vault 索引生成失败（不影响抓取，后面会现场扫描）:", e)
    print(work)


if __name__ == "__main__":
    main()
