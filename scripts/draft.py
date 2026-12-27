#!/usr/bin/env python3
"""夜間下書き生成（Flash-Lite固定・1日5件上限）

仕様:
  - 当日の依頼箱Issue（label: inbox）が無ければ1本立てる
  - 依頼箱の未返信コメントを最大5件まで処理（1回の実行でも最大5件）
  - 1件ごとに sleep 8秒 / 生成物には必ず「未検証」を付ける
  - 429 は静かに終了し、次回に回す
  - キーはログに出さない（status と短い本文だけ表示）
  - 顧客固有名詞・金額を含む依頼は生成せず blocked
  - 結果は RUNLOG.md に追記（コミットは workflow 側）

未確認: モデルIDとRPDは第三者情報。AI Studio の Rate Limit で実値を確認すること。
"""

from __future__ import annotations

import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone

import requests

# ---- 設定 -------------------------------------------------------------
MODEL = "gemini-3.5-flash-lite"
DAILY_CAP = 5
PER_RUN_CAP = 5
SLEEP_SEC = 8
HTTP_TIMEOUT = 60

DRAFT_MARKER = "<!-- v-draft:v1 -->"
BLOCK_MARKER = "<!-- v-blocked:v1 -->"
LABEL_INBOX = "inbox"

GEMINI_URL = (
    "https://generativelanguage.googleapis.com/v1beta/models/"
    f"{MODEL}:generateContent"
)
JST = timezone(timedelta(hours=9))
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TERMS_PATH = os.path.join(ROOT, "customer_terms.txt")
RUNLOG_PATH = os.path.join(ROOT, "RUNLOG.md")

SYSTEM = """あなたは下書き担当です。厳守事項:
- 前提が渡されたら必ず従う。前提と依頼が食い違ったら前提を優先する。
- Web検索はしていない。記憶から書いている。断定しすぎない。
- 事実と推測を分け、「推測」と明記する。
- URLを書くときは、確実に存在すると言い切れないなら「(要確認)」を付ける。
- 300〜500字。見出しと箇条書きを使い、読み返しやすくする。
- 最後に「確認してほしい点」を3つ、箇条書きで出す。
- 前置き・挨拶・「以下が下書きです」は書かない。"""

PRICE_RE = re.compile(r"[¥￥]\s*[\d,]+|\d[\d,]{2,}\s*円")

OUTPUT_SPECS = {
    "提案": "出力: 件名3案／書き出し3案／本文300〜400字（宛名なし）／NG表現1つ／末尾に【事実】【方針】各3つ。実績数字は書かず要確認へ。",
    "改善": "出力: 現状の課題1行／変更案2つ（変更前→変更後）／影響範囲／やらないこと1つ／末尾に【事実】【方針】各3つ。効果の数値は要確認へ。",
    "発信": "出力: 書き出し1行（手を止めさせる）／本文150〜250字／締めの一文／末尾に【事実】【方針】各3つ。実績の自慢は書かず要確認へ。",
    "学習": "出力: カード3枚（表＝問い1行／裏＝答え2行）／似た問題1問／末尾に【事実】【方針】各3つ。年号と用語の定義は要確認へ。字数は問わず短く。",
}
DEFAULT_SPEC = (
    "出力: 見出し2〜3個／本文300〜400字／末尾に【事実】【方針】各3つ。"
    "数値・日付・URLは要確認へ。"
)
TAG_RE = re.compile(r"^\s*[\[［【]\s*(提案|改善|発信|学習)\s*[\]］】]\s*")
ARTIFACT_RE = re.compile(r"^\s*[\[［【]\s*成果物\s*[:：]")
DEST_RE = re.compile(r"^\s*[\[［【]\s*(青|黄|黒|緑|紫)\s*[\]］】]\s*")

