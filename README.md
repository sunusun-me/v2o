# v2o — 视频 / GitHub 仓库 → Obsidian 知识笔记 + Canvas

把 YouTube / B 站视频（或 GitHub 仓库）提炼成带 frontmatter、callout、`[[双链]]`、可点击时间戳的中文 Obsidian 笔记，并生成配套 Canvas。

- 起草默认用免费网关模型 hy4（OpenAI 兼容接口），确定性质检 + 修订，失败时 Claude 两级兜底（sonnet 修稿 → opus 重写）。
- 脚本做确定性的事（抓字幕、查重、校验、Canvas 布局、写入），模型只写 `note.md` 和 `canvas_spec.json`。

```bash
v2o '<URL>'          # 立即处理
v2o add '<URL>'      # 放进收件箱
v2o inbox            # 处理收件箱
v2o -s '<合集链接>'   # 合集追加
```

配置在 `~/.config/v2o/config.sh`（`V2O_VAULT`、`V2O_ENGINE`、`V2O_LLM_MODEL` 等）。设计与实测数据见 [docs/REVIEW.md](docs/REVIEW.md)，完整流程见 [SKILL.md](SKILL.md)。
