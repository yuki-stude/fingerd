#!/usr/bin/env python3
"""
小さなfingerサーバー (RFC 1288)。Python 3.8以降の標準ライブラリだけで動きます。
--gopher を付けると、同じ profiles/ をGopherサーバー (RFC 1436) として出します。

- systemdのソケット起動 (LISTEN_FDS) に対応。79番/70番の確保はsystemdが行うので、
  このプロセスはroot権限なしで動きます。
- ソケット起動でないときは --port で指定したポートを自分で開きます (試験用)。

安全のための制限:
- 受け付けるクエリは1行・最大256バイト
- 読み取りタイムアウト10秒
- 同時接続数の上限
- 転送クエリ (user@host) は拒否
- ユーザー名は英数字と一部記号、または aliases.txt に書いた別名のみ
"""
import argparse
import datetime
import os
import re
import socket
import sys
import threading
import unicodedata

MAX_QUERY = 256          # バイト
TIMEOUT = 10             # 秒
MAX_CONNECTIONS = 32
SD_LISTEN_FDS_START = 3
NAME_RE = re.compile(r"^[a-z0-9._-]{1,32}$")
PAGE_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}\.txt$")   # Gopherで出すファイル名
JST = datetime.timezone(datetime.timedelta(hours=9), "JST")


def log(msg):
    print(msg, file=sys.stderr, flush=True)


class Profiles:
    """profiles/ 以下のファイルを毎回読み直す (書き換えればすぐ反映される)。"""

    def __init__(self, root):
        self.root = os.path.abspath(root)

    def _read(self, *parts):
        path = os.path.join(self.root, *parts)
        # profiles/ の外を読まないことを念のため確認
        if not os.path.abspath(path).startswith(self.root + os.sep):
            return None
        try:
            with open(path, encoding="utf-8") as f:
                return f.read()
        except (FileNotFoundError, IsADirectoryError, NotADirectoryError):
            return None

    def aliases(self):
        """aliases.txt: 「別名 = 本来のユーザー名」を1行ずつ。"""
        table = {}
        text = self._read("aliases.txt") or ""
        for line in text.splitlines():
            line = line.split("#", 1)[0].strip()
            if "=" not in line:
                continue
            alias, user = (s.strip() for s in line.split("=", 1))
            if alias and NAME_RE.match(user):
                table[normalize(alias)] = user
        return table

    def resolve(self, name):
        name = normalize(name)
        user = self.aliases().get(name, name)
        if not NAME_RE.match(user):
            return None
        if not os.path.isdir(os.path.join(self.root, user)):
            return None
        return user

    def updated(self, user):
        """profile.txt と plan.txt のうち、新しいほうの更新日時 (日本時間) を文字列で返す。"""
        times = []
        for name in ("profile.txt", "plan.txt"):
            try:
                times.append(os.path.getmtime(os.path.join(self.root, user, name)))
            except OSError:
                pass
        if not times:
            return None
        return datetime.datetime.fromtimestamp(max(times), JST).strftime("%Y-%m-%d %H:%M JST")

    def user_text(self, user):
        out = (self._read(user, "profile.txt") or "").rstrip("\n") + "\n"
        updated = self.updated(user)
        if updated:
            out += "\nLast updated: %s\n" % updated
        plan = self._read(user, "plan.txt")
        if plan is not None:
            out += "\nPlan:\n" + plan.rstrip("\n") + "\n"
        return out

    def index_text(self):
        return self._read("index.txt") or "Nothing here.\n"

    # --- Gopher用 ---

    def users(self):
        try:
            names = os.listdir(self.root)
        except OSError:
            return []
        return sorted(n for n in names
                      if NAME_RE.match(n) and os.path.isdir(os.path.join(self.root, n)))

    def pages(self, user):
        """ユーザーのフォルダにある .txt を、profile・plan・その他(名前順) の順で返す。"""
        try:
            names = os.listdir(os.path.join(self.root, user))
        except OSError:
            return []
        names = [n for n in names if PAGE_RE.match(n)]
        first = [n for n in ("profile.txt", "plan.txt") if n in names]
        return first + sorted(n for n in names if n not in first)

    def page(self, user, name):
        if not NAME_RE.match(user) or not PAGE_RE.match(name):
            return None
        return self._read(user, name)

    def gopher_intro(self):
        return self._read("gopher.txt") or ""


def normalize(name):
    # 全角英数字などを半角にそろえ、英字は小文字に
    return unicodedata.normalize("NFKC", name).strip().lower()


def answer(profiles, raw):
    """クエリのバイト列を受け取り、返す文字列を作る。"""
    try:
        query = raw.decode("utf-8")
    except UnicodeDecodeError:
        query = raw.decode("latin-1")
    query = query.strip()

    # RFC 1288 の /W (詳細表示) は受け付けて無視する
    if query[:2].upper() == "/W":
        query = query[2:].strip()

    if "@" in query:
        return "Forwarding is not supported.\n"
    if query == "":
        return profiles.index_text()
    if any(c.isspace() for c in query) or len(query) > 64:
        return "Invalid query.\n"

    user = profiles.resolve(query)
    if user is None:
        return "No such user.\n"
    return profiles.user_text(user)


# --- Gopher (RFC 1436) ---
# メニューは1行に「種類1文字+表示名 TAB セレクタ TAB ホスト TAB ポート」。
#   i = ただの文字 / 0 = テキストファイル / 1 = メニュー / 3 = エラー