PREMISES = {
    "発信": (
        "Hub.craftは制作物を見せる場。読む人は「頼めるか」を判断している。\n"
        "書くのは技術の説明ではなく、誰の何をどう短くしたか。\n"
        "コードとプロトタイプは手段として1回だけ触れる。自慢しない。"
    ),
    "提案": (
        "読むのは小規模店舗の店主。営業の文面だと分かった時点で読まれなくなる。\n"
        "相手の困りごとを1つに絞り、こちらの作業範囲だけを書く。\n"
        "実績は数字ではなく変化で書く。"
    ),
    "改善": (
        "読むのは実装する人。感想ではなく手順が要る。\n"
        "変更前と変更後を並べ、影響範囲を必ず書く。\n"
        "効果の数値は書かない。"
    ),
    "学習": (
        "読むのは翌日の自分。思い出せる形に閉じる。\n"
        "問いは1行、答えは2行。説明を足さない。\n"
        "用語の定義と年号は要確認へ回す。"
    ),
}

FULLWIDTH = str.maketrans(
    "０１２３４５６７８９－‐−ー　", "0123456789---- "
)
# 電話: 区切りは任意。前後が数字でないこと（長いIDの途中を拾わない）
PHONE_RE = re.compile(r"(?<![\d-])0\d{1,4}[-  ]?\d{1,4}[-  ]?\d{3,4}(?![\d-])")
# 郵便: 〒付き、または 3桁-4桁。前後が数字でないこと
POSTAL_RE = re.compile(r"〒\s?\d{3}[- ]?\d{4}|(?<![\d-])\d{3}-\d{4}(?![\d-])")

BLOCK_KEY = {
    "顧客名": "b_name",
    "金額": "b_price",
    "電話番号": "b_phone",
    "郵便番号": "b_postal",
}


class QuotaExhausted(Exception):
    """429。次回に回す。"""


# ---- ログ -------------------------------------------------------------
def log(msg: str) -> None:
    print(msg, flush=True)


def short(text: str, n: int = 200) -> str:
    return " ".join((text or "").split())[:n]


# ---- GitHub -----------------------------------------------------------
def gh_session(token: str) -> requests.Session:
    s = requests.Session()
    s.headers.update(
        {
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "night-draft",
        }
    )
    return s


def gh(s: requests.Session, method: str, path: str, **kw) -> requests.Response:
    r = s.request(method, f"https://api.github.com{path}", timeout=HTTP_TIMEOUT, **kw)
    if r.status_code >= 400:
        log(f"[gh] {method} {path} -> {r.status_code} {short(r.text)}")
    r.raise_for_status()
    return r


def gh_paged(s: requests.Session, path: str, max_pages: int = 5) -> list:
    out: list = []
    url = f"https://api.github.com{path}"
    for _ in range(max_pages):
        r = s.get(url, timeout=HTTP_TIMEOUT)
        if r.status_code >= 400:
            log(f"[gh] GET {path} -> {r.status_code} {short(r.text)}")
            r.raise_for_status()
        out.extend(r.json())
        nxt = r.links.get("next")
        if not nxt:
            break
        url = nxt["url"]
    return out


def ensure_label(s: requests.Session, repo: str) -> None:
    r = s.post(
        f"https://api.github.com/repos/{repo}/labels",
        json={"name": LABEL_INBOX, "color": "1D76DB", "description": "当日の依頼箱"},
        timeout=HTTP_TIMEOUT,
    )
    if r.status_code not in (201, 422):
        log(f"[gh] label -> {r.status_code} {short(r.text)}")


