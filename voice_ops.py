#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""VoicePilot 多步操作：替你在 B 站找博主 → 打开最新视频 → 下载。

分工：
  fastcore.py  纯本地、0–80ms 的固定指令（开应用/开网页/搜一下/锁屏/音量）
  voice_ops.py 需要「几步」才能做完的事（B 站链路），走公开 API + 浏览器。

安全边界（按评审意见）：
  - 下载固定到 ops.download_dir（配置里写死，语音/模型改不了路径）
  - 文件名清洗、不覆盖、限制大小与扩展名（ops.allowed_ext / max_download_mb）
  - 只接受合法 BV 号；下载前校验响应类型
  - 下载属于中风险操作：先问一句「要下载…吗？」，用户说「确认/下载」才动手
  - 每一步都有超时、失败状态、可读的失败播报；结果统一结构化
"""
from __future__ import annotations

import json
import os
import re
import sys
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
_BVID_RE = re.compile(r"^BV[0-9A-Za-z]{10}$")
_BAD_FN = re.compile(r'[\\/:*?"<>|\x00-\x1f]')


# ---------------------------------------------------------------------------
# 配置（ops.*）
# ---------------------------------------------------------------------------
_CFG = None


def _cfg() -> dict:
    global _CFG
    if _CFG is None:
        try:
            import vp_config
            _CFG = vp_config.load()
        except Exception:
            _CFG = {}
    return _CFG


def ops_cfg() -> dict:
    c = _cfg().get("ops") or {}
    return {
        "download_dir": c.get("download_dir") or str(Path.home() / "Downloads" / "VoicePilot"),
        "max_download_mb": int(c.get("max_download_mb", 800)),
        "allowed_ext": tuple(x.lower() for x in c.get("allowed_ext",
                                                     [".mp4", ".mkv", ".webm", ".m4a", ".mp3"])),
        "confirm_download": bool(c.get("confirm_download", True)),
        "confirm_window_s": float(c.get("confirm_window_s", 12)),
        "http_timeout_s": float(c.get("http_timeout_s", 12)),
        "download_timeout_s": float(c.get("download_timeout_s", 60)),
        "retries": int(c.get("retries", 1)),
    }


def _log(rec: dict) -> None:
    p = ROOT / "logs" / "ops.jsonl"
    p.parent.mkdir(exist_ok=True)
    try:
        with open(p, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception:
        pass


# ---------------------------------------------------------------------------
# HTTP 会话（B 站接口没 Cookie 会 412：先访问首页拿 buvid）
# ---------------------------------------------------------------------------
_session = None


def _get_session():
    global _session
    if _session is None:
        import requests
        s = requests.Session()
        s.trust_env = False  # 不走环境代理：本机代理不可用时直连更稳
        s.headers.update({"User-Agent": UA, "Referer": "https://www.bilibili.com/",
                          "Accept-Language": "zh-CN,zh;q=0.9"})
        try:
            s.get("https://www.bilibili.com/", timeout=8)
        except Exception:
            pass
        _session = s
    return _session


def _reset_session():
    global _session
    try:
        _session.close()
    except Exception:
        pass
    _session = None


def _http_json(url: str, referer: str = "https://www.bilibili.com/",
               timeout: float | None = None, tag: str = "api") -> dict:
    """带浏览器头 + Cookie 的 GET；412 重建会话，网络错误按 ops.retries 重试。"""
    c = ops_cfg()
    timeout = timeout or c["http_timeout_s"]
    last = None
    for attempt in range(1 + c["retries"]):
        try:
            s = _get_session()
            r = s.get(url, headers={"Referer": referer}, timeout=timeout)
            if r.status_code == 412 and attempt == 0:
                _reset_session()
                continue
            if r.status_code >= 500:
                last = f"HTTP {r.status_code}"
                continue
            r.raise_for_status()
            return r.json()
        except Exception as e:  # 连接/超时/JSON 解析
            last = f"{type(e).__name__}: {str(e)[:80]}"
    raise RuntimeError(f"{tag} failed: {last}")


# ---------------------------------------------------------------------------
# B 站：找博主 → 最新一条 → 下载
# ---------------------------------------------------------------------------
def bilibili_find_user(name: str) -> dict | None:
    q = urllib.parse.quote(name.strip())
    d = _http_json(f"https://api.bilibili.com/x/web-interface/search/type?search_type=bili_user&keyword={q}",
                   referer="https://search.bilibili.com/", tag="find_user")
    res = (d.get("data") or {}).get("result") or []
    if not res:
        return None
    exact = [u for u in res if u.get("uname", "").strip() == name.strip()]
    pick = exact[0] if exact else max(res, key=lambda u: u.get("fans", 0))
    return {"mid": pick["mid"], "name": pick["uname"], "fans": pick.get("fans")}


def bilibili_latest_video(name: str) -> dict | None:
    """找博主最新投稿：先试空间接口，被风控再退到搜索接口按时间排序。"""
    u = bilibili_find_user(name)
    if not u:
        return None
    v = None
    try:
        d = _http_json(f"https://api.bilibili.com/x/space/arc/search?mid={u['mid']}&ps=5&pn=1&order=pubdate",
                       referer=f"https://space.bilibili.com/{u['mid']}/video", tag="space_arc")
        if d.get("code") == 0:
            vlist = ((d.get("data") or {}).get("list") or {}).get("vlist") or []
            if vlist:
                v = vlist[0]
    except Exception:
        v = None
    if not v:
        q = urllib.parse.quote(u["name"])
        try:
            d = _http_json(f"https://api.bilibili.com/x/web-interface/search/type?search_type=video&keyword={q}&order=pubdate&page=1",
                           referer="https://search.bilibili.com/", tag="search_video")
            for x in ((d.get("data") or {}).get("result") or []):
                if x.get("author") == u["name"]:
                    v = {"bvid": x.get("bvid"), "title": re.sub(r"<[^>]+>", "", x.get("title", "")),
                         "created": x.get("pubdate")}
                    break
        except Exception:
            pass
    if not v or not v.get("bvid"):
        return None
    return {"mid": u["mid"], "author": u["name"], "bvid": v.get("bvid"),
            "title": re.sub(r"<[^>]+>", "", v.get("title", "")),
            "url": f"https://www.bilibili.com/video/{v.get('bvid')}",
            "created": v.get("created")}


# ---------------------------------------------------------------------------
# 下载（固定目录 / 清洗文件名 / 不覆盖 / 限大小 / 限扩展名）
# ---------------------------------------------------------------------------
# 下完就关掉再启动（等文件锁释放最多 15 秒），避免重试时与原调用争抢
_after_lock = threading.Lock()
_after = {"file": None, "last": 0.0}


def _dl_lock_wait(timeout: float) -> bool:
    """等上一个下载的清理（关文件/移文件）完成；成功返回 True。"""
    with _after_lock:
        last = _after["file"]
        t0 = time.time()
        if last and time.time() - _after["last"] < 15:
            while time.time() - t0 < timeout:
                try:
                    os.rename(last, last)   # 被占用会抛错；成功说明已释放
                    break
                except OSError:
                    time.sleep(0.1)
            else:
                return False
        _after["file"] = None
        return True


# yt-dlp 钩子：info 一变就是上一个视频的收尾阶段
def _reset_after(d):
    _after["file"] = None


def _safe_name(title: str, bvid: str) -> str:
    t = _BAD_FN.sub("_", (title or bvid)).strip().rstrip(". ")
    t = re.sub(r"\s+", " ", t)[:80].strip()
    if not t:
        t = bvid
    return t


def _unique_path(out_dir: str, stem: str, ext: str) -> str:
    p = os.path.join(out_dir, stem + ext)
    i = 1
    while os.path.exists(p):
        p = os.path.join(out_dir, f"{stem}_{i}{ext}")
        i += 1
        if i > 50:
            raise RuntimeError("同名文件太多")
    return p


def _check_file(fp: str, c: dict) -> dict:
    ext = os.path.splitext(fp)[1].lower()
    if ext not in c["allowed_ext"]:
        try:
            os.remove(fp)
        except Exception:
            pass
        return {"ok": False, "status": "failed", "error": f"文件类型 {ext} 不在允许范围"}
    size = os.path.getsize(fp) if os.path.exists(fp) else 0
    if size > c["max_download_mb"] * 1024 * 1024:
        try:
            os.remove(fp)
        except Exception:
            pass
        return {"ok": False, "status": "failed", "error": f"文件超过 {c['max_download_mb']}MB 上限"}
    return {"ok": True, "file": fp, "size": size}


def _cleanup_partials(out_dir: str, bvid: str) -> int:
    """取消/失败后清掉 yt-dlp 留下的 .part/.ytdl 临时文件与半成品。"""
    n = 0
    try:
        for fn in os.listdir(out_dir):
            if bvid in fn and (fn.endswith(".part") or fn.endswith(".ytdl") or ".part-" in fn):
                try:
                    os.remove(os.path.join(out_dir, fn))
                    n += 1
                except Exception:
                    pass
    except Exception:
        pass
    return n


def download_video(bvid: str, out_dir: str | None = None) -> dict:
    """下载：优先 yt-dlp + ffmpeg 合并高画质；失败再退官方 html5 直链。"""
    c = ops_cfg()
    if not _BVID_RE.match(bvid or ""):
        return {"ok": False, "status": "failed", "error": "视频编号不合法"}
    with _job_lock:
        JOB.update({"id": f"{int(time.time() * 1000)}", "status": "running",
                    "step": "resolve", "error": None, "file": None, "bvid": bvid})
        JOB["cancel"].clear()
    out_dir = out_dir or c["download_dir"]
    os.makedirs(out_dir, exist_ok=True)
    url = f"https://www.bilibili.com/video/{bvid}"
    last_err = ""
    try:
        import yt_dlp  # type: ignore
    except Exception:
        yt_dlp = None
    ff = ROOT / ".cache" / "ffmpeg" / "bin" / "ffmpeg.exe"
    ff_dir = str(ff.parent) if ff.exists() else None
    if yt_dlp is not None:
        opts = {
            "outtmpl": os.path.join(out_dir, "%(title).80s [%(id)s].%(ext)s"),
            "quiet": True, "no_warnings": True, "noplaylist": True, "noprogress": True,
            "logtostderr": False,
            # 不覆盖：已存在就跳过（yt-dlp 默认行为），并且我们下面会再检查一遍
            "overwrites": False,
            "socket_timeout": c["download_timeout_s"],
            "retries": c["retries"] + 1,
            "format": "bestvideo[height<=1080]+bestaudio/best[height<=1080]/best",
        }
        if ff_dir:
            opts["ffmpeg_location"] = ff_dir

        def _prog_hook(d):
            try:
                st = d.get("status")
                with _job_lock:
                    JOB["step"] = "download" if st in ("downloading", "finished") else JOB.get("step")
                if JOB["cancel"].is_set():
                    raise yt_dlp.utils.DownloadCancelled("cancelled by user")
            except AttributeError:
                pass

        opts["progress_hooks"] = [_prog_hook]
        if not _dl_lock_wait(3.0):
            return {"ok": False, "status": "busy", "error": "上一个下载还没收尾，稍等"}
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(url, download=True)
                fp = ydl.prepare_filename(info)
                if not fp.lower().endswith(c["allowed_ext"]):
                    base = os.path.splitext(fp)[0]
                    fp = next((base + e for e in c["allowed_ext"] if os.path.exists(base + e)), base + ".mp4")
            chk = _check_file(fp, c)
            if not chk.get("ok"):
                last_err = chk.get("error", "")
            else:
                _after["file"] = fp
                _after["last"] = time.time()
                with _job_lock:
                    JOB.update({"status": "success", "step": "done", "file": fp})
                return {"ok": True, "status": "success", "file": fp, "size": chk.get("size"),
                        "title": _safe_name(info.get("title") or bvid, bvid), "how": "yt-dlp"}
        except Exception as e:
            last_err = str(e)[:120]
            if JOB["cancel"].is_set():
                _cleanup_partials(out_dir, bvid)
                with _job_lock:
                    JOB.update({"status": "cancelled", "error": "cancelled"})
                return {"ok": False, "status": "cancelled", "error": "已取消"}

    # 兜底：官方 html5 可播地址（普通清晰度，但稳定）
    with _job_lock:
        JOB["step"] = "fallback"
    try:
        d = _http_json(f"https://api.bilibili.com/x/web-interface/view?bvid={bvid}", tag="view")
        data = d.get("data") or {}
        title = data.get("title", bvid)
        cid = data.get("cid")
        if not cid:
            return {"ok": False, "status": "failed", "error": "拿不到视频信息"}
        p = _http_json(f"https://api.bilibili.com/x/player/playurl?bvid={bvid}&cid={cid}&qn=64&fnval=1&platform=html5",
                       tag="playurl")
        du = ((p.get("data") or {}).get("durl") or [{}])[0].get("url")
        if not du:
            return {"ok": False, "status": "failed", "error": "拿不到视频地址（可能被风控）"}
        stem = _safe_name(title, bvid)
        fp = _unique_path(out_dir, stem, ".mp4")
        if not du.startswith("https://"):
            return {"ok": False, "status": "failed", "error": "视频地址不是 https"}
        req = urllib.request.Request(du, headers={"User-Agent": UA, "Referer": url})
        limit = c["max_download_mb"] * 1024 * 1024
        total = 0
        with urllib.request.urlopen(req, timeout=c["download_timeout_s"]) as r, open(fp, "wb") as f:
            ctype = (r.headers.get("Content-Type") or "").lower()
            if "video" not in ctype and "octet-stream" not in ctype and "mp4" not in ctype:
                try:
                    os.remove(fp)
                except Exception:
                    pass
                return {"ok": False, "status": "failed", "error": f"返回类型不对：{ctype[:40]}"}
            while True:
                if JOB["cancel"].is_set():
                    try:
                        os.remove(fp)
                    except Exception:
                        pass
                    with _job_lock:
                        JOB.update({"status": "cancelled", "error": "cancelled"})
                    return {"ok": False, "status": "cancelled", "error": "已取消"}
                b = r.read(1 << 16)
                if not b:
                    break
                total += len(b)
                if total > limit:
                    f.close()
                    try:
                        os.remove(fp)
                    except Exception:
                        pass
                    return {"ok": False, "status": "failed", "error": f"文件超过 {c['max_download_mb']}MB 上限"}
                f.write(b)
        with _job_lock:
            JOB.update({"status": "success", "step": "done", "file": fp})
        return {"ok": True, "status": "success", "file": fp, "size": total, "title": stem, "how": "playurl"}
    except Exception as e:
        with _job_lock:
            JOB.update({"status": "cancelled" if JOB["cancel"].is_set() else "failed",
                        "error": str(e)[:80]})
        return {"ok": False, "status": "failed", "error": f"下载失败：{str(e)[:80]}"}


# ---------------------------------------------------------------------------
# 意图解析：语音 → 动作
# ---------------------------------------------------------------------------
def parse(text: str) -> dict | None:
    """识别「B 站/博主/视频/下载」相关的整句意图。"""
    t = (text or "").strip()
    if not t:
        return None
    low = t.lower()
    is_bili = any(k in low for k in ("哔哩哔哩", "b站", "bilibili", "b 站"))
    has_video = ("视频" in t) or ("博主" in t) or ("up主" in t) or ("投稿" in t)
    if not is_bili and not has_video:
        return None
    if "下载" in t or "保存" in t or "存下来" in t:
        name = re.search(r"(?:下载|保存)(?:一下)?\s*(.+?)(?:的)?(?:视频|投稿)?$", t)
        cand = name.group(1).strip(" ，。,.!！?？") if name else ""
        cand = re.sub(r"^(?:一下)?(?:这个|那个|它|刚才(?:那个|这个)?|刚打开的?)(?:视频)?$", "", cand).strip()
        cand = re.sub(r"^(?:哔哩哔哩|b站|bilibili)[上里]?(?:的)?", "", cand, flags=re.I).strip()
        cand = re.sub(r"(?:的)?(?:最新|最近|更新)(?:的)?(?:视频|投稿)?$", "", cand).strip(" ，。,.!！?？")
        cand = re.sub(r"(?:的)?(?:视频|投稿)$", "", cand).strip(" ，。,.!！?？")
        if cand in ("一下", "这个", "那个", "它", "刚才", "刚打开"):
            cand = ""
        return {"kind": "bili_download", "name": cand, "raw": t}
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
    if is_bili:
        return {"kind": "bili_open", "raw": t}
    return None


# ---------------------------------------------------------------------------
# 风险等级 / 二次确认
# ---------------------------------------------------------------------------
RISK = {
    "bili_open": "low",
    "bili_search": "low",
    "bili_search_user": "low",
    "bili_latest_video": "low",
    "bili_download": "medium",
}


def risk_level(act: dict) -> str:
    return RISK.get(act.get("kind", ""), "medium")


def needs_confirm(act: dict) -> bool:
    return risk_level(act) == "medium" or (
        act.get("kind") == "bili_download" and ops_cfg()["confirm_download"])


def confirm_prompt(act: dict) -> str:
    if act.get("kind") == "bili_download":
        name = act.get("name") or ""
        if name:
            return f"要下载{name}的最新视频吗？说确认我就下。"
        return "要下载这个视频吗？说确认我就下。"
    return "这个操作有点风险，要我做吗？说确认我就做。"


_AFFIRM_RE = re.compile(
    r"^(?:确认|确定|可以|好的|好|行|下载|对|嗯|是的|yes|ok|下吧|没问题|嗯嗯|"
    r"确认下载|好的下载|可以下载|下载吧|那就下载|那就下吧|立刻下载|马上下载)[吧啊呀嘛了的吧]*$")


_INLINE_CONFIRM_TAIL = re.compile(
    r"(?:[,，、\s]*(?:帮我)?(?:确认|确定|下载吧|下单|就这个|立刻下载|马上|开始下载|现在就下|下吧))+[吧啊呀嘛了的]*$")


def strip_inline_confirm(text: str) -> tuple[str, bool]:
    """「下载何同学的最新视频 确认」→ ("下载何同学的最新视频", True)：同句带确认词。"""
    t = (text or "").strip()
    if re.search(r"(?:下载|保存|存下来)", t) and _INLINE_CONFIRM_TAIL.search(t):
        base = _INLINE_CONFIRM_TAIL.sub("", t).strip(" ，。,.!！?？")
        if len(base) >= 2 and re.search(r"(?:下载|保存|存下来)", base):
            return base, True
    return t, False


def is_affirmative(text: str) -> bool:
    t = re.sub(r"[\s，。,.!！?？、]", "", (text or "").lower())
    if not t or len(t) > 8:
        return False
    return bool(_AFFIRM_RE.match(t))


# 最近打开过的视频：说「下载这个视频」时直接用它
LAST = {"video": None}

# 下载任务状态（评审：job_id/status/step/cancel）——供急停/取消用
JOB = {"id": None, "status": "idle", "step": None, "error": None,
       "cancel": threading.Event(), "file": None, "bvid": None}
_job_lock = threading.Lock()


def cancel_job() -> bool:
    """急停/用户取消：置取消位（下载循环/yt-dlp 钩子会看到并中止）。"""
    with _job_lock:
        active = JOB.get("status") == "running"
        JOB["cancel"].set()
    return active


def job_status() -> dict:
    with _job_lock:
        return {k: JOB.get(k) for k in ("id", "status", "step", "error", "file", "bvid")}


def _last_video():
    return LAST.get("video")


def _resolve_download(act: dict) -> dict | None:
    """确定要下载哪个视频：给了博主名就找最新；否则用最近打开的那个。"""
    raw = act.get("raw", "")
    cand = act.get("name") or ""
    v = None
    if cand and re.match(r"^[\u4e00-\u9fffA-Za-z0-9_]{2,20}$", cand):
        v = bilibili_latest_video(cand)
    if not v and (not cand or any(k in raw for k in ("这个", "它", "刚才", "刚打开"))):
        v = _last_video()
    return v


def smart_sync(text: str, say=None, act: dict | None = None) -> dict | None:
    act = act or parse(text)
    if not act:
        return None
    say = say or (lambda s: None)
    kind = act["kind"]
    t0 = time.time()
    r = {"ok": False, "status": "failed", "kind": kind}
    try:
        if kind == "bili_open":
            import webbrowser
            webbrowser.open("https://www.bilibili.com")
            say("打开了哔哩哔哩。")
            r = {"ok": True, "status": "success", "kind": kind}
        elif kind == "bili_search":
            import webbrowser
            webbrowser.open("https://search.bilibili.com/all?keyword=" + urllib.parse.quote(act["q"]))
            say("打开了搜索结果。")
            r = {"ok": True, "status": "success", "kind": kind, "q": act["q"]}
        elif kind == "bili_search_user":
            u = bilibili_find_user(act["name"])
            if not u:
                say(f"没找到叫{act['name']}的博主。")
                r = {"ok": False, "status": "not_found", "kind": kind, "error": "not found"}
            else:
                say(f"找到了，{u['name']}。")
                r = {"ok": True, "status": "success", "kind": kind, **u}
        elif kind == "bili_latest_video":
            name = act.get("name")
            if not name:
                say("这是哪个博主的视频？说个名字。")
                r = {"ok": False, "status": "need_name", "kind": kind, "error": "need name"}
            else:
                v = bilibili_latest_video(name)
                if not v:
                    say(f"没找到{name}的视频。")
                    r = {"ok": False, "status": "not_found", "kind": kind, "error": "not found"}
                else:
                    import webbrowser
                    webbrowser.open(v["url"])
                    LAST["video"] = v
                    say(f"打开了{v['author']}的最新视频。")
                    r = {"ok": True, "status": "success", "kind": kind, **v}
        elif kind == "bili_download":
            v = _resolve_download(act)
            if not v:
                say("我不知道要下哪个视频，说个博主的名字吧。")
                r = {"ok": False, "status": "need_name", "kind": kind, "error": "need name"}
            else:
                say("好，开始下载。")
                d = download_video(v["bvid"])
                if d.get("ok"):
                    LAST["video"] = v
                    say("下载好了，放在下载文件夹里。")
                    r = {"ok": True, "status": "success", "kind": kind, "video": v, **d}
                else:
                    if d.get("status") == "cancelled":
                        say("好，停了。")
                    else:
                        say("没下成，出了点问题。")
                    r = {"ok": False, "status": d.get("status", "failed"), "kind": kind,
                         "error": d.get("error"), "video": v}
        else:
            return None
    except Exception as e:
        say("没弄成，出了点问题。")
        r = {"ok": False, "status": "failed", "kind": kind, "error": str(e)[:120]}
    r["ms"] = round((time.time() - t0) * 1000)
    _log({"ts": time.strftime("%H:%M:%S"), "text": text, "risk": risk_level(act),
          **{k: v for k, v in r.items() if k != "raw"}})
    return r


# ---------------------------------------------------------------------------
# 异步版（给实时语音用）：立刻返回、后台干活，说着「好，我去看看」就去做了
# ---------------------------------------------------------------------------
def smart(text: str, say=None, done=None, act: dict | None = None) -> dict | None:
    """识别出 B 站类任务就后台执行，立刻返回 {ok, kind, pending:True}；识别不了返回 None。"""
    act = act or parse(text)
    if not act:
        return None
    say = say or (lambda s: None)
    if act["kind"] in ("bili_open", "bili_search"):
        return smart_sync(text, say, act=act)

    def work():
        try:
            say("好的，我去看看。")
            r = smart_sync(text, say, act=act)
            if done and r is not None:
                done(r)
        except Exception as e:
            say("没弄成，出了点问题。")
            if done:
                done({"ok": False, "status": "failed", "error": str(e)[:120]})

    threading.Thread(target=work, daemon=True, name="vp-ops").start()
    return {"ok": True, "kind": act["kind"], "pending": True}


if __name__ == "__main__":
    for t in sys.argv[1:]:
        print(t, "=>", json.dumps(smart_sync(t, say=lambda s: print("  说:", s)), ensure_ascii=False))
