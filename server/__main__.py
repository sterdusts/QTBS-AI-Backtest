"""启动新界面：python -m server [--port 7861] [--no-browser]"""

import argparse
import os
import threading
import webbrowser

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def main():
    parser = argparse.ArgumentParser(description="QTBS 新界面")
    parser.add_argument("--port", type=int, default=7861)
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()

    # 数据目录、留档目录都是相对项目根目录的路径（与旧界面一致）
    os.chdir(ROOT)

    import uvicorn
    from dotenv import load_dotenv

    load_dotenv(os.path.join(ROOT, ".env"))
    from server.app import create_app

    url = f"http://127.0.0.1:{args.port}"
    print(f"QTBS 新界面：{url}")
    if not args.no_browser:
        threading.Timer(1.2, lambda: webbrowser.open(url)).start()
    uvicorn.run(create_app(), host="127.0.0.1", port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
