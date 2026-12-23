"""YouTubeに、YouTube Data API（無料）で直接上げる。GitHub Actions（.github/workflows/youtube.yml）が動かす。
Bufferを使わないため（2026-12-13 かいとさん「YouTubeの投稿をClaudeでできませんか。Buffer使わずに」）。

  python3 .github/scripts/yt_upload.py upload   # youtube-queue/*.json のまだ上げていないものを「予約」で上げる
  python3 .github/scripts/yt_upload.py check    # 鍵が正しいか、どのチャンネルかを表示するだけ
  python3 .github/scripts/yt_upload.py test     # 短い試しの動画を「限定公開」で上げ、公開の設定が効くか確かめて、すぐ消す
  python3 .github/scripts/yt_upload.py stats    # チャンネルの全部の動画の数字を youtube-stats.json に書く（そのあとコメントも集める）
  python3 .github/scripts/yt_upload.py comments # まだ返信していないコメントを comments/inbox.json に書く
  python3 .github/scripts/yt_upload.py reply    # Claude が書いた comments/replies/*.json の返信を出す（upload のときも毎回やる）
  （upload のときは youtube-queue/hold/*.json の動画の予約も止める：非公開・予約なしにするだけで、消さない）
  python3 .github/scripts/yt_upload.py viral    # 英語圏で最近7日に伸びている縦・横の動画を viral/latest.json に書く（stats のあとにも毎回やる）

バズの分析（2026-12-18〜 かいとさん「日々、バズっている動画を分析して、ネタと編集、横も縦も取り入れる」）：
  毎朝の stats のあとに viral/latest.json（と viral/<日付>.json）を書く → 毎日の自動タスク（Claude）が
  縦1本・横1本を選んで中身を分析し、ネタと編集をその日のショートと週の長い動画に取り入れる。
  使うのは検索（1回100ユニット）を VIRAL_SEARCHES 回まで。1日の上限 10,000 の中に収まる。

コメントの自動返信（2026-12-18〜 かいとさん「コメントへの自動返信」）：
  毎朝の stats のあとに comments/inbox.json を書く → 毎日の自動タスク（Claude）が返し方の決まり
  （my-claude-skills の levelup-lifts/notes/comment-replies.md）で返信を書き、comments/replies/<日付>.json に入れて push
  → この Actions が出す。結果は comments/replies/done/ に残る。返信には youtube.force-ssl の権限が要る（check で確かめられる）

鍵（YT_CLIENT_ID・YT_CLIENT_SECRET・YT_REFRESH_TOKEN）は GitHub の Secrets にだけある。ここやログには出さない。

youtube-queue/<名前>.json の中身（Claude の tools/yt_queue.py が書く）:
  {"video": "videos/epNNN-slug.mp4", "title": "...", "description": "...", "publish_at": "2026-12-20T00:00:00Z",
   "tags": ["..."], "category_id": "26", "thumbnail": "videos/epNNN-slug-wide-thumb.jpg"}   # thumbnail はなくてよい
上げたら youtube-queue/done/<名前>.json に動画のIDを書く（2回上げないため）。
公開は YouTube 自身が publish_at に行う。それまでは「非公開（予約）」なので、かいとさんは YouTube Studio で見て止められる。
"""
import datetime as dt
import glob
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request

API = "https://www.googleapis.com/youtube/v3"
UPLOAD = "https://www.googleapis.com/upload/youtube/v3/videos"
ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
QUEUE = os.path.join(ROOT, "youtube-queue")
COMMENTS = os.path.join(ROOT, "comments")
MAX_REPLIES = 20
VIRAL = os.path.join(ROOT, "viral")
VIRAL_SEARCHES = 8  # 1日の検索の回数（4つの言葉 × 縦・横）
# 日ごとに4つずつ入れかえて使う（全年齢。自分たちの話題＋面白い動画・ミーム・アニメの編集を見るための言葉）
VIRAL_QUERIES = ["health myth", "body facts", "science explained funny", "animated explainer",
                 "gym myth", "sleep science", "food science", "brain facts",
                 "what happens if", "tier list", "funny animation", "meme compilation science",
                 "nutrition myth", "human body animation", "i tried for 30 days", "science experiment"]   # 1回に出す返信の上限（1件50ユニット。1日の上限は10,000）