def get_or_create_daily_issue(s: requests.Session, repo: str, day: str) -> dict:
    title = f"依頼箱 {day}"
    issues = [
        i
        for i in gh_paged(s, f"/repos/{repo}/issues?labels={LABEL_INBOX}&state=open")
        if "pull_request" not in i
    ]
    for i in issues:
        if i["title"] == title:
            return i
    body = (
        f"{day} の依頼箱。\n\n"
        "依頼は**コメントに1件ずつ**。先頭にタグを1つ付ける。\n\n"
        "```\n[提案] \n[改善] \n[発信] \n[学習] \n```\n"
        "上の4行をコピーして、続けて依頼を書く。\n\n"
        "- `[提案]` 提案文・営業文面\n"
        "- `[改善]` サイト改善案\n"
        "- `[発信]` Hub.craftの投稿\n"
        "- `[学習]` 学習蔵の復習\n\n"
        "**書かないもの。** 書くと止まるか、精度が落ちる。\n\n"
        "| 種別 | 書き換え前 → 後 |\n|---|---|\n"
        "| 顧客名 | `山田製作所` → `［顧客名］` ／ `ミナト物流の佐藤さん` → `［顧客名］の［担当者］` |\n"
        "| 金額 | `月3,000円` → `月［金額］` ／ `初期費用50,000円` → `初期費用［金額］` |\n"
        "| 日付 | `12月28日まで` → `［日付］まで` ／ `2027年1月5日締切` → `［日付］締切` |\n"
        "| 住所 | `東京都渋谷区〇〇1-2-3` → `［住所］` ／ `横浜駅から徒歩5分` → `［最寄り］から徒歩［分数］` |\n"
        "| 電話 | `03-1234-5678` → `［電話］` ／ `090-1234-5678` → `［電話］` |\n\n"
        "`年末` `来月` など相対表現はそのままでよい。\n\n"
        "タグ無しでも生成するが、出力の形が汎用になり精度が落ちる。\n\n"
        "先頭に `[青]` `[黄]` `[黒]` `[緑]` `[紫]` の宛先を付けられる（無ければ青扱い）。成果物の貼り戻しは `[成果物:黄]` の形で。\n\n"
        "5件は上限。**明朝読める数だけ**出す。下書きは必ず未検証。"
        "確認と投稿は朝に人が行う。採用は `approved`。\n"
    )
    r = gh(
        s,
        "POST",
        f"/repos/{repo}/issues",
        json={"title": title, "body": body, "labels": [LABEL_INBOX]},
    )
    log(f"[gh] 依頼箱を作成: {title}")
    return r.json()


def is_bot(comment: dict) -> bool:
    u = comment.get("user") or {}
    return u.get("type") == "Bot" or str(u.get("login", "")).endswith("[bot]")


def pending_comments(comments: list) -> list:
    """下書きが付いていない人間コメントだけを古い順で返す。"""
    pending: list = []
    for c in comments:
        body = c.get("body") or ""
        if DRAFT_MARKER in body or BLOCK_MARKER in body or ARTIFACT_RE.match(body):
            if pending:
                pending.pop()
            continue
        if is_bot(c):
            continue
        pending.append(c)
    return pending


def count_marker(comments: list, marker: str) -> int:
    return sum(1 for c in comments if marker in (c.get("body") or ""))


# ---- ガード -----------------------------------------------------------
def load_terms() -> list[str]:
    try:
        with open(TERMS_PATH, encoding="utf-8") as f:
            raw = f.read().splitlines()
    except FileNotFoundError:
        log("[warn] customer_terms.txt が無い。固有名詞ガードは空で動く")
        return []
    terms = []
    for line in raw:
        t = line.strip()
        if t and not t.startswith("#") and len(t) >= 2:
            terms.append(t)
    return terms


def parse_tag(body: str) -> tuple[str | None, str]:
    """先頭タグを剥がして (系統, 本文) を返す。タグ無しは (None, 原文)。"""
    m = TAG_RE.match(body)
    if not m:
        return None, body.strip()
    return m.group(1), body[m.end():].strip()


def valid_phone(m: re.Match) -> bool:
    """10〜11桁、かつ2桁目が0でないものだけ電話とみなす。"""
    digits = re.sub(r"\D", "", m.group(0))
    return len(digits) in (10, 11) and digits[1] != "0"


