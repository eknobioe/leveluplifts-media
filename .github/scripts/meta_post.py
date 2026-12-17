"""Instagram と Threads に、Meta の無料の公式API で直接出す。GitHub Actions（.github/workflows/meta.yml）が動かす。
Buffer の無料枠（3つ）を空けて Pinterest を入れるため（2026-12-17 かいとさん「インスタ、スレッズも同様にできるはず」）。
Facebook ページは要らない（Instagram は「Instagram ログイン方式」、Threads は Threads の API）。

  python3 .github/scripts/meta_post.py post      # meta-queue/*.json のうち、時刻が来たものを出す（15分ごと）
  python3 .github/scripts/meta_post.py check     # 鍵が正しいか、どのアカウントかを表示するだけ（何も出さない）
  python3 .github/scripts/meta_post.py setup     # 最初の1回：Threads の短い鍵を長い鍵（60日）に替えて保存する
  python3 .github/scripts/meta_post.py refresh   # 鍵の期限（60日）をのばして保存する（毎週）
  python3 .github/scripts/meta_post.py stats     # 出したものの数字を meta-stats.json に書く（毎朝）

鍵（IG_TOKEN・THREADS_TOKEN・THREADS_APP_SECRET・META_PAT）は GitHub の Secrets にだけある。ここやログには出さない。
META_PAT は「このリポジトリの Secrets を書きかえてよい」だけの GitHub の鍵で、のばした鍵を保存するのに使う。

meta-queue/<名前>.json の中身（Claude の tools/meta_queue.py が書く）:
  {"platform": "instagram", "kind": "reel",     "video": "videos/epNNN.mp4", "caption": "...", "publish_at": "...Z",
   "youtube_check": "2026-12-19-012-water.json"}
  {"platform": "instagram", "kind": "carousel", "images": ["carousels/epNNN/slide-01.jpg", ...], "caption": "...", ...}
  {"platform": "threads",   "kind": "video",    "video": "videos/epNNN.mp4", "text": "...", ...}
  {"platform": "threads",   "kind": "text",     "text": "...", ...}
出したら meta-queue/done/<名前>.json に投稿のIDを書く（2回出さないため）。

止め方：Instagram と Threads には「予約」がないので、時刻が来たらこの道具が出す。かいとさんが YouTube Studio で
同じ回の YouTube の動画を「非公開」にした・消したときは、止めたとみなして出さない（youtube_check の動画を見る）。
"""
import datetime as dt
import glob
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
QUEUE = os.path.join(ROOT, "meta-queue")
STATS = os.path.join(ROOT, "meta-stats.json")
REPO = os.environ.get("GITHUB_REPOSITORY", "eknobioe/leveluplifts-media")
OWNER, NAME = REPO.split("/")
PAGES = f"https://{OWNER}.github.io/{NAME}/"
RAW = f"https://raw.githubusercontent.com/{REPO}/main/"
IG = "https://graph.instagram.com"
IG_V = IG + "/v24.0"
TH = "https://graph.threads.net"
TH_V = TH + "/v1.0"
LATE = dt.timedelta(hours=6)    # 予定から6時間以上おくれたら出さない（夜中に朝の投稿が出るのを防ぐ）


class ApiError(Exception):
    pass


