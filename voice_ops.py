#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""VoicePilot 语音操作：会「看」当前屏幕/窗口，替你点按钮、填表、下载。

和 fastcore 的分工：
  fastcore.py   纯本地、0ms 的固定指令（开应用/开网页/搜一下/锁屏/音量）
  voice_ops.py  需要「看一眼」再动手的多步操作（开 B 站→搜博主→最新视频→下载），
                能用公开 API 就直接拿结果（不点界面、更快更稳），
                拿不到就退回到 Win32 键鼠 + 浏览器地址栏。

对外：
    smart(text, say=print) -> dict | None   能接就接；接不了返回 None（交给大模型聊天）
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DL_DIR = Path.home() / "Downloads" / "VoicePilot"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")


def _log(rec: dict) -> None:
    p = ROOT / "logs" / "ops.jsonl"
    p.parent.mkdir(exist_ok=True)
    try:
        with open(p, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception:
        pass


_session = None


def _get_session():
    """bilibili 的公开 API 没 Cookie 会 412：先访问一次首页拿 buvid 等 Cookie。"""
    global _session
    if _session is None:
        import requests
        s = requests.Session()
        s.headers.update({"User-Agent": UA, "Referer": "https://www.bilibili.com/",
                          "Accept-Language": "zh-CN,zh;q=0.9"})
        try:
            s.get("https://www.bilibili.com/", timeout=10)
        except Exception:
            pass
        _session = s
    return _session


def _http_json(url: str, referer: str = "https://www.bilibili.com/", timeout: float = 12.0) -> dict:
    """带浏览器头 + Cookie 的 GET（412 时自动重建会话重试一次）。"""
    for attempt in range(2):
        s = _get_session()
        r = s.get(url, headers={"Referer": referer}, timeout=timeout)
        if r.status_code == 412 and attempt == 0:
            _reset_session()
            continue
        r.raise_for_status()
        return r.json()
    raise RuntimeError("bilibili API 412")


def _reset_session():
    global _session
    try:
        _session.close()
    except Exception:
        pass
    _session = None


# ---------------------------------------------------------------------------
# B 站：搜博主 → 最新视频 → 下载
# ---------------------------------------------------------------------------
def bilibili_find_user(name: str) -> dict | None:
    q = urllib.parse.quote(name.strip())
    d = _http_json(f"https://api.bilibili.com/x/web-interface/search/type?search_type=bili_user&keyword={q}",
                   referer="https://search.bilibili.com/")
    res = (d.get("data") or {}).get("result") or []
    if not res:
        return None
    # 优先名字完全一致的；否则粉丝最多的第一个
    exact = [u for u in res if u.get("uname", "").strip() == name.strip()]
    pick = exact[0] if exact else max(res, key=lambda u: u.get("fans", 0))
    return {"mid": pick["mid"], "name": pick["uname"], "fans": pick.get("fans")}


def bilibili_latest_video(name: str) -> dict | None:
    """找博主最新一条投稿：先试空间接口，被风控就用搜索接口按时间排序兜底。"""
    u = bilibili_find_user(name)
    if not u:
        return None
    v = None
    try:
        d = _http_json(f"https://api.bilibili.com/x/space/arc/search?mid={u['mid']}&ps=5&pn=1&order=pubdate",
                       referer=f"https://space.bilibili.com/{u['mid']}/video")
        if d.get("code") == 0:
            vlist = ((d.get("data") or {}).get("list") or {}).get("vlist") or []
            if vlist:
                v = vlist[0]
    except Exception:
        v = None
    if not v:
        # 兜底：搜视频按发布时间排序，选作者匹配的
        q = urllib.parse.quote(u["name"])
        try:
            d = _http_json(f"https://api.bilibili.com/x/web-interface/search/type?search_type=video&keyword={q}&order=pubdate&page=1",
                           referer="https://search.bilibili.com/")
            for x in ((d.get("data") or {}).get("result") or []):
                if x.get("author") == u["name"]:
                    v = {"bvid": x.get("bvid"), "title": re.sub(r"<[^>]+>", "", x.get("title", "")),
                         "created": x.get("pubdate")}
                    break
        except Exception:
            pass
    if not v:
        return None
    return {"mid": u["mid"], "author": u["name"], "bvid": v.get("bvid"),
            "title": re.sub(r"<[^>]+>", "", v.get("title", "")),
            "url": f"https://www.bilibili.com/video/{v.get('bvid')}",
            "created": v.get("created")}


def download_video(bvid: str, out_dir: str | None = None) -> dict:
    """下载：优先 yt-dlp + 自带 ffmpeg 合并高画质；失败再退 html5 直链。"""
    out_dir = out_dir or str(DL_DIR)
    os.makedirs(out_dir, exist_ok=True)
    url = f"https://www.bilibili.com/video/{bvid}"
    try:
        import yt_dlp  # type: ignore
    except Exception:
        yt_dlp = None
    ff = ROOT / ".cache" / "ffmpeg" / "bin" / "ffmpeg.exe"
    ff_dir = str(ff.parent) if ff.exists() else None
    if yt_dlp is not None:
        opts = {"outtmpl": os.path.join(out_dir, "%(title)s [%(id)s].%(ext)s"),
                "quiet": True, "no_warnings": True, "noplaylist": True, "noprogress": True,
                "logtostderr": False,
                "format": "bestvideo[height<=1080]+bestaudio/best[height<=1080]/best"}
        if ff_dir:
            opts["ffmpeg_location"] = ff_dir
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(url, download=True)
                fp = ydl.prepare_filename(info)
                if not fp.lower().endswith((".mp4", ".mkv", ".webm")):
                    fp = os.path.splitext(fp)[0] + ".mp4"
            return {"ok": True, "file": fp, "title": info.get("title"), "how": "yt-dlp"}
        except Exception as e:
            last_err = str(e)[:120]
    else:
        last_err = "yt-dlp missing"
    # 兜底：拿可播地址直接下（官方 html5 接口，普通清晰度但稳定）
    d = _http_json(f"https://api.bilibili.com/x/web-interface/view?bvid={bvid}")
    title = (d.get("data") or {}).get("title", bvid)
    cid = (d.get("data") or {}).get("cid")
    p = _http_json(f"https://api.bilibili.com/x/player/playurl?bvid={bvid}&cid={cid}&qn=64&fnval=1&platform=html5")
    du = ((p.get("data") or {}).get("durl") or [{}])[0].get("url")
    if not du:
        return {"ok": False, "error": "拿不到视频地址（可能被风控）"}
    fp = os.path.join(out_dir, re.sub(r'[\\/:*?"<>|]', "_", title)[:80] + ".mp4")
    req = urllib.request.Request(du, headers={"User-Agent": UA, "Referer": url})
    with urllib.request.urlopen(req, timeout=30) as r, open(fp, "wb") as f:
        while True:
            b = r.read(1 << 16)
            if not b:
                break
            f.write(b)
    return {"ok": True, "file": fp, "title": title, "how": "playurl"}


# ---------------------------------------------------------------------------
# 智能路由：语音说一句 → 拆成小步骤（每步都是本地的）
# ---------------------------------------------------------------------------
_STOP_PREFIX = r"^(?:帮我|请|给我|麻烦|你|能不能|可以|能不能帮我|请你|能不能给我)+"
_VERBS = r"(?:打开|搜一下|搜索|搜|查找|看看|看|播放|下载|保存|找到|找)"


def parse(text: str) -> dict | None:
    """识别「B 站/博主/视频/下载」相关的整句意图。"""
    t = (text or "").strip()
    if not t:
        return None
    low = t.lower()
    is_bili = any(k in low for k in ("哔哩哔哩", "b站", "bilibili", "b 站", "b站"))
    has_video = ("视频" in t) or ("博主" in t) or ("up主" in t) or ("投稿" in t)
    if not is_bili and not has_video:
        return None
    if "下载" in t or "保存" in t or "存下来" in t:
        return {"kind": "bili_download", "raw": t}
    if "最新" in t or "最近" in t or "更新" in t:
        name = re.sub(r".*(?:打开|搜一下|搜索|搜|看看|看|找)\s*", "", t)
        name = re.sub(r"(?:的)?(?:最新|最近|更新|视频|投稿).*$", "", name).strip(" ，。,.!！?？")
        name = re.sub(r"^(?:哔哩哔哩|b站|bilibili)[上里]?(?:的一个|一个|的)?", "", name, flags=re.I)
        return {"kind": "bili_latest_video", "name": name or None, "raw": t}
    if "博主" in t or "up主" in t or "up 主" in t:
        name = re.sub(r".*(?:搜索|搜一下|搜|查找|找|看看|看)\s*", "", t)
        name = re.sub(r"(?:的)?(?:账号|主页|频道|博主|up主|up 主).*$", "", name).strip(" ，。,.!！?？")
        if name:
            return {"kind": "bili_search_user", "name": name, "raw": t}
        return {"kind": "bili_open", "raw": t}
    m = re.search(r"(?:搜索|搜一下|搜|查找)\s*(.+)$", t)
    if m and is_bili:
        q = re.sub(r"(?:的)?(?:视频|账号|主页|博主|up主|up 主)$", "", m.group(1)).strip(" ，。,.!！?？")
        if q:
            return {"kind": "bili_search", "q": q, "raw": t}
    if "哔哩哔哩" in low or "b站" in low or "bilibili" in low:
        return {"kind": "bili_open", "raw": t}
    return None


# 最近打开过的视频：说「下载这个视频」时直接用它
LAST = {"video": None}


def _last_video():
    return LAST.get("video")


def smart_sync(text: str, say=None) -> dict | None:
    act = parse(text)
    if not act:
        return None
    say = say or (lambda s: None)
    kind = act["kind"]
    t0 = time.time()
    if kind == "bili_open":
        import webbrowser
        webbrowser.open("https://www.bilibili.com")
        say("打开了哔哩哔哩。")
        r = {"ok": True, "kind": kind}
    elif kind == "bili_search":
        import urllib.parse as up
        import webbrowser
        webbrowser.open("https://search.bilibili.com/all?keyword=" + up.quote(act["q"]))
        say("打开了搜索结果。")
        r = {"ok": True, "kind": kind, "q": act["q"]}
    elif kind == "bili_search_user":
        u = bilibili_find_user(act["name"])
        if not u:
            say(f"没找到叫{act['name']}的博主。")
            r = {"ok": False, "kind": kind, "error": "not found"}
        else:
            say(f"找到了，{u['name']}。")
            r = {"ok": True, "kind": kind, **u}
    elif kind == "bili_latest_video":
        name = act.get("name")
        if not name:
            say("这是哪个博主的视频？说个名字。")
            r = {"ok": False, "kind": kind, "error": "need name"}
        else:
            v = bilibili_latest_video(name)
            if not v:
                say(f"没找到{name}的视频。")
                r = {"ok": False, "kind": kind, "error": "not found"}
            else:
                import webbrowser
                webbrowser.open(v["url"])
                LAST["video"] = v
                say(f"打开了{v['author']}的最新视频。")
                r = {"ok": True, "kind": kind, **v}
    elif kind == "bili_download":
        # 从话里找博主名，或问一句先用最近打开的视频
        # 例：下载何同学的最新视频 / 把我刚才打开的那个视频下载下来
        name = re.search(r"(?:下载|保存)(?:一下)?\s*(.+?)(?:的)?(?:视频|投稿)?$", text)
        cand = name.group(1).strip(" ，。,.!！?？") if name else ""
        cand = re.sub(r"^(?:一下)?(?:这个|那个|它|刚才(?:那个|这个)?|刚打开的?)(?:视频)?$", "", cand).strip()
        cand = re.sub(r"^(?:哔哩哔哩|b站|bilibili)[上里]?(?:的)?", "", cand, flags=re.I).strip()
        cand = re.sub(r"(?:的)?(?:最新|最近)?(?:视频|投稿)$", "", cand).strip(" ，。,.!！?？")
        if cand in ("一下", "这个", "那个", "它", "刚才", "刚打开"):
            cand = ""
        v = None
        if cand and re.match(r"^[\u4e00-\u9fffA-Za-z0-9_]{2,20}$", cand):
            v = bilibili_latest_video(cand)
        elif not cand or "这个" in text or "它" in text or "刚才" in text:
            last = _last_video()
            if last:
                v = last
        if not v:
            say("我不知道要下哪个视频，说个博主的名字吧。")
            r = {"ok": False, "kind": kind, "error": "need name"}
        else:
            say("好，开始下载。")
            d = download_video(v["bvid"])
            if d.get("ok"):
                say("下载好了，放在下载文件夹里。")
                r = {"ok": True, "kind": kind, "video": v, **d}
            else:
                say("没下成，网络有点问题。")
                r = {"ok": False, "kind": kind, "error": d.get("error")}
    else:
        return None
    r["ms"] = round((time.time() - t0) * 1000)
    _log({"ts": time.strftime("%H:%M:%S"), "text": text, **{k: v for k, v in r.items() if k != "raw"}})
    return r


# ---------------------------------------------------------------------------
# 异步版（给实时语音用）：立刻返回、后台干活，说着「好，我去看看」就去做了
# ---------------------------------------------------------------------------
def smart(text: str, say=None, done=None) -> dict | None:
    """识别出 B 站类任务就后台执行，立刻返回 {ok, kind, pending:True}；识别不了返回 None。"""
    act = parse(text)
    if not act:
        return None
    import threading
    say = say or (lambda s: None)

    if act["kind"] in ("bili_open", "bili_search"):
        return smart_sync(text, say)

    def work():
        try:
            say("好的，我去看看。")
            r = smart_sync(text, say)
            if done and r is not None:
                done(r)
        except Exception as e:
            say("没弄成，出了点问题。")
            if done:
                done({"ok": False, "error": str(e)})

    threading.Thread(target=work, daemon=True, name="vp-ops").start()
    return {"ok": True, "kind": act["kind"], "pending": True}


if __name__ == "__main__":
    # 直接测：python voice_ops.py "打开哔哩哔哩搜索何同学" | "下载何同学的最新视频"
    for t in sys.argv[1:]:
        print(t, "=>", json.dumps(smart_sync(t, say=lambda s: print("  说:", s)), ensure_ascii=False))
