"""v2o 终端进度：完成的阶段留一行 ✓，进行中的阶段原地刷新（转圈 + 用时 + 明细）。

只在 bin/v2o 设置了 V2O_TTY（终端设备路径）时显示；装了 rich 用 rich，否则退回纯文本。
非终端运行（launchd、管道）时什么都不输出，日志照旧写 v2o.log。
"""
import os, sys, threading, time
from contextlib import contextmanager


def _mmss(s):
    s = int(s)
    return f"{s // 60}:{s % 60:02d}"


class UI:
    def __init__(self):
        self.out = None
        self.rich = None
        tty = os.environ.get("V2O_TTY", "")
        if not tty:
            return
        try:
            self.out = open(tty, "w", buffering=1, encoding="utf-8")
        except OSError:
            return
        try:
            from rich.console import Console
            self.rich = Console(file=self.out, force_terminal=True, highlight=False)
        except ImportError:
            pass

    def line(self, text, style=""):
        if self.rich:
            self.rich.print(text, style=style or None, markup=False)
        elif self.out:
            self.out.write(text + "\n")

    @contextmanager
    def stage(self, name):
        """with ui.stage("hy4 起草") as st: st.detail = "…"; st.done = "16,093 tokens" """
        st = type("Stage", (), {"detail": "", "done": "", "fail": ""})()
        t0 = time.time()
        if not self.out:
            yield st
            return
        stop = threading.Event()
        live = None
        if self.rich:
            from rich.live import Live
            from rich.spinner import Spinner
            from rich.table import Table
            from rich.text import Text

            def frame():
                g = Table.grid(padding=(0, 1))
                g.add_row("  ", Spinner("dots", style="cyan"), Text(name, "bold"), Text(st.detail, "cyan"),
                          Text(_mmss(time.time() - t0), "dim"))
                return g
            live = Live(frame(), console=self.rich, transient=True, refresh_per_second=8)
            live.start()

            def tick():
                while not stop.wait(0.25):
                    live.update(frame())
            threading.Thread(target=tick, daemon=True).start()
        else:
            self.out.write(f"  … {name}\n")
        try:
            yield st
        except BaseException:
            st.fail = st.fail or "中断"
            raise
        finally:
            stop.set()
            if live:
                live.stop()
            took = _mmss(time.time() - t0)
            if st.fail:
                self.line(f"  ✗ {name}  {st.fail}  {took}", "red")
            else:
                self.line(f"  ✓ {name}  {st.done}  {took}", "green" if self.rich else "")


ui = UI()
