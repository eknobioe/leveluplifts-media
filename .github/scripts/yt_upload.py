"""YouTubeに、YouTube Data API（無料）で直接上げる。GitHub Actions（.github/workflows/youtube.yml）が動かす。
Bufferを使わないため（2026-12-13 かいとさん「YouTubeの投稿をClaudeでできませんか。Buffer使わずに」）。

  python3 .github/scripts/yt_upload.py upload   # youtube-queue/*.json のまだ上げていないものを「予約」で上げる
  python3 .github/scripts/yt_upload.py check    # 鍵が正しいか、どのチャンネルかを表示するだけ
  python3 .github/scripts/yt_upload.py test     # 短い試しの動画を「限定公開」で上げ、公開の設定が効くか確かめて、すぐ消す
  python3 .github/scripts/yt_upload.py stats    # チャンネルの全部の動画の数字を youtube-stats.json に書く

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


def upload(tok, path, snippet, status):
    size = os.path.getsize(path)
    meta = json.dumps({"snippet": snippet, "status": status}).encode()
    r = http("POST", UPLOAD + "?uploadType=resumable&part=snippet,status", meta,
             {"Authorization": f"Bearer {tok}", "Content-Type": "application/json; charset=UTF-8",
              "X-Upload-Content-Type": "video/mp4", "X-Upload-Content-Length": str(size)}, raw=True)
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
        v = upload(tok, video, snippet, status)
        rec = {"id": v["id"], "url": f"https://www.youtube.com/watch?v={v['id']}",
               "publish_at": status["publishAt"], "uploaded_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
               "status": v.get("status", {})}
        if q.get("thumbnail"):
            rec["thumbnail"] = set_thumbnail(tok, v["id"], os.path.join(ROOT, q["thumbnail"]))
            print(f"{name}: サムネイル {rec['thumbnail']}")
        json.dump(rec, open(done, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
        print(f"{name}: 予約で上げました {rec['url']}（公開 {rec['publish_at']}）")
    return 1 if bad else 0


def cmd_check(tok):
    ch = get(tok, "channels", part="snippet,statistics", mine="true")["items"][0]
    print("つながったチャンネル:", ch["snippet"]["title"], "/ 登録者", ch["statistics"].get("subscriberCount"),
          "/ 動画", ch["statistics"].get("videoCount"))
    return 0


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


def main(argv):
    mode = (argv[:1] or ["upload"])[0]
    cmds = {"upload": cmd_upload, "check": cmd_check, "test": cmd_test, "stats": cmd_stats}
    if mode not in cmds:
        raise SystemExit(f"知らない動かし方です: {mode}（upload / check / test / stats）")
    for k in ("YT_CLIENT_ID", "YT_CLIENT_SECRET", "YT_REFRESH_TOKEN"):
        if not os.environ.get(k):
            print(f"GitHub の Secrets に {k} がまだないので、何もしません")
            return 0
    return cmds[mode](token())


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
