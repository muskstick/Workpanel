"""
“传话筒”：Claude Code 用工作台的工具时启动的小进程（python main.py --tool-relay），同 C# ToolRelay.RunClient。

它什么都不懂、不开窗口、不读任何设置、不载入界面库：只把标准输入里的每一行（JSON-RPC）原样送进命名管道，
把管道里来的原样写到标准输出。真正回答的是正开着的工作台（见 tool_relay）。任何一头断了就退出。

管道名和口令从环境变量来；没有就以 2 退出（检查新程序能不能启动时就靠这个）。连不上以 1 退出。
"""
import os
import sys
import threading

PIPE_VAR, TOKEN_VAR = "WORKPANEL_RELAY_PIPE", "WORKPANEL_RELAY_TOKEN"


def main(argv=None):
    name = os.environ.get(PIPE_VAR)
    token = os.environ.get(TOKEN_VAR)
    if not name or not token:
        return 2
    try:
        from multiprocessing import connection as mpc
        conn = mpc.Client(name, family="AF_PIPE", authkey=token.encode("ascii"))
    except Exception:
        return 1
    if os.name == "nt":
        try:
            import msvcrt
            msvcrt.setmode(0, os.O_BINARY)
            msvcrt.setmode(1, os.O_BINARY)
        except Exception:
            pass
    done = threading.Event()

    def up():
        """标准输入 → 管道（一行一条）。"""
        buf = b""
        try:
            while True:
                chunk = os.read(0, 65536)
                if not chunk:
                    break
                buf += chunk
                while b"\n" in buf:
                    line, buf = buf.split(b"\n", 1)
                    line = line.strip()
                    if line:
                        conn.send_bytes(line)
            if buf.strip():
                conn.send_bytes(buf.strip())
        except Exception:
            pass
        done.set()

    def down():
        """管道 → 标准输出（一条一行）。"""
        try:
            while True:
                data = conn.recv_bytes()
                out = data + b"\n"
                while out:
                    n = os.write(1, out)
                    out = out[n:]
        except Exception:
            pass
        done.set()

    threading.Thread(target=up, daemon=True).start()
    threading.Thread(target=down, daemon=True).start()
    done.wait()
    try:
        conn.close()
    except Exception:
        pass
    # 直接结束：读标准输入的线程还卡在读上，正常退出时 Python 收尾会等它
    os._exit(0)


if __name__ == "__main__":
    sys.exit(main(sys.argv))
