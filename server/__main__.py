"""启动新界面：python -m server [--port 7861] [--no-browser]"""

import argparse
import os
import sys
import threading
import webbrowser

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def main():
    parser = argparse.ArgumentParser(description="QTBS 新界面")
    parser.add_argument("--port", type=int, default=7861)
    parser.add_argument("--no-browser", action="store_true")
    startup = parser.add_mutually_exclusive_group()
    startup.add_argument("--auto-update", dest="auto_update", action="store_true",
                         help="启动时排队更新本机行情")
    startup.add_argument("--no-auto-update", dest="auto_update", action="store_false",
                         help="启动后按需查询（默认，保留旧启动参数）")
    parser.set_defaults(auto_update=False)
    args = parser.parse_args()

    # 数据目录、留档目录都是相对项目根目录的路径（与旧界面一致）
    os.chdir(ROOT)

    # 数据层 / 引擎里有中文 print（如「本地数据截止…后台增量更新中」）。没设 PYTHONUTF8 时
    # 繁中 Windows 的控制台编码是 cp950，打印即抛 UnicodeEncodeError，会把整次回测弄失败。
    # 统一改成 UTF-8，编码不了的字符替换掉，打印永远不该影响回测。
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass

    import uvicorn
    from dotenv import load_dotenv

    load_dotenv(os.path.join(ROOT, ".env"))
    from server.app import create_app

    url = f"http://127.0.0.1:{args.port}"
    print(f"QTBS 新界面：{url}")
    if not args.no_browser:
        threading.Timer(1.2, lambda: webbrowser.open(url)).start()
    uvicorn.run(create_app(start_background=args.auto_update), host="127.0.0.1", port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