def http(method, url, data=None, headers=None, raw=False):
    req = urllib.request.Request(url, data=data, method=method, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=600) as r:
            return r if raw else json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        raise SystemExit(f"YouTubeのエラー（{e.code}）: {e.read().decode(errors='replace')[:600]}")


def token():
    body = urllib.parse.urlencode({
        "grant_type": "refresh_token",
        "client_id": os.environ["YT_CLIENT_ID"],
        "client_secret": os.environ["YT_CLIENT_SECRET"],
        "refresh_token": os.environ["YT_REFRESH_TOKEN"],
    }).encode()
    return http("POST", "https://oauth2.googleapis.com/token", body,
                {"Content-Type": "application/x-www-form-urlencoded"})["access_token"]


def get(tok, path, **params):
    return http("GET", f"{API}/{path}?" + urllib.parse.urlencode(params), headers={"Authorization": f"Bearer {tok}"})


def clean_loc(loc):
    """多言語のタイトル・説明文（2026-12-19〜 全世界向け）。{"ja": {"title","description"}, ...} を YouTube の上限に合わせる"""
    out = {}
    for lang, v in (loc or {}).items():
        if lang == "en" or not isinstance(v, dict) or not v.get("title"):
            continue
        out[lang] = {"title": v["title"][:100], "description": v.get("description", "")[:5000]}
    return out


def upload(tok, path, snippet, status, loc=None):
    size = os.path.getsize(path)
    body = {"snippet": snippet, "status": status}
    parts = "snippet,status"
    if loc:
        body["localizations"] = loc
        parts += ",localizations"
    meta = json.dumps(body).encode()
    try:
        r = http("POST", UPLOAD + f"?uploadType=resumable&part={parts}", meta,
             {"Authorization": f"Bearer {tok}", "Content-Type": "application/json; charset=UTF-8",
              "X-Upload-Content-Type": "video/mp4", "X-Upload-Content-Length": str(size)}, raw=True)
    except SystemExit as e:   # 多言語の部分で断られたら、英語だけで上げ直す（動画そのものは必ず上げる）
        if not loc:
            raise
        print(f"多言語のタイトルで断られたので、英語だけで上げます: {str(e)[:200]}")
        return upload(tok, path, snippet, status)
    where = r.headers["Location"]
    with open(path, "rb") as f:
        return http("PUT", where, f.read(), {"Authorization": f"Bearer {tok}", "Content-Type": "video/mp4"})


def set_thumbnail(tok, video_id, path):
    """サムネイルを付ける（2026-12-14〜 横長版）。失敗しても動画はそのまま（チャンネルの電話確認がまだだと 403 になる）"""
    try:
        with open(path, "rb") as f:
            http("POST", f"https://www.googleapis.com/upload/youtube/v3/thumbnails/set?videoId={video_id}", f.read(),
                 {"Authorization": f"Bearer {tok}", "Content-Type": "image/jpeg"})
        return "ok"
    except SystemExit as e:   # http() はエラーを SystemExit にする
        return f"failed: {str(e)[:300]}"


def parse(iso):
    return dt.datetime.fromisoformat(iso.replace("Z", "+00:00"))