def http(method, url, params=None, timeout=120):
    data = None
    if method == "GET" and params:
        url += ("&" if "?" in url else "?") + urllib.parse.urlencode(params)
    elif params:
        data = urllib.parse.urlencode(params).encode()
    req = urllib.request.Request(url, data=data, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        body = e.read().decode(errors="replace")
        for k in ("IG_TOKEN", "THREADS_TOKEN", "THREADS_APP_SECRET"):   # 念のため、鍵がエラー文に入っていたら消す
            if os.environ.get(k):
                body = body.replace(os.environ[k], "***")
        raise ApiError(f"{e.code}: {body[:600]}")


def need(name):
    v = os.environ.get(name, "")
    if not v:
        raise SystemExit(f"{name} が GitHub の Secrets に入っていません")
    return v


def now():
    return dt.datetime.now(dt.timezone.utc)


def parse(iso):
    return dt.datetime.fromisoformat(iso.replace("Z", "+00:00"))


def public_url(path):
    """Meta が動画・画像を取りに来るURL。GitHub Pages（種類が正しく video/mp4 と出る）を先に、だめなら raw"""
    for base in (PAGES, RAW):
        url = base + path
        try:
            req = urllib.request.Request(url, method="HEAD")
            with urllib.request.urlopen(req, timeout=30) as r:
                if r.status == 200:
                    return url
        except Exception:
            pass
    raise ApiError(f"{path} が公開のURLで見つかりません")


# ---------- 止めたかどうか（YouTube を見る） ----------
def yt_token():
    if not (os.environ.get("YT_CLIENT_ID") and os.environ.get("YT_REFRESH_TOKEN")):
        return None
    try:
        return http("POST", "https://oauth2.googleapis.com/token", {
            "grant_type": "refresh_token", "client_id": os.environ["YT_CLIENT_ID"],
            "client_secret": os.environ["YT_CLIENT_SECRET"], "refresh_token": os.environ["YT_REFRESH_TOKEN"]})["access_token"]
    except ApiError as e:
        print("YouTube の確認ができません（止めたかどうかは見ずに進みます）:", e)
        return None


def stopped_on_youtube(q, ytok):
    """かいとさんが YouTube Studio で同じ回の動画を非公開にした・消した → True"""
    name = q.get("youtube_check")
    if not name or not ytok:
        return False
    rec_path = os.path.join(ROOT, "youtube-queue", "done", name)
    if not os.path.exists(rec_path):
        return False
    vid = json.load(open(rec_path, encoding="utf-8")).get("id")
    url = "https://www.googleapis.com/youtube/v3/videos?" + urllib.parse.urlencode({"part": "status", "id": vid})
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {ytok}"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            items = json.loads(r.read()).get("items", [])
    except Exception as e:
        print("YouTube の確認ができません（止めたかどうかは見ずに進みます）:", e)
        return False
    if not items:
        return True                                  # 消された
    st = items[0].get("status", {})
    return st.get("privacyStatus") == "private" and not st.get("publishAt")   # 予約を外して非公開にした


def permalink(url, tok):
    """出したあとのリンク。ここで失敗しても「出した」と記録する（もう一度出して二重にしないため）"""
    try:
        return http("GET", url, {"fields": "permalink", "access_token": tok}).get("permalink")
    except ApiError:
        return None


# ---------- Instagram ----------
def ig_me(tok):
    return http("GET", IG_V + "/me", {"fields": "user_id,username,account_type", "access_token": tok})


def ig_wait(tok, cid, tries=60):
    for _ in range(tries):
        st = http("GET", f"{IG_V}/{cid}", {"fields": "status_code,status", "access_token": tok})
        code = st.get("status_code")
        if code == "FINISHED":
            return
        if code in ("ERROR", "EXPIRED"):
            raise ApiError(f"Instagram が動画を受け付けませんでした: {st}")
        time.sleep(10)
    raise ApiError("Instagram の動画の準備が10分たっても終わりません")


def ig_post(q):
    tok = need("IG_TOKEN")
    uid = ig_me(tok)["user_id"]
    if q["kind"] == "reel":
        cid = http("POST", f"{IG_V}/{uid}/media", {
            "media_type": "REELS", "video_url": public_url(q["video"]), "caption": q["caption"][:2200],
            "share_to_feed": "true", "access_token": tok})["id"]
        ig_wait(tok, cid)
    elif q["kind"] == "carousel":
        kids = []
        for img in q["images"][:10]:                 # Instagram のカルーセルは10枚まで
            kid = http("POST", f"{IG_V}/{uid}/media", {
                "image_url": public_url(img), "is_carousel_item": "true", "access_token": tok})["id"]
            ig_wait(tok, kid)
            kids.append(kid)
        cid = http("POST", f"{IG_V}/{uid}/media", {
            "media_type": "CAROUSEL", "children": ",".join(kids), "caption": q["caption"][:2200],
            "access_token": tok})["id"]
        ig_wait(tok, cid)
    else:
        raise ApiError(f"知らない種類: {q['kind']}")
    pub = http("POST", f"{IG_V}/{uid}/media_publish", {"creation_id": cid, "access_token": tok})
    return {"id": pub["id"], "url": permalink(f"{IG_V}/{pub['id']}", tok)}


# ---------- Threads ----------
def th_me(tok):
    return http("GET", TH_V + "/me", {"fields": "id,username", "access_token": tok})


def th_wait(tok, cid, tries=60):
    for _ in range(tries):
        st = http("GET", f"{TH_V}/{cid}", {"fields": "status,error_message", "access_token": tok})
        if st.get("status") == "FINISHED":
            return
        if st.get("status") in ("ERROR", "EXPIRED"):
            raise ApiError(f"Threads が受け付けませんでした: {st}")
        time.sleep(10)
    raise ApiError("Threads の準備が10分たっても終わりません")


def th_post(q):
    tok = need("THREADS_TOKEN")
    text = q["text"][:500]
    if q["kind"] == "video":
        params = {"media_type": "VIDEO", "video_url": public_url(q["video"]), "text": text}
    elif q["kind"] == "text":
        params = {"media_type": "TEXT", "text": text}
    else:
        raise ApiError(f"知らない種類: {q['kind']}")
    cid = http("POST", f"{TH_V}/me/threads", dict(params, access_token=tok))["id"]
    th_wait(tok, cid)
    pub = http("POST", f"{TH_V}/me/threads_publish", {"creation_id": cid, "access_token": tok})
    return {"id": pub["id"], "url": permalink(f"{TH_V}/{pub['id']}", tok)}


# ---------- コマンド ----------
def cmd_post():
    os.makedirs(os.path.join(QUEUE, "done"), exist_ok=True)
    t = now()
    bad = False
    ytok = None
    for path in sorted(glob.glob(os.path.join(QUEUE, "*.json"))):
        name = os.path.basename(path)
        done = os.path.join(QUEUE, "done", name)
        if os.path.exists(done):
            continue
        q = json.load(open(path, encoding="utf-8"))
        when = parse(q["publish_at"])
        if when > t:
            continue
        rec = {"platform": q["platform"], "kind": q["kind"], "publish_at": q["publish_at"],
               "done_at": t.strftime("%Y-%m-%dT%H:%M:%SZ")}
        if t - when > LATE:
            rec["skipped"] = "予定から6時間以上おくれたので出さなかった"
        else:
            if ytok is None:
                ytok = yt_token() or ""
            if stopped_on_youtube(q, ytok):
                rec["skipped"] = "同じ回の YouTube が非公開・削除になっていたので出さなかった（かいとさんが止めた）"
            else:
                try:
                    rec.update(ig_post(q) if q["platform"] == "instagram" else th_post(q))
                except ApiError as e:
                    print(f"{name}: 出せませんでした（次の回でもう一度ためします）: {e}")
                    bad = True
                    continue
        json.dump(rec, open(done, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
        print(f"{name}: {rec.get('skipped') or '出しました ' + str(rec.get('url'))}")
    return 1 if bad else 0


def cmd_check():
    ok = True
    if os.environ.get("IG_TOKEN"):
        try:
            me = ig_me(os.environ["IG_TOKEN"])
            print("Instagram:", me.get("username"), "/", me.get("account_type"))
        except ApiError as e:
            print("Instagram の鍵がだめです:", e)
            ok = False
    else:
        print("Instagram: IG_TOKEN がまだ入っていません")
    if os.environ.get("THREADS_TOKEN"):
        try:
            print("Threads:", th_me(os.environ["THREADS_TOKEN"]).get("username"))
        except ApiError as e:
            print("Threads の鍵がだめです:", e)
            ok = False
    else:
        print("Threads: THREADS_TOKEN がまだ入っていません")
    print("鍵の自動更新（META_PAT）:", "あり" if os.environ.get("GH_TOKEN") else "まだ入っていません")
    return 0 if ok else 1


def save_secret(name, value):
    if not os.environ.get("GH_TOKEN"):
        raise SystemExit("META_PAT が入っていないので、新しい鍵を保存できません")
    subprocess.run(["gh", "secret", "set", name, "--repo", REPO], input=value.encode(), check=True,
                   stdout=subprocess.DEVNULL)
    print(f"{name} を新しい鍵に替えて保存しました")


def cmd_setup():
    tok = os.environ.get("THREADS_TOKEN")
    sec = os.environ.get("THREADS_APP_SECRET")
    if tok and sec:
        try:
            r = http("GET", TH + "/access_token", {"grant_type": "th_exchange_token", "client_secret": sec,
                                                   "access_token": tok})
            save_secret("THREADS_TOKEN", r["access_token"])
            print("Threads の鍵を60日の鍵に替えました")
        except ApiError as e:
            print("Threads の鍵は替えませんでした（もう60日の鍵なら、これでよい）:", e)
    return cmd_check()


def cmd_refresh():
    bad = False
    jobs = (("IG_TOKEN", IG + "/refresh_access_token", "ig_refresh_token"),
            ("THREADS_TOKEN", TH + "/refresh_access_token", "th_refresh_token"))
    for name, url, grant in jobs:
        tok = os.environ.get(name)
        if not tok:
            continue
        try:
            r = http("GET", url, {"grant_type": grant, "access_token": tok})
        except ApiError as e:
            print(f"{name} の期限をのばせませんでした:", e)
            bad = True
            continue
        days = int(r.get("expires_in", 0)) // 86400
        if r["access_token"] != tok:
            save_secret(name, r["access_token"])
        print(f"{name}: あと{days}日つかえます")
    return 1 if bad else 0


def cmd_stats():
    out = {"updated_at": now().strftime("%Y-%m-%dT%H:%M:%SZ"), "posts": []}
    recs = []
    for path in sorted(glob.glob(os.path.join(QUEUE, "done", "*.json"))):
        r = json.load(open(path, encoding="utf-8"))
        if r.get("id"):
            recs.append((os.path.basename(path), r))
    for name, r in recs[-60:]:                       # 新しい60件
        row = {"name": name, "platform": r["platform"], "kind": r["kind"], "url": r.get("url"),
               "publish_at": r["publish_at"]}
        try:
            if r["platform"] == "instagram":
                metrics = "views,reach,likes,comments,saved,shares" if r["kind"] == "reel" else "reach,likes,comments,saved,shares"
                data = http("GET", f"{IG_V}/{r['id']}/insights", {"metric": metrics, "access_token": need("IG_TOKEN")})
            else:
                data = http("GET", f"{TH_V}/{r['id']}/insights",
                            {"metric": "views,likes,replies,reposts,quotes,shares", "access_token": need("THREADS_TOKEN")})
            for m in data.get("data", []):
                vals = m.get("values") or [{}]
                row[m["name"]] = m.get("total_value", {}).get("value", vals[0].get("value"))
        except (ApiError, SystemExit) as e:
            row["error"] = str(e)[:200]
        out["posts"].append(row)
    json.dump(out, open(STATS, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
    print(f"{len(out['posts'])}件の数字を meta-stats.json に書きました")
    return 0


if __name__ == "__main__":
    mode = (sys.argv[1] if len(sys.argv) > 1 else "post").strip()
    cmds = {"post": cmd_post, "check": cmd_check, "setup": cmd_setup, "refresh": cmd_refresh, "stats": cmd_stats}
    if mode not in cmds:
        raise SystemExit(f"使えるのは {', '.join(cmds)} です")
    sys.exit(cmds[mode]())
