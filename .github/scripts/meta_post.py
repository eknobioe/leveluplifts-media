"""Instagram と Threads に、Meta の無料の公式API で直接出す。GitHub Actions（.github/workflows/meta.yml）が動かす。
Buffer の無料枠（3つ）を空けて Pinterest を入れるため（2026-12-17 かいとさん「インスタ、スレッズも同様にできるはず」）。
Facebook ページは要らない（Threads は Threads の API）。
Instagram の鍵は2種類どちらでも動く（2026-12-20〜）：
  - 前の「Instagram ログイン方式」の鍵（60日。graph.instagram.com で使う。毎週のばす）
  - 新しい「Unified login」のシステムユーザーの鍵（graph.facebook.com で使う）。
    2026-12-21 の作り直しでは「期限なし」が選べず、60日の鍵になった。毎週 refresh でのばす
    （のばすには、そのアプリの「app secret」が要る。GitHub の Secrets の IG_APP_SECRET に入れる）。
    2026年10〜11月ごろから、新しいアプリではこちらしか選べない。Instagram はビジネスポートフォリオ
    LevelUp Lifts に入れてあり、そこから @levelupliftsrpg のIDを自動で探す

  python3 .github/scripts/meta_post.py post      # meta-queue/*.json のうち、時刻が来たものを出す（15分ごと）
  python3 .github/scripts/meta_post.py check     # 鍵が正しいか、どのアカウントかを表示するだけ（何も出さない）
  python3 .github/scripts/meta_post.py setup     # 最初の1回：Threads の短い鍵を長い鍵（60日）に替えて保存する
  python3 .github/scripts/meta_post.py refresh   # 鍵の期限（60日）をのばして保存する（毎週）
  python3 .github/scripts/meta_post.py stats     # 出したものの数字を meta-stats.json に書く（毎朝）
  python3 .github/scripts/meta_post.py comments  # まだ返信していないコメントを comments/meta-inbox.json に書く（毎朝）
  python3 .github/scripts/meta_post.py morning   # stats と comments を続けて（毎朝 7:41 日本時間）
  python3 .github/scripts/meta_post.py reply     # comments/meta-replies/*.json の返信を出す（push で動く）

コメントの返信（2026-12-20〜。YouTube の comments/ と同じ形）：
  毎朝 comments/meta-inbox.json に {"pending": [{"platform", "id", "post_url", "author", "text", ...}]} を書く
  → 毎日の自動タスク（Claude）が返信を comments/meta-replies/YYYY-MM-DD.json に
    {"replies": [{"platform": "instagram"|"threads"|"facebook", "comment_id": "...", "text": "..."}]}
  Facebook ページ（2026-12-20〜）：リールの投稿もコメントも、IG_TOKEN（システムユーザーの鍵）に割り当てたページの鍵で直接。
  meta-queue の形は {"platform": "facebook", "kind": "reel", "video": "videos/epNNN.mp4", "caption": "...", ...} で書いて push
  → reply が出して、結果を comments/meta-replies/done/ に残す。空・500字超・リンク入りは出さない。

鍵（IG_TOKEN・IG_APP_SECRET・THREADS_TOKEN・THREADS_APP_SECRET・META_PAT）は GitHub の Secrets にだけある。ここやログには出さない。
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
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
QUEUE = os.path.join(ROOT, "meta-queue")
STATS = os.path.join(ROOT, "meta-stats.json")
COMMENTS = os.path.join(ROOT, "comments")
META_INBOX = os.path.join(COMMENTS, "meta-inbox.json")       # まだ返信していない Instagram・Threads のコメント
META_REPLIES = os.path.join(COMMENTS, "meta-replies")       # Claude が書いた返信（YYYY-MM-DD.json）
MAX_REPLIES = 20                                            # 1回に出す返信の上限
REPO = os.environ.get("GITHUB_REPOSITORY", "eknobioe/leveluplifts-media")
OWNER, NAME = REPO.split("/")
PAGES = f"https://{OWNER}.github.io/{NAME}/"
RAW = f"https://raw.githubusercontent.com/{REPO}/main/"
IG = "https://graph.instagram.com"
IG_V = IG + "/v24.0"
FB_V = "https://graph.facebook.com/v24.0"
IG_USERNAME = "levelupliftsrpg"   # Unified login の鍵で、ポートフォリオの中から選ぶアカウント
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
        for k in ("IG_TOKEN", "THREADS_TOKEN", "THREADS_APP_SECRET", "IG_APP_SECRET"):   # 念のため、鍵がエラー文に入っていたら消す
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
    # 作り直し版（…-v2.json など）があれば、いちばん新しく上げた版を見る（古い版は消してあるため。2026-12-21）
    # 確認先が「…-v2.json」でも、そのあとの v3 などを見つけられるように、名前の -vN を外して探す（2026-12-24。017 が v2 を見て止まったため）
    stem = os.path.join(ROOT, "youtube-queue", "done", re.sub(r"-v\d+$", "", name[:-5]))
    cands = [p for p in glob.glob(stem + "*.json") if p == rec_path or re.fullmatch(r"-v\d+\.json", p[len(stem):])]
    if cands:
        rec_path = max(cands, key=lambda p: json.load(open(p, encoding="utf-8")).get("uploaded_at", ""))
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
_IG = {}


def fb_find_ig(tok, log=None):
    """Unified login（graph.facebook.com）の鍵で見える Instagram を全部探す → {id: username}"""
    found = {}
    note = log if log is not None else []

    def get(path, params):
        try:
            return http("GET", f"{FB_V}/{path}", dict(params, access_token=tok))
        except ApiError as e:
            note.append(f"{path}: {str(e)[:160]}")
            return {}

    def add(items, where):
        for a in items or []:
            if a and a.get("id") and a["id"] not in found:
                found[a["id"]] = a.get("username")
                note.append(f"{where} で見つけた: @{a.get('username')}")

    me = get("me", {"fields": "id,name"})
    biz = [b["id"] for b in get("me/businesses", {"fields": "id,name"}).get("data", [])]
    for b in biz:
        for edge in ("owned_instagram_accounts", "instagram_accounts", "client_instagram_accounts"):
            add(get(f"{b}/{edge}", {"fields": "id,username"}).get("data"), edge)
    if me.get("id"):
        add(get(f"{me['id']}/assigned_instagram_accounts", {"fields": "id,username"}).get("data"),
            "assigned_instagram_accounts")
    for pg in get("me/accounts", {"fields": "instagram_business_account{id,username}"}).get("data", []):
        add([pg.get("instagram_business_account")], "Facebookページ")
    return found


def ig_api(tok, log=None):
    """鍵に合う窓口と Instagram のID → {"base", "uid", "username", "kind"}。kind は instagram（60日）か facebook（期限なし）"""
    if tok in _IG:
        return _IG[tok]
    note = log if log is not None else []
    try:
        me = http("GET", IG_V + "/me", {"fields": "user_id,username,account_type", "access_token": tok})
        _IG[tok] = {"base": IG_V, "uid": me["user_id"], "username": me.get("username"),
                    "type": me.get("account_type"), "kind": "instagram"}
        return _IG[tok]
    except ApiError as e:
        note.append(f"graph.instagram.com では使えない鍵: {str(e)[:160]}")
    found = fb_find_ig(tok, note)
    pick = [i for i, u in found.items() if (u or "").lower() == IG_USERNAME] or list(found)
    if not pick:
        raise ApiError("この鍵から Instagram のアカウントが見つかりません。" + " ／ ".join(note))
    uid = pick[0]
    _IG[tok] = {"base": FB_V, "uid": uid, "username": found[uid], "type": "Unified login", "kind": "facebook"}
    return _IG[tok]


def ig_wait(tok, cid, tries=60):
    base = ig_api(tok)["base"]
    for _ in range(tries):
        st = http("GET", f"{base}/{cid}", {"fields": "status_code,status", "access_token": tok})
        code = st.get("status_code")
        if code == "FINISHED":
            return
        if code in ("ERROR", "EXPIRED"):
            raise ApiError(f"Instagram が動画を受け付けませんでした: {st}")
        time.sleep(10)
    raise ApiError("Instagram の動画の準備が10分たっても終わりません")


def ig_post(q):
    tok = need("IG_TOKEN")
    api = ig_api(tok)
    base, uid = api["base"], api["uid"]   # 鍵に合う窓口（graph.instagram.com か graph.facebook.com）
    # 同じものを二度出さない（2026-12-24。上限のエラーが出ても実は出ていて、16 のめくる画像が何度も出たため）
    try:
        same = ig_same_caption(base, uid, tok, q["caption"])
    except ApiError as e:
        raise NotReady(f"前に出したものを確かめられなかったので、今回は出さない: {e}")
    if same:
        return same
    if q["kind"] == "reel":
        cid = http("POST", f"{base}/{uid}/media", {
            "media_type": "REELS", "video_url": public_url(q["video"]), "caption": q["caption"][:2200],
            "share_to_feed": "true", "access_token": tok})["id"]
        ig_wait(tok, cid)
    elif q["kind"] == "carousel":
        kids = []
        for img in q["images"][:10]:                 # Instagram のカルーセルは10枚まで
            kid = http("POST", f"{base}/{uid}/media", {
                "image_url": public_url(img), "is_carousel_item": "true", "access_token": tok})["id"]
            ig_wait(tok, kid)
            kids.append(kid)
        cid = http("POST", f"{base}/{uid}/media", {
            "media_type": "CAROUSEL", "children": ",".join(kids), "caption": q["caption"][:2200],
            "access_token": tok})["id"]
        ig_wait(tok, cid)
    else:
        raise ApiError(f"知らない種類: {q['kind']}")
    try:
        pub = http("POST", f"{base}/{uid}/media_publish", {"creation_id": cid, "access_token": tok})
    except ApiError as e:
        # 失敗と返っても出ていることがある。もう一度ためすと二重になるので、ここでやめる
        time.sleep(30)
        try:
            same = ig_same_caption(base, uid, tok, q["caption"])
        except ApiError:
            same = None
        if same:
            return same
        return {"unsure": f"出す手順でエラー。出たか分からないので、二重を防ぐためもう一度は出さない: {str(e)[:300]}"}
    return {"id": pub["id"], "url": permalink(f"{base}/{pub['id']}", tok)}


def ig_same_caption(base, uid, tok, caption):
    """最近の投稿に、文の書き出しが同じものがあれば {"id","url","already":...} を返す"""
    key = " ".join(caption.split())[:120]
    got = http("GET", f"{base}/{uid}/media", {"fields": "id,caption,permalink,timestamp", "limit": "25", "access_token": tok})
    for m in got.get("data", []):
        if " ".join((m.get("caption") or "").split())[:120] == key:
            return {"id": m["id"], "url": m.get("permalink"), "already": "同じ投稿がもう出ていたので、出さなかった"}
    return None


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


def fb_post(q):
    """Facebook ページにリールを出す（Reels の公式API：start → 動画のURLを渡す → finish で公開）"""
    page = fb_page(need("IG_TOKEN"))
    pid, ptok = page["id"], page["access_token"]
    if q["kind"] != "reel":
        raise ApiError(f"知らない種類: {q['kind']}")
    start = http("POST", f"{FB_V}/{pid}/video_reels", {"upload_phase": "start", "access_token": ptok})
    vid = start["video_id"]
    up = start.get("upload_url") or f"https://rupload.facebook.com/video-upload/v24.0/{vid}"
    req = urllib.request.Request(up, data=b"", method="POST",
                                 headers={"Authorization": f"OAuth {ptok}", "file_url": public_url(q["video"])})
    try:
        with urllib.request.urlopen(req, timeout=300) as r:
            json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        raise ApiError(f"Facebook に動画を渡せませんでした {e.code}: {e.read().decode(errors='replace').replace(ptok, '***')[:400]}")
    for _ in range(60):   # 動画を取りに来て、受け取り終わるまで待つ（最大10分）
        st = http("GET", f"{FB_V}/{vid}", {"fields": "status", "access_token": ptok}).get("status", {})
        ph = (st.get("uploading_phase") or {}).get("status")
        if ph == "complete":
            break
        if ph == "error" or st.get("video_status") == "error":
            raise ApiError(f"Facebook が動画を受け付けませんでした: {st}")
        time.sleep(10)
    else:
        raise ApiError("Facebook の動画の受け取りが10分たっても終わりません")
    http("POST", f"{FB_V}/{pid}/video_reels", {"upload_phase": "finish", "video_id": vid, "video_state": "PUBLISHED",
                                              "description": q["caption"][:2200], "access_token": ptok})
    url = ""
    try:   # ここから先は出したあとなので、失敗しても出し直さない（2回出さないため）
        link = http("GET", f"{FB_V}/{vid}", {"fields": "permalink_url", "access_token": ptok}).get("permalink_url", "")
        url = ("https://www.facebook.com" + link) if link.startswith("/") else link
    except ApiError:
        pass
    return {"id": vid, "url": url}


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
                    rec.update({"instagram": ig_post, "threads": th_post, "facebook": fb_post}[q["platform"]](q))
                except (ApiError, SystemExit, NotReady) as e:
                    print(f"{name}: 出せませんでした（次の回でもう一度ためします）: {e}")
                    bad = True
                    continue
        json.dump(rec, open(done, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
        print(f"{name}: {rec.get('skipped') or rec.get('unsure') or rec.get('already') or '出しました ' + str(rec.get('url'))}")
    return 1 if bad else 0


def cmd_check():
    ok = True
    if os.environ.get("IG_TOKEN"):
        tok = os.environ["IG_TOKEN"]
        log = []
        try:
            me = ig_api(tok, log)
            print("Instagram:", "@" + str(me["username"]), "/", me["type"], "/ 窓口", me["base"].split("/")[2])
            if me["kind"] == "facebook":
                left = fb_days_left(tok)
                print("Instagram の鍵の期限:", "なし" if left is None else ("わからない" if left < 0 else f"あと{left}日"),
                      "/ のばす用の IG_APP_SECRET:", "あり" if os.environ.get("IG_APP_SECRET") else "まだ入っていません")
                try:
                    perms = http("GET", FB_V + "/me/permissions", {"access_token": tok}).get("data", [])
                    print("Instagram の権限:", ", ".join(p["permission"] for p in perms if p.get("status") == "granted"))
                except ApiError as e:
                    print("権限の一覧は読めませんでした:", str(e)[:160])
        except ApiError as e:
            print("Instagram の鍵がだめです:", e)
            ok = False
        for line in log:
            print("  ", line)
        try:
            print("Facebook ページ:", fb_page(tok).get("name"), "（リールの投稿とコメントの返信に使う）")
        except NotReady as e:
            print("Facebook ページ:", e)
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


def fb_days_left(tok):
    """Unified login の鍵の残り日数。期限なしなら None。わからなければ -1"""
    try:
        d = http("GET", FB_V + "/debug_token", {"input_token": tok, "access_token": tok}).get("data", {})
    except ApiError:
        return -1
    exp = int(d.get("expires_at") or 0)
    if exp == 0:
        return None
    return (exp - int(now().timestamp())) // 86400


def fb_refresh(tok):
    """60日のシステムユーザーの鍵を、新しい60日の鍵に替える。Meta の説明は2とおりの書き方があるので、順にためす"""
    sec = os.environ.get("IG_APP_SECRET")
    if not sec:
        raise ApiError("IG_APP_SECRET（アプリの app secret）が GitHub の Secrets にないので、のばせません")
    app = http("GET", FB_V + "/app", {"access_token": tok})["id"]
    url = FB_V + "/oauth/access_token"
    tries = (("POST", {"grant_type": "fb_exchange_token", "client_id": app, "client_secret": sec,
                       "fb_exchange_token": tok, "set_token_expires_in_60_days": "true"}),
             ("GET", {"client_id": app, "client_secret": sec, "access_token": tok,
                      "set_token_expires_in_60_days": "true"}))
    errs = []
    for method, params in tries:
        try:
            r = http(method, url, params)
            if r.get("access_token"):
                return r
            errs.append(f"{method}: 鍵が返ってこない")
        except ApiError as e:
            errs.append(f"{method}: {str(e)[:200]}")
    raise ApiError(" ／ ".join(errs))


def cmd_refresh():
    bad = False
    jobs = (("IG_TOKEN", IG + "/refresh_access_token", "ig_refresh_token"),
            ("THREADS_TOKEN", TH + "/refresh_access_token", "th_refresh_token"))
    for name, url, grant in jobs:
        tok = os.environ.get(name)
        if not tok:
            continue
        if name == "IG_TOKEN":
            try:
                kind = ig_api(tok)["kind"]
            except ApiError:
                kind = None
            if kind == "facebook":
                left = fb_days_left(tok)
                if left is None:
                    print("IG_TOKEN: Unified login の期限のない鍵なので、のばさなくてよい")
                    continue
                try:
                    r = fb_refresh(tok)
                except ApiError as e:
                    print(f"IG_TOKEN（あと{left}日）の期限をのばせませんでした:", e)
                    bad = True
                    continue
                save_secret("IG_TOKEN", r["access_token"])
                print(f"IG_TOKEN: 新しい60日の鍵に替えました（前の鍵はあと{left}日）")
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
        if r.get("id") and "-buzz-" not in path:     # AIバズ実験の分は buzz-stats.json へ（LevelUp の成績に混ぜない）
            recs.append((os.path.basename(path), r))
    for name, r in recs[-60:]:                       # 新しい60件
        row = {"name": name, "platform": r["platform"], "kind": r["kind"], "url": r.get("url"),
               "publish_at": r["publish_at"]}
        try:
            if r["platform"] == "instagram":
                metrics = "views,reach,likes,comments,saved,shares" if r["kind"] == "reel" else "reach,likes,comments,saved,shares"
                base = ig_api(need("IG_TOKEN"))["base"]
                data = http("GET", f"{base}/{r['id']}/insights", {"metric": metrics, "access_token": need("IG_TOKEN")})
            elif r["platform"] == "facebook":
                ptok = fb_page(need("IG_TOKEN"))["access_token"]
                data = http("GET", f"{FB_V}/{r['id']}/video_insights",
                            {"metric": "blue_reels_play_count,post_impressions_unique", "access_token": ptok})
            else:
                data = http("GET", f"{TH_V}/{r['id']}/insights",
                            {"metric": "views,likes,replies,reposts,quotes,shares", "access_token": need("THREADS_TOKEN")})
            for m in data.get("data", []):
                vals = m.get("values") or [{}]
                row[m["name"]] = m.get("total_value", {}).get("value", vals[0].get("value"))
        except (ApiError, SystemExit, NotReady) as e:
            row["error"] = str(e)[:200]
        out["posts"].append(row)
    json.dump(out, open(STATS, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
    print(f"{len(out['posts'])}件の数字を meta-stats.json に書きました")
    try:
        buzz_stats()
    except Exception as e:                           # 実験の記録が失敗しても、ふだんの記録は止めない
        print("AIバズ実験の記録に失敗:", str(e)[:200])
    return 0


def buzz_stats():
    """AIバズ実験（名前に -buzz- が入った投稿）の数字を、日ごとに buzz-stats.json へ足す。30日後の判定に使うので全部残す"""
    path = os.path.join(ROOT, "buzz-stats.json")
    out = json.load(open(path, encoding="utf-8")) if os.path.exists(path) else {"posts": {}}
    day = now().strftime("%Y-%m-%d")
    files = sorted(glob.glob(os.path.join(QUEUE, "done", "*-buzz-*.json")))
    tok = need("IG_TOKEN")
    api = ig_api(tok)
    base = api["base"]
    try:   # フォロワーがふえたかも見る（始める前の人数も残す）
        me = http("GET", f"{base}/{api['uid']}", {"fields": "followers_count", "access_token": tok})
        out.setdefault("followers", {})[day] = me.get("followers_count")
    except ApiError as e:
        print(f"フォロワー数を読めませんでした: {str(e)[:120]}")
    for f in files:
        r = json.load(open(f, encoding="utf-8"))
        if not r.get("id") or (now() - parse(r["publish_at"])).days > 35:
            continue
        got = {}
        # 平均視聴時間と飛ばされた率は、読めないことがあるので別々に読む
        for metrics in ("views,reach,likes,comments,saved,shares", "ig_reels_avg_watch_time", "reels_skip_rate"):
            try:
                for m in http("GET", f"{base}/{r['id']}/insights", {"metric": metrics, "access_token": tok}).get("data", []):
                    vals = m.get("values") or [{}]
                    got[m["name"]] = m.get("total_value", {}).get("value", vals[0].get("value"))
            except ApiError as e:
                got.setdefault("errors", []).append(f"{metrics}: {str(e)[:120]}")
        row = out["posts"].setdefault(os.path.basename(f), {"url": r.get("url"), "publish_at": r["publish_at"], "days": {}})
        row["days"][day] = got
    json.dump(out, open(path, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print(f"AIバズ実験：{len(out['posts'])}件の数字を buzz-stats.json に書きました")


# ---------- コメント（集める・返信する） ----------
def _done_comment_ids():
    ids = set()
    for p in glob.glob(os.path.join(META_REPLIES, "done", "*.json")):
        for r in json.load(open(p, encoding="utf-8")).get("results", []):
            if r.get("status") == "ok":
                ids.add(r.get("comment_id"))
    return ids


def ig_comments(tok, done_ids):
    """最近の25件の投稿についた、まだ自分が返信していないコメント"""
    api = ig_api(tok)
    base, uid, me = api["base"], api["uid"], (api.get("username") or IG_USERNAME)
    media = http("GET", f"{base}/{uid}/media",
                 {"fields": "id,caption,permalink,timestamp,comments_count", "limit": 25, "access_token": tok})
    out, seen = [], 0
    for m in media.get("data", []):
        if not m.get("comments_count"):
            continue
        cs = http("GET", f"{base}/{m['id']}/comments",
                  {"fields": "id,text,username,timestamp,like_count,replies{username}", "limit": 50, "access_token": tok})
        for c in cs.get("data", []):
            seen += 1
            if c.get("username") == me or c["id"] in done_ids:
                continue
            if any(r.get("username") == me for r in (c.get("replies") or {}).get("data", [])):
                continue
            out.append({"platform": "instagram", "id": c["id"], "post_id": m["id"], "post_url": m.get("permalink", ""),
                        "post_caption": (m.get("caption") or "")[:80], "author": c.get("username", ""),
                        "text": (c.get("text") or "")[:1500], "likes": c.get("like_count", 0),
                        "published_at": c.get("timestamp", "")})
    return out, seen


def th_comments(tok, done_ids):
    """最近の25件の投稿への返信と、自分の返信への返信のうち、まだ自分が返していないもの"""
    me = th_me(tok).get("username")
    posts = http("GET", f"{TH_V}/me/threads", {"fields": "id,text,permalink,timestamp", "limit": 25, "access_token": tok})
    out, seen = [], 0
    for p in posts.get("data", []):
        conv = http("GET", f"{TH_V}/{p['id']}/conversation",
                    {"fields": "id,text,username,timestamp,replied_to", "reverse": "false", "access_token": tok}).get("data", [])
        mine = {c["id"] for c in conv if c.get("username") == me}
        answered = {(c.get("replied_to") or {}).get("id") for c in conv if c.get("username") == me}
        for c in conv:
            parent = (c.get("replied_to") or {}).get("id")
            if c.get("username") == me or parent not in ({p["id"]} | mine):
                continue
            seen += 1
            if c["id"] in answered or c["id"] in done_ids:
                continue
            out.append({"platform": "threads", "id": c["id"], "post_id": p["id"], "post_url": p.get("permalink", ""),
                        "post_caption": (p.get("text") or "")[:80], "author": c.get("username", ""),
                        "text": (c.get("text") or "")[:1500], "likes": 0, "published_at": c.get("timestamp", "")})
    return out, seen


class NotReady(Exception):
    pass


_FB = {}


def fb_page(tok):
    """システムユーザーの鍵に割り当てた Facebook ページ（LevelUp Lifts）と、そのページの鍵"""
    if "page" not in _FB:
        try:
            pages = http("GET", FB_V + "/me/accounts", {"fields": "id,name,access_token", "limit": 50,
                                                        "access_token": tok}).get("data", [])
        except ApiError as e:
            raise NotReady("Facebook ページを読めない（鍵にページの権限がまだない）: " + str(e)[:120])
        pages = [p for p in pages if p.get("access_token")]
        if not pages:
            raise NotReady("Facebook ページがまだ鍵に割り当てられていない")
        pick = [p for p in pages if "levelup" in p.get("name", "").lower().replace(" ", "")] or pages
        _FB["page"] = pick[0]
    return _FB["page"]


def fb_comments(tok, done_ids):
    """Facebook ページの最近の投稿・リールについた、まだページが返信していないコメント（名前は公開の受け箱に書かない）"""
    page = fb_page(tok)
    pid, ptok = page["id"], page["access_token"]
    posts = {}
    for edge, fields in (("feed", "id,permalink_url,message"), ("video_reels", "id,permalink_url,description")):
        try:
            for p in http("GET", f"{FB_V}/{pid}/{edge}", {"fields": fields, "limit": 25, "access_token": ptok}).get("data", []):
                posts.setdefault(p["id"], p)
        except ApiError:
            pass
    out, seen = [], 0
    for post_id, p in posts.items():
        try:
            cs = http("GET", f"{FB_V}/{post_id}/comments",
                      {"fields": "id,message,from{id},created_time,like_count,comments{from{id}}", "filter": "toplevel",
                       "limit": 50, "access_token": ptok}).get("data", [])
        except ApiError:
            continue
        for c in cs:
            seen += 1
            if (c.get("from") or {}).get("id") == pid or c["id"] in done_ids:
                continue
            if any((r.get("from") or {}).get("id") == pid for r in (c.get("comments") or {}).get("data", [])):
                continue
            permalink_url = p.get("permalink_url", "")
            if permalink_url.startswith("/"):
                permalink_url = "https://www.facebook.com" + permalink_url
            out.append({"platform": "facebook", "id": c["id"], "post_id": post_id, "post_url": permalink_url,
                        "post_caption": (p.get("message") or p.get("description") or "")[:80], "author": "",
                        "text": (c.get("message") or "")[:1500], "likes": c.get("like_count", 0),
                        "published_at": c.get("created_time", "")})
    return out, seen


def cmd_comments():
    done_ids = _done_comment_ids()
    pending, notes, bad = [], {}, False
    for name, env, fn in (("instagram", "IG_TOKEN", ig_comments), ("threads", "THREADS_TOKEN", th_comments),
                          ("facebook", "IG_TOKEN", fb_comments)):
        if not os.environ.get(env):
            notes[name] = "鍵がまだない"
            continue
        try:
            got, seen = fn(os.environ[env], done_ids)
            pending += got
            notes[name] = f"見たコメント {seen} 件・まだ返信していない {len(got)} 件"
        except NotReady as e:
            notes[name] = str(e)[:200]
        except ApiError as e:
            notes[name] = "読めなかった: " + str(e)[:200]
            bad = True
    os.makedirs(COMMENTS, exist_ok=True)
    json.dump({"updated_at": now().strftime("%Y-%m-%dT%H:%M:%SZ"), "notes": notes, "pending": pending},
              open(META_INBOX, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    for k, v in notes.items():
        print(f"コメント（{k}）: {v[:120]}")
    return 1 if bad else 0


def ig_reply(cid, text):
    tok = need("IG_TOKEN")
    r = http("POST", f"{ig_api(tok)['base']}/{cid}/replies", {"message": text, "access_token": tok})
    return r.get("id")


def th_reply(cid, text):
    tok = need("THREADS_TOKEN")
    c = http("POST", f"{TH_V}/me/threads", {"media_type": "TEXT", "text": text, "reply_to_id": cid, "access_token": tok})["id"]
    th_wait(tok, c)
    return http("POST", f"{TH_V}/me/threads_publish", {"creation_id": c, "access_token": tok})["id"]


def fb_reply(cid, text):
    page = fb_page(need("IG_TOKEN"))
    return http("POST", f"{FB_V}/{cid}/comments", {"message": text, "access_token": page["access_token"]}).get("id")


def cmd_reply():
    os.makedirs(os.path.join(META_REPLIES, "done"), exist_ok=True)
    bad, sent = False, 0
    for path in sorted(glob.glob(os.path.join(META_REPLIES, "*.json"))):
        name = os.path.basename(path)
        done = os.path.join(META_REPLIES, "done", name)
        if os.path.exists(done):
            continue
        results = []
        for item in json.load(open(path, encoding="utf-8")).get("replies", []):
            plat, cid = item.get("platform", ""), item.get("comment_id", "")
            text = (item.get("text") or "").strip()
            row = {"platform": plat, "comment_id": cid}
            if plat not in ("instagram", "threads", "facebook") or not cid or not text or len(text) > 500 or "http" in text.lower():
                results.append(dict(row, status="skipped: 空・長すぎ・リンク入り・知らないSNSは出さない"))
                continue
            if sent >= MAX_REPLIES:
                results.append(dict(row, status="skipped: 1回の上限"))
                continue
            try:
                rid = {"instagram": ig_reply, "threads": th_reply, "facebook": fb_reply}[plat](cid, text)
                results.append(dict(row, status="ok", reply_id=rid))
                sent += 1
            except (ApiError, SystemExit, NotReady) as e:
                results.append(dict(row, status="failed: " + str(e)[:300]))
                bad = True
        json.dump({"done_at": now().strftime("%Y-%m-%dT%H:%M:%SZ"), "results": results},
                  open(done, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        ok = sum(r["status"] == "ok" for r in results)
        print(f"{name}: 返信 {ok} 件を出しました（ほか {len(results) - ok} 件は出していません）")
    return 1 if bad else 0


def cmd_morning():
    a = cmd_stats()
    b = cmd_comments()
    return a or b


if __name__ == "__main__":
    mode = (sys.argv[1] if len(sys.argv) > 1 else "post").strip()
    cmds = {"post": cmd_post, "check": cmd_check, "setup": cmd_setup, "refresh": cmd_refresh, "stats": cmd_stats,
            "comments": cmd_comments, "reply": cmd_reply, "morning": cmd_morning}
    if mode not in cmds:
        raise SystemExit(f"使えるのは {', '.join(cmds)} です")
    sys.exit(cmds[mode]())
