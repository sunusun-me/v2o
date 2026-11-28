# 视频下载失败决策表

## 快速判断

| 现象 | 最可能原因 | 下一步 |
|---|---|---|
| `yt-dlp` 报 `Unable to extract initial state` | 站点改版，yt-dlp 解析器失效 | 见下方 A 节 |
| `yt-dlp` 报 `Sign in to confirm` / 需要登录 | 需要浏览器 cookies | 设 `V2O_COOKIES_BROWSER=chrome` |
| curl/ffmpeg 下 CDN 返回 403 | CDN 校验浏览器环境 | 见下方 B 节 |
| 浏览器能播放，但 fetch/XHR 拿不到流 | 跨域/CORS 限制 | 见下方 B 节 |
| `mlx_whisper` 未安装 | 无字幕时无法本地 ASR | `pip install mlx-whisper` |

## A. yt-dlp 解析失败

**机制**：yt-dlp 依赖页面里的 `window.__INITIAL_STATE__` 或其他标记来提取视频元数据和流地址。站点改版后这些标记消失或改变结构，提取器直接报错。

**规则**：
1. 先升级 yt-dlp：`brew upgrade yt-dlp`（不要用 pip 版，它已被 3.9 弃用且版本旧）。
2. 若仍失败，不要反复重试同一命令；直接进入手动回退流程。
3. 对于 Bilibili：2026-10 起新页面使用 `window.__MIRROR_CONFIG__` 而非 `__INITIAL_STATE__`，yt-dlp 官方提取器尚未适配。

## B. CDN 下载被拒

**机制**：视频 CDN 校验 `Referer`、`User-Agent`、buvid3 等 cookies，以及请求来源是否为真实浏览器。非浏览器请求即使带上所有头字段也会被 403。

**规则**：
1. 不要尝试用 curl/ffmpeg/curl_cffi 直接下载 CDN 地址——这些工具无法通过 CDN 的浏览器环境校验。
2. 不要尝试用浏览器 fetch/XHR 导出流——跨域策略会阻止读取响应体。
3. 正确做法：让用户手动从浏览器下载音频/视频，放到 v2o 缓存目录。
4. 文件命名任意，`v2o_fetch.py --refresh` 会自动检测并接续 ASR。

## C. 手动回退流程

```bash
# 1. 确认缓存目录
ls -la ~/.cache/v2o/bilibili-BV1pdh36pEkn/

# 2. 用户手动下载音频/视频到该目录
#    常见命名：audio.m4a、video.mp4

# 3. 刷新并接续
python3 ~/.agents/skills/video-to-obsidian/scripts/v2o_fetch.py \
  "https://www.bilibili.com/video/BV1pdh36pEkn/" \
  --refresh
```

**关键**：不要自己拼接 ffmpeg 命令去转写；让 `v2o_fetch.py` 的 `--refresh` 逻辑处理。脚本会检测现有媒体文件并调用 `mlx_whisper`。