def blocked_by(body: str, terms: list[str]) -> tuple[str, str] | None:
    """(種別, 検出文字列) を返す。該当なしは None。"""
    low = body.lower()
    for t in terms:
        if t.lower() in low:
            return "顧客名", t
    norm = body.translate(FULLWIDTH)
    m = PRICE_RE.search(norm)
    if m:
        return "金額", m.group(0)
    for m in PHONE_RE.finditer(norm):
        if valid_phone(m):
            return "電話番号", m.group(0)
    m = POSTAL_RE.search(norm)
    if m:
        return "郵便番号", m.group(0)
    return None


# ---- Gemini -----------------------------------------------------------
def gemini(api_key: str, prompt: str) -> str:
    payload = {
        "systemInstruction": {"parts": [{"text": SYSTEM}]},
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": {"temperature": 0.6, "maxOutputTokens": 1200},
    }
    for attempt in (1, 2):
        r = requests.post(
            GEMINI_URL,
            headers={"x-goog-api-key": api_key, "Content-Type": "application/json"},
            json=payload,
            timeout=HTTP_TIMEOUT,
        )
        if r.status_code == 429:
            log(f"[gemini] 429 (attempt {attempt})")
            raise QuotaExhausted()
        if r.status_code >= 500 and attempt == 1:
            log(f"[gemini] {r.status_code} retry")
            time.sleep(5)
            continue
        if r.status_code >= 400:
            log(f"[gemini] {r.status_code} {short(r.text)}")
            r.raise_for_status()
        data = r.json()
        parts = (
            data.get("candidates", [{}])[0].get("content", {}).get("parts", []) or []
        )
        text = "".join(p.get("text", "") for p in parts).strip()
        if not text:
            raise ValueError("空応答")
        return text
    raise ValueError("応答取得に失敗")


# ---- RUNLOG -----------------------------------------------------------
def append_runlog(counters: dict, result: str) -> None:
    now = datetime.now(JST).strftime("%Y-%m-%d %H:%M")
    line = (
        f"| {now} | {MODEL} | {counters['req']} | {counters['gen']} | "
        f"{counters['b_name']} | {counters['b_price']} | "
        f"{counters['b_phone']} | {counters['b_postal']} | "
        f"{counters['fail']} | {counters['untag']} | {result} |\n"
    )
    header = ""
    if not os.path.exists(RUNLOG_PATH):
        header = (
            "# RUNLOG\n\n"
            "実行ごとに自動追記。手で書かない。\n\n"
            "| 実行時刻(JST) | モデル | 消費req | 生成 | 顧客名 | 金額 | 電話 | 郵便 | 失敗 | タグ無 | 結果 |\n"
            "|---|---|---|---|---|---|---|---|---|---|---|\n"
        )
    with open(RUNLOG_PATH, "a", encoding="utf-8") as f:
        f.write(header + line)