def cmd_upload(tok):
    os.makedirs(os.path.join(QUEUE, "done"), exist_ok=True)
    now = dt.datetime.now(dt.timezone.utc)
    bad = False
    for path in sorted(glob.glob(os.path.join(QUEUE, "*.json"))):
        name = os.path.basename(path)
        done = os.path.join(QUEUE, "done", name)
        if os.path.exists(done):
            continue
        q = json.load(open(path, encoding="utf-8"))
        when = parse(q["publish_at"])
        if when < now + dt.timedelta(minutes=30):
            print(f"{name}: 上げません（公開の予定が過去か30分以内。かいとさんが見る時間がないため）")
            bad = True
            continue
        video = os.path.join(ROOT, q["video"])
        snippet = {"title": q["title"][:100], "description": q["description"][:5000],
                   "tags": q.get("tags", [])[:30], "categoryId": q.get("category_id", "26"),
                   "defaultLanguage": "en", "defaultAudioLanguage": "en"}
        status = {"privacyStatus": "private", "publishAt": when.strftime("%Y-%m-%dT%H:%M:%SZ"),
                  "selfDeclaredMadeForKids": False, "containsSyntheticMedia": True,   # 読み上げの声はAIなので申告する
                  "embeddable": True, "license": "youtube"}
        loc = clean_loc(q.get("localizations"))
        v = upload(tok, video, snippet, status, loc)
        rec = {"id": v["id"], "url": f"https://www.youtube.com/watch?v={v['id']}",
               "publish_at": status["publishAt"], "uploaded_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
               "status": v.get("status", {}), "languages": sorted(v.get("localizations", {}))}
        if q.get("thumbnail"):
            rec["thumbnail"] = set_thumbnail(tok, v["id"], os.path.join(ROOT, q["thumbnail"]))
            print(f"{name}: サムネイル {rec['thumbnail']}")
        json.dump(rec, open(done, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
        print(f"{name}: 予約で上げました {rec['url']}（公開 {rec['publish_at']}）")
    return 1 if bad else 0


def cmd_hold(tok):
    """youtube-queue/hold/<名前>.json（{"id": "動画のID", "why": "理由"}）の動画の予約を止める。
    消さずに「非公開・予約なし」にするだけ（YouTube Studio であとから公開・予約し直せる）。2回はやらない。"""
    hold = os.path.join(QUEUE, "hold")
    if not os.path.isdir(hold):
        return 0
    os.makedirs(os.path.join(hold, "done"), exist_ok=True)
    bad = 0
    for path in sorted(glob.glob(os.path.join(hold, "*.json"))):
        name = os.path.basename(path)
        done = os.path.join(hold, "done", name)
        if os.path.exists(done):
            continue
        q = json.load(open(path, encoding="utf-8"))
        try:
            st = get(tok, "videos", part="status", id=q["id"])["items"][0]["status"]
            body = {"id": q["id"], "status": {"privacyStatus": "private",
                    "selfDeclaredMadeForKids": st.get("selfDeclaredMadeForKids", False),
                    "containsSyntheticMedia": st.get("containsSyntheticMedia", True),
                    "embeddable": st.get("embeddable", True), "license": st.get("license", "youtube")}}
            v = http("PUT", f"{API}/videos?part=status", data=json.dumps(body).encode(),
                     headers={"Authorization": f"Bearer {tok}", "Content-Type": "application/json"})
            rec = {"id": q["id"], "why": q.get("why", ""), "before": st, "after": v.get("status", {}),
                   "held_at": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
            json.dump(rec, open(done, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
            print(f"{name}: 予約を止めました（非公開・予約なし） {q['id']}")
        except (SystemExit, Exception) as e:
            print(f"{name}: 予約を止められませんでした: {str(e)[:300]}")
            bad = 1
    return bad


def scopes(tok):
    try:
        info = http("GET", "https://oauth2.googleapis.com/tokeninfo?access_token=" + urllib.parse.quote(tok))
        return info.get("scope", "").split()
    except SystemExit:
        return []


def cmd_times(tok):
    """youtube-queue/times/<名前>.json（{"id": "動画のID", "publish_at": "…Z", "why": "理由"}）で、
    まだ公開していない予約ずみの動画の、公開時刻だけを変える（動画・題はそのまま）。公開ずみ・予約を外した動画にはさわらない。2回はやらない。"""
    box = os.path.join(QUEUE, "times")
    bad = 0
    for path in sorted(glob.glob(os.path.join(box, "*.json"))):
        name = os.path.basename(path)
        done = os.path.join(box, "done", name)
        if os.path.exists(done):
            continue
        q = json.load(open(path, encoding="utf-8"))
        try:
            st = get(tok, "videos", part="status", id=q["id"])["items"][0]["status"]
            now = dt.datetime.now(dt.timezone.utc)
            if st.get("privacyStatus") != "private" or not st.get("publishAt") or parse(q["publish_at"]) < now + dt.timedelta(minutes=30):
                print(f"{name}: 時刻を変えません（公開ずみ・予約なし・新しい時刻が近すぎる、のどれか）")
                bad = 1
                continue
            body = {"id": q["id"], "status": {"privacyStatus": "private", "publishAt": q["publish_at"],
                    "selfDeclaredMadeForKids": st.get("selfDeclaredMadeForKids", False),
                    "containsSyntheticMedia": st.get("containsSyntheticMedia", True),
                    "embeddable": st.get("embeddable", True), "license": st.get("license", "youtube")}}
            v = http("PUT", f"{API}/videos?part=status", data=json.dumps(body).encode(),
                     headers={"Authorization": f"Bearer {tok}", "Content-Type": "application/json"})
            os.makedirs(os.path.dirname(done), exist_ok=True)
            json.dump({**q, "before": st.get("publishAt"), "after": v.get("status", {})}, open(done, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
            print(f"{name}: 公開の時刻を変えました {st.get('publishAt')} → {v.get('status', {}).get('publishAt')}")
        except (SystemExit, Exception) as e:
            print(f"{name}: 時刻を変えられませんでした: {str(e)[:300]}")
            bad = 1
    return bad


def cmd_thumbs(tok):
    """youtube-queue/thumbs/<名前>.json（{"id": "動画のID", "image": "videos/〇〇.jpg", "why": "理由"}）で、
    もう上げた動画のサムネイルだけを差し替える（動画・題・公開の設定は変えない）。前の画像は backup に書いておく。2回はやらない。"""
    box = os.path.join(QUEUE, "thumbs")
    bad = 0
    for path in sorted(glob.glob(os.path.join(box, "*.json"))):
        done = os.path.join(box, "done", os.path.basename(path))
        if os.path.exists(done):
            continue
        q = json.load(open(path, encoding="utf-8"))
        res = set_thumbnail(tok, q["id"], os.path.join(ROOT, q["image"]))
        print(f"{os.path.basename(path)}: サムネイルの差し替え {res}")
        if res != "ok":     # done に書かないので、次の回にもう一度ためす
            bad = 1
            continue
        os.makedirs(os.path.dirname(done), exist_ok=True)
        json.dump({**q, "result": res, "done_at": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")},
                  open(done, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
    return bad


def cmd_check(tok):
    ch = get(tok, "channels", part="snippet,statistics", mine="true")["items"][0]
    print("つながったチャンネル:", ch["snippet"]["title"], "/ 登録者", ch["statistics"].get("subscriberCount"),
          "/ 動画", ch["statistics"].get("videoCount"))
    sc = scopes(tok)
    print("鍵の権限:", " ".join(s.rsplit("/", 1)[-1] for s in sc) or "（読めなかった）")
    print("コメントの返信:", "できる" if any(s.endswith("youtube.force-ssl") for s in sc) else "できない（youtube.force-ssl の権限がない）")
    return 0


def cmd_comments(tok):
    """まだチャンネルから返信していないコメント（最近の100件の会話から）を comments/inbox.json に書く。"""
    me = get(tok, "channels", part="id", mine="true")["items"][0]["id"]
    titles = {}
    try:
        titles = {v["id"]: v["title"] for v in json.load(open(os.path.join(ROOT, "youtube-stats.json")))["videos"]}
    except (OSError, KeyError, ValueError):
        pass
    done_ids = set()
    for p in glob.glob(os.path.join(COMMENTS, "replies", "done", "*.json")):
        for r in json.load(open(p, encoding="utf-8")).get("results", []):
            if r.get("status") == "ok":
                done_ids.add(r.get("parent_id"))
    r = get(tok, "commentThreads", part="snippet,replies", allThreadsRelatedToChannelId=me,
            maxResults=100, order="time", textFormat="plainText")
    pending, total = [], 0
    for th in r.get("items", []):
        total += 1
        top = th["snippet"]["topLevelComment"]
        sn = top["snippet"]
        if sn.get("authorChannelId", {}).get("value") == me or top["id"] in done_ids:
            continue
        if any(c["snippet"].get("authorChannelId", {}).get("value") == me for c in th.get("replies", {}).get("comments", [])):
            continue
        vid = th["snippet"].get("videoId", "")
        pending.append({"id": top["id"], "video_id": vid, "video_title": titles.get(vid, ""),
                        "author": sn.get("authorDisplayName", ""), "text": sn.get("textDisplay", "")[:1500],
                        "likes": sn.get("likeCount", 0), "published_at": sn.get("publishedAt", "")})
    os.makedirs(COMMENTS, exist_ok=True)
    out = {"updated_at": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
           "threads_checked": total, "pending": pending}
    json.dump(out, open(os.path.join(COMMENTS, "inbox.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print(f"コメント：最近の会話 {total} 件のうち、まだ返信していないもの {len(pending)} 件")
    return 0


def cmd_reply(tok):
    """comments/replies/*.json（{"replies": [{"parent_id": "...", "text": "..."}]}）のまだ出していない返信を出す。"""
    os.makedirs(os.path.join(COMMENTS, "replies", "done"), exist_ok=True)
    waiting = [p for p in glob.glob(os.path.join(COMMENTS, "replies", "*.json"))
               if not os.path.exists(os.path.join(COMMENTS, "replies", "done", os.path.basename(p)))]
    if not waiting:
        return 0
    if "https://www.googleapis.com/auth/youtube.force-ssl" not in scopes(tok):
        # 返信の許可がない鍵：送らずにためておく（done に入れないので、鍵を入れかえたあと次の回に出る）
        print(f"返信 {len(waiting)} ファイルは待ち：鍵に youtube.force-ssl の許可がまだない")
        return 0
    bad, sent = False, 0
    for path in sorted(glob.glob(os.path.join(COMMENTS, "replies", "*.json"))):
        name = os.path.basename(path)
        done = os.path.join(COMMENTS, "replies", "done", name)
        if os.path.exists(done):
            continue
        results = []
        for item in json.load(open(path, encoding="utf-8")).get("replies", []):
            pid, text = item.get("parent_id", ""), (item.get("text") or "").strip()
            if not pid or not text or len(text) > 500 or "http" in text.lower():
                results.append({"parent_id": pid, "status": "skipped: 空・長すぎ・リンク入りは出さない"})
                continue
            if sent >= MAX_REPLIES:
                results.append({"parent_id": pid, "status": "skipped: 1回の上限"})
                continue
            try:
                c = http("POST", f"{API}/comments?part=snippet",
                         json.dumps({"snippet": {"parentId": pid, "textOriginal": text}}).encode(),
                         {"Authorization": f"Bearer {tok}", "Content-Type": "application/json; charset=UTF-8"})
                results.append({"parent_id": pid, "status": "ok", "reply_id": c.get("id")})
                sent += 1
            except SystemExit as e:
                msg = str(e)
                why = "failed: 権限がない（youtube.force-ssl を足した鍵が要る）" if ("403" in msg and ("insufficient" in msg.lower() or "scope" in msg.lower())) else "failed: " + msg[:300]
                results.append({"parent_id": pid, "status": why})
                bad = True
        json.dump({"done_at": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "results": results},
                  open(done, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        print(f"{name}: 返信 " + ", ".join(r["status"][:40] for r in results))
    return 1 if bad else 0


def cmd_test(tok):
    """限定公開で上げて、公開の設定がそのまま残るか（審査前の「非公開に固定」がないか）を確かめ、すぐ消す。"""
    path = os.path.join(ROOT, "videos", sorted(os.listdir(os.path.join(ROOT, "videos")))[0])
    v = upload(tok, path, {"title": "test (auto delete)", "description": "test", "categoryId": "26"},
               {"privacyStatus": "unlisted", "selfDeclaredMadeForKids": False, "containsSyntheticMedia": True})
    st = get(tok, "videos", part="status", id=v["id"])["items"][0]["status"]
    print("試しの動画の状態:", json.dumps(st, ensure_ascii=False))
    http("DELETE", f"{API}/videos?id={v['id']}", headers={"Authorization": f"Bearer {tok}"}, raw=True)
    print("試しの動画は消しました")
    if st.get("privacyStatus") != "unlisted":
        print("結果: だめ。審査前は非公開に固定されている")
        return 1
    print("結果: OK。公開の設定が効く")
    return 0


def cmd_stats(tok):
    ch = get(tok, "channels", part="contentDetails,statistics", mine="true")["items"][0]
    plist = ch["contentDetails"]["relatedPlaylists"]["uploads"]
    ids, page = [], None
    while True:
        p = dict(part="contentDetails", playlistId=plist, maxResults=50)
        if page:
            p["pageToken"] = page
        r = get(tok, "playlistItems", **p)
        ids += [i["contentDetails"]["videoId"] for i in r.get("items", [])]
        page = r.get("nextPageToken")
        if not page or len(ids) >= 500:
            break
    rows = []
    for i in range(0, len(ids), 50):
        r = get(tok, "videos", part="snippet,statistics,status,contentDetails", id=",".join(ids[i:i + 50]))
        for v in r.get("items", []):
            s = v.get("statistics", {})
            rows.append({"id": v["id"], "title": v["snippet"]["title"], "published_at": v["snippet"]["publishedAt"],
                         "privacy": v["status"]["privacyStatus"], "publish_at": v["status"].get("publishAt"),
                         "duration": v["contentDetails"]["duration"], "views": int(s.get("viewCount", 0)),
                         "likes": int(s.get("likeCount", 0)), "comments": int(s.get("commentCount", 0))})
    out = {"updated_at": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
           "subscribers": int(ch["statistics"].get("subscriberCount", 0)), "videos": rows}
    json.dump(out, open(os.path.join(ROOT, "youtube-stats.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print(f"数字を書きました：動画 {len(rows)} 本・登録者 {out['subscribers']} 人")
    return 0


def seconds(iso_dur):
    """PT1H2M3S → 秒"""
    import re
    m = re.match(r"P(?:(\d+)D)?T?(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", iso_dur or "")
    if not m:
        return 0
    d, h, mi, se = (int(x or 0) for x in m.groups())
    return d * 86400 + h * 3600 + mi * 60 + se


def cmd_viral(tok):
    now = dt.datetime.now(dt.timezone.utc)
    after = (now - dt.timedelta(days=7)).strftime("%Y-%m-%dT%H:%M:%SZ")
    day = now.timetuple().tm_yday
    n = VIRAL_SEARCHES // 2
    queries = [VIRAL_QUERIES[(day * n + i) % len(VIRAL_QUERIES)] for i in range(n)]
    found = {}   # id → どの言葉で見つけたか
    for q in queries:
        for dur in ("short", "medium"):   # short=4分未満（縦の動画が入る） medium=4〜20分（横の長い動画）
            try:
                r = get(tok, "search", part="id", q=q, type="video", order="viewCount", publishedAfter=after,
                        regionCode="US", relevanceLanguage="en", safeSearch="strict", videoDuration=dur, maxResults=25)
            except SystemExit as e:
                print("検索できませんでした:", q, dur, str(e)[:200])
                continue
            for it in r.get("items", []):
                found.setdefault(it["id"]["videoId"], f"search: {q}")
    try:   # アメリカの「急上昇」（1ユニット）。ミーム・はやりの編集を見るため
        r = get(tok, "videos", part="id", chart="mostPopular", regionCode="US", maxResults=50)
        for it in r.get("items", []):
            found.setdefault(it["id"], "trending US")
    except SystemExit as e:
        print("急上昇を読めませんでした:", str(e)[:200])
    ids, vids = list(found), []
    for i in range(0, len(ids), 50):
        r = get(tok, "videos", part="snippet,statistics,contentDetails,status", id=",".join(ids[i:i + 50]))
        vids += r.get("items", [])
    chans = {v["snippet"]["channelId"] for v in vids}
    subs = {}
    chans = list(chans)
    for i in range(0, len(chans), 50):
        r = get(tok, "channels", part="statistics", id=",".join(chans[i:i + 50]))
        for c in r.get("items", []):
            st = c.get("statistics", {})
            subs[c["id"]] = None if st.get("hiddenSubscriberCount") else int(st.get("subscriberCount", 0))
    rows = []
    for v in vids:
        sn, st = v["snippet"], v.get("statistics", {})
        if v.get("status", {}).get("madeForKids"):
            continue
        views = int(st.get("viewCount", 0))
        age_days = max((now - parse(sn["publishedAt"])).total_seconds() / 86400, 0.25)
        sec = seconds(v["contentDetails"]["duration"])
        sb = subs.get(sn["channelId"])
        rows.append({
            "id": v["id"], "url": f"https://www.youtube.com/watch?v={v['id']}", "title": sn["title"],
            "channel": sn["channelTitle"], "subscribers": sb, "published_at": sn["publishedAt"],
            "seconds": sec, "kind": "short" if sec <= 180 else ("long" if sec >= 360 else "mid"),
            "views": views, "likes": int(st.get("likeCount", 0)), "comments": int(st.get("commentCount", 0)),
            "views_per_day": round(views / age_days),
            "outlier": round(views / max(sb or 0, 1000), 1),   # 登録者の何倍見られたか（小さいチャンネルのバズを見つける）
            "found_by": found[v["id"]], "lang": sn.get("defaultAudioLanguage") or sn.get("defaultLanguage") or "",
        })
    import re
    skip = re.compile(r"trailer|teaser|official (video|audio|music)|lyric|playlist|\blive\b|🔴|stream|podcast|full match|highlights", re.I)
    def ok(r):   # 分析に使えるもの：英語・予告や配信や音楽でない・長すぎない
        t = r["title"]
        letters = [c for c in t if c.isalpha()]
        if letters and sum(c.isascii() for c in letters) / len(letters) < 0.8:
            return False
        if r["lang"] and not r["lang"].lower().startswith("en"):
            return False
        return not skip.search(t) and r["seconds"] <= 3600 and r["views"] >= 10000
    def top(kind, src, k):
        xs = [r for r in rows if ok(r) and (kind == "any" or r["kind"] == kind) and r["found_by"].startswith(src)]
        xs.sort(key=lambda r: r["views_per_day"] * min(max(r["outlier"], 1), 20) ** 0.5, reverse=True)
        return xs[:k]
    out = {"updated_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "queries": queries,
           "how": "最近7日・アメリカ・英語・全年齢（safeSearch strict・子ども向け設定は除く）。予告・配信・音楽・英語でないものは除く。並びは 1日あたりの再生 × 登録者の何倍か",
           "short": top("short", "search", 12),     # 自分たちの話題で伸びている縦の動画
           "long": top("long", "search", 12),       # 自分たちの話題で伸びている横の動画（6分〜）
           "trending": top("any", "trending", 10)}  # アメリカの急上昇（話題はちがうが、題の付け方・ミーム・編集を見る）
    # 上位の動画は、見た人のコメント上位（何が刺さったか）とサムネイルも集める。1本1ユニット
    thumbs = os.path.join(VIRAL, "thumbs")
    os.makedirs(thumbs, exist_ok=True)
    for r in out["short"][:4] + out["long"][:4] + out["trending"][:2]:
        try:
            c = get(tok, "commentThreads", part="snippet", videoId=r["id"], order="relevance", maxResults=15, textFormat="plainText")
            r["top_comments"] = [{"text": i["snippet"]["topLevelComment"]["snippet"]["textDisplay"][:300],
                                  "likes": i["snippet"]["topLevelComment"]["snippet"].get("likeCount", 0)} for i in c.get("items", [])]
        except SystemExit:
            r["top_comments"] = []   # コメントが閉じている動画
        try:
            with urllib.request.urlopen(f"https://i.ytimg.com/vi/{r['id']}/mqdefault.jpg", timeout=30) as f:
                open(os.path.join(thumbs, r["id"] + ".jpg"), "wb").write(f.read())
            r["thumb"] = f"viral/thumbs/{r['id']}.jpg"
        except Exception:
            pass
    keep = {r["id"] for k in ("short", "long", "trending") for r in out[k]}
    for old in glob.glob(os.path.join(VIRAL, "20*.json")):   # 最近7日の記録にあるサムネイルだけ残す
        try:
            if (now.date() - dt.date.fromisoformat(os.path.basename(old)[:10])).days <= 7:
                d = json.load(open(old, encoding="utf-8"))
                keep |= {r["id"] for k in ("short", "long", "trending") for r in d.get(k, [])}
        except Exception:
            pass
    for old in glob.glob(os.path.join(thumbs, "*.jpg")):
        if os.path.basename(old)[:-4] not in keep:
            os.remove(old)
    for name in ("latest.json", now.strftime("%Y-%m-%d") + ".json"):
        json.dump(out, open(os.path.join(VIRAL, name), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    for old in glob.glob(os.path.join(VIRAL, "20*.json")):   # 30日より古いものは消す（リポジトリを小さく）
        if (now.date() - dt.date.fromisoformat(os.path.basename(old)[:10])).days > 30:
            os.remove(old)
    print(f"バズの候補を書きました：縦 {len(out['short'])} 本・横 {len(out['long'])} 本・急上昇 {len(out['trending'])} 本（言葉: {', '.join(queries)}）")
    return 0


def main(argv):
    mode = (argv[:1] or ["upload"])[0]
    cmds = {"upload": cmd_upload, "check": cmd_check, "test": cmd_test, "stats": cmd_stats,
            "comments": cmd_comments, "reply": cmd_reply, "viral": cmd_viral}
    if mode not in cmds:
        raise SystemExit(f"知らない動かし方です: {mode}（upload / check / test / stats / comments / reply / viral）")
    for k in ("YT_CLIENT_ID", "YT_CLIENT_SECRET", "YT_REFRESH_TOKEN"):
        if not os.environ.get(k):
            print(f"GitHub の Secrets に {k} がまだないので、何もしません")
            return 0
    tok = token()
    rc = cmds[mode](tok)
    if mode == "upload":            # 止める予約があれば止める（上げるより後でも、公開の時刻より前なら効く）
        rc = cmd_hold(tok) or rc
        rc = cmd_times(tok) or rc    # 予約ずみの動画の公開時刻の変更
        rc = cmd_thumbs(tok) or rc   # もう上げた動画のサムネイルの差し替え
    if mode == "upload":            # 予約のあと、返信の待ちがあれば出す（どちらも2回は出さない）
        try:                        # 返信がうまくいかなくても、動画の予約の結果は変えない
            cmd_reply(tok)
        except SystemExit as e:
            print("返信を出せませんでした:", str(e)[:300])
    if mode == "stats":             # 毎朝の数字のあと、コメントも集める
        try:
            cmd_comments(tok)
        except SystemExit as e:
            print("コメントを集められませんでした:", str(e)[:300])
        try:                        # バズの候補も集める（失敗しても数字の結果は変えない）
            cmd_viral(tok)
        except (SystemExit, Exception) as e:
            print("バズの候補を集められませんでした:", str(e)[:300])
    return rc


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