PAGE_TITLES = {"profile.txt": "Profile", "plan.txt": "Plan (.plan)"}


def gopher_line(kind, label, selector="", host="error.host", port=1):
    label = label.replace("\t", " ")
    return "%s%s\t%s\t%s\t%s\n" % (kind, label, selector, host, port)


def gopher_info(text):
    return "".join(gopher_line("i", line) for line in text.rstrip("\n").split("\n")) if text else ""


def gopher_text(text):
    # 本文の最後は "." だけの行。"." で始まる行は ".." にして区別する
    lines = [("." + l) if l.startswith(".") else l for l in text.rstrip("\n").split("\n")]
    return "\n".join(lines) + "\n.\n"


def answer_gopher(profiles, raw, host, port):
    try:
        selector = raw.decode("utf-8")
    except UnicodeDecodeError:
        return gopher_line("3", "Bad selector.") + ".\n"
    # 検索語 (TAB以降) は使わない。"/" と "" はどちらもトップ
    selector = selector.split("\t", 1)[0].strip().strip("/")
    parts = selector.split("/") if selector else []

    if not parts:
        out = gopher_info(profiles.gopher_intro())
        if out:
            out += gopher_info(" ")
        for user in profiles.users():
            out += gopher_line("1", user, "/" + user, host, port)
        return out + ".\n"

    user = profiles.resolve(parts[0])
    if user is None or len(parts) > 2:
        return gopher_line("3", "Not found.") + ".\n"

    if len(parts) == 1:
        out = gopher_info(user)
        updated = profiles.updated(user)
        if updated:
            out += gopher_info("Last updated: " + updated)
        out += gopher_info(" ")
        for name in profiles.pages(user):
            title = PAGE_TITLES.get(name, name[:-4])
            out += gopher_line("0", title, "/%s/%s" % (user, name), host, port)
        out += gopher_info(" ") + gopher_line("1", "<- Back", "/", host, port)
        return out + ".\n"

    text = profiles.page(user, parts[1])
    if text is None:
        return gopher_line("3", "Not found.") + ".\n"
    return gopher_text(text)


def read_query(conn):
    buf = b""
    while b"\n" not in buf:
        chunk = conn.recv(MAX_QUERY + 2 - len(buf))
        if not chunk:
            break
        buf += chunk
        if len(buf) > MAX_QUERY + 1:
            return None
    return buf.split(b"\n", 1)[0].rstrip(b"\r")


def handle(conn, addr, respond, slots):
    try:
        conn.settimeout(TIMEOUT)
        raw = read_query(conn)
        if raw is None:
            text = "Query too long.\n"
        else:
            text = respond(raw)
        log("%s %r" % (addr[0], (raw or b"")[:64]))
        # finger (RFC 1288) もGopher (RFC 1436) も行末はCRLF
        data = text.replace("\r\n", "\n").replace("\n", "\r\n").encode("utf-8")
        conn.sendall(data)
    except (socket.timeout, OSError) as e:
        log("%s error: %s" % (addr[0], e))
    finally:
        try:
            conn.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        conn.close()
        slots.release()


def systemd_socket():
    if os.environ.get("LISTEN_PID") != str(os.getpid()):
        return None
    if int(os.environ.get("LISTEN_FDS", "0")) < 1:
        return None
    return socket.socket(fileno=SD_LISTEN_FDS_START)


def main():
    p = argparse.ArgumentParser(description="tiny finger / gopher server")
    p.add_argument("--profiles", default=os.path.join(os.path.dirname(__file__), "profiles"))
    p.add_argument("--host", default="::")
    p.add_argument("--port", type=int, default=7979)
    p.add_argument("--gopher", action="store_true", help="fingerではなくGopherとして応答する")
    p.add_argument("--gopher-host", default="localhost",
                   help="Gopherメニューのリンクに書くホスト名 (外から引ける名前にする)")
    p.add_argument("--gopher-port", type=int, default=None,
                   help="Gopherメニューのリンクに書くポート (省略時は --port、ソケット起動なら70)")
    args = p.parse_args()

    profiles = Profiles(args.profiles)
    sock = systemd_socket()
    if args.gopher:
        gport = args.gopher_port or (70 if sock is not None else args.port)
        respond = lambda raw: answer_gopher(profiles, raw, args.gopher_host, gport)
    else:
        respond = lambda raw: answer(profiles, raw)
    if sock is None:
        family = socket.AF_INET6 if ":" in args.host else socket.AF_INET
        try:
            sock = socket.socket(family, socket.SOCK_STREAM)
        except OSError:
            # IPv6が使えない環境ではIPv4だけで待ち受ける
            family, args.host = socket.AF_INET, "0.0.0.0"
            sock = socket.socket(family, socket.SOCK_STREAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        if family == socket.AF_INET6:
            sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
        sock.bind((args.host, args.port))
        sock.listen(64)
        log("listening on [%s]:%d" % (args.host, args.port))
    else:
        log("using socket from systemd")

    slots = threading.BoundedSemaphore(MAX_CONNECTIONS)
    while True:
        conn, addr = sock.accept()
        if not slots.acquire(blocking=False):
            conn.close()  # 混雑時は黙って切る
            continue
        threading.Thread(target=handle, args=(conn, addr, respond, slots), daemon=True).start()


if __name__ == "__main__":
    main()