# ---- 本文 -------------------------------------------------------------
def main() -> int:
    gh_token = os.environ.get("GITHUB_TOKEN", "")
    api_key = os.environ.get("GEMINI_API_KEY", "")
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    if not (gh_token and api_key and repo):
        log("[fatal] GITHUB_TOKEN / GEMINI_API_KEY / GITHUB_REPOSITORY が不足")
        return 1

    counters = {
        "req": 0,
        "gen": 0,
        "blocked": 0,
        "fail": 0,
        "untag": 0,
        "b_name": 0,
        "b_price": 0,
        "b_phone": 0,
        "b_postal": 0,
        "skip_other": 0,
    }
    result = "ok"
    streak = 0
    s = gh_session(gh_token)
    day = datetime.now(JST).strftime("%Y-%m-%d")

    try:
        ensure_label(s, repo)
        issue = get_or_create_daily_issue(s, repo, day)
        num = issue["number"]
        comments = gh_paged(s, f"/repos/{repo}/issues/{num}/comments")

        already = count_marker(comments, DRAFT_MARKER)
        log(f"[info] 本日の生成済み: {already}/{DAILY_CAP}")
        if already >= DAILY_CAP:
            result = "cap_reached"
            return 0

        terms = load_terms()
        todo = pending_comments(comments)[: min(PER_RUN_CAP, DAILY_CAP - already)]
        log(f"[info] 処理対象: {len(todo)}件")

        for idx, c in enumerate(todo):
            body = (c.get("body") or "").strip()
            author = (c.get("user") or {}).get("login", "?")
            m = DEST_RE.match(body)
            dest = m.group(1) if m else "青"
            if m:
                body = body[m.end():]
            if dest != "青":
                counters["skip_other"] += 1
                log(f"[skip] @{author}: 宛先[{dest}]は朝キュー行き")
                continue
            tag, body = parse_tag(body)
            if not body:
                continue

            hit = blocked_by(body, terms)
            if hit:
                kind, val = hit
                s.post(
                    f"https://api.github.com/repos/{repo}/issues/{num}/comments",
                    json={
                        "body": (
                            f"{BLOCK_MARKER}\n"
                            f"**blocked: 顧客情報を含むため生成しませんでした**\n"
                            f"検出（{kind}）: `{val}`\n\n"
                            "伏せるか、伏せた文面で再投稿してください。"
                        )
                    },
                    timeout=HTTP_TIMEOUT,
                )
                counters["blocked"] += 1
                counters[BLOCK_KEY.get(kind, "b_name")] += 1
                log(f"[blocked] @{author}: {kind} {val}")
                continue

            spec = OUTPUT_SPECS.get(tag or "", DEFAULT_SPEC)
            if tag is None:
                counters["untag"] += 1
            premise = PREMISES.get(tag or "", "")
            prompt = (
                f"依頼者: @{author}\n"
                f"系統: {tag or '指定なし'}\n"
                + (f"前提:\n{premise}\n\n" if premise else "")
                + f"依頼内容:\n{body[:3600]}\n\n"
                "上記への下書きを書いてください。\n\n"
                f"{spec}"
            )
            try:
                counters["req"] += 1
                text = gemini(api_key, prompt)
            except QuotaExhausted:
                result = "quota_exhausted"
                log("[info] 429 のため中断。次回に回す")
                return 0
            except Exception as e:  # noqa: BLE001
                counters["fail"] += 1
                streak += 1
                log(f"[fail] @{author}: {short(str(e))}")
                if streak >= 3:
                    s.post(
                        f"https://api.github.com/repos/{repo}/issues/{num}/comments",
                        json={
                            "body": (
                                "**警告: 3件連続で失敗。今夜は停止しました。**\n"
                                "`RUNLOG.md` の結果列を見てください。"
                            )
                        },
                        timeout=HTTP_TIMEOUT,
                    )
                    result = "fail_streak"
                    return 0
                continue

            streak = 0
            now = datetime.now(JST).strftime("%H:%M")
            s.post(
                f"https://api.github.com/repos/{repo}/issues/{num}/comments",
                json={
                    "body": (
                        f"{DRAFT_MARKER}\n"
                        f"### 未検証・AI下書き\n"
                        f"`{MODEL}` / {now} / 依頼: @{author}\n\n"
                        "---\n\n"
                        f"{text}\n\n"
                        "---\n"
                        "採用するなら `approved` を付けてください。投稿は手動。"
                    )
                },
                timeout=HTTP_TIMEOUT,
            )
            counters["gen"] += 1
            log(f"[draft] @{author}: {len(text)}字")

            if idx < len(todo) - 1:
                time.sleep(SLEEP_SEC)

        return 0

    except Exception as e:  # noqa: BLE001
        result = "error"
        log(f"[fatal] {short(str(e))}")
        return 1
    finally:
        append_runlog(counters, result)


if __name__ == "__main__":
    sys.exit(main())
