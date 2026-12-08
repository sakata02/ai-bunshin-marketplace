#!/usr/bin/env python3
"""部下（maker・checker）を呼ぶ前と、返ってきたときの hook（T460 設計 v9 の4章③⑤と5章）。

入口は1つ。hook の入力（標準入力の JSON）の hook_event_name で分ける。
- PreToolUse（matcher Agent）：呼ぶ相手（tool_input.subagent_type）が maker・checker のときだけ、指示書（tool_input.prompt）を見る。
    1. 「種別：」の行が無い → 止める
    2. 種別が「見積もり・会議・振り返り・調べもの」→ 通す（読むスキルも置き場も見ない）。種別が「作業」「確かめ」以外の言葉 → 止める
    3. 種別が「作業」「確かめ」：指示書の「読むスキル」⊆ タスクの欄（tasks.json の skills。欄が無いタスクは type の既定表）、
       かつ「type の既定・design: true の既定・記事の既定」のどれか1つ以上を含む。満たさなければ止める
    4. checker のときは「結果の置き場：<絶対パス>」か「結果の置き場：なし（返事だけ）」の行が要る。パスは5章の決まりに合わなければ止める。
       通ったら 00_タスク管理/data/checker_paths.jsonl に1行足す（ng_guard.py が6時間のあいだ、そのパスへの書き込みを許す）
    maker・checker 以外（Explore・外のリポジトリの専用エージェント・今の7人）は何も見ずに通す。続きの SendMessage はここを通らない。
  止めるときは終了コード 2 と、足りないものを1文で標準エラーに出す。
- SubagentStop（⑤）：agent_type が maker・checker で、最後の返事に「読んだスキル」が無ければ警告だけ出す（止めない）。
  返事の頭が「止まった」なら警告も出さない。警告は systemMessage（標準出力の JSON）で返す。

この hook が壊れたとき（思わぬ例外）は、止めずに通す（標準エラーに理由を書いて終了コード 1）。
読み忘れの守りであって、安全の最後の砦は ng_guard.py（checker の書き込み先の縛り）だから。
"""
import json
import os
import re
import sys
import time
import unicodedata
from pathlib import Path

HERE = Path(__file__).resolve().parent
PLUGIN_ROOT = HERE.parent

TARGET_SUBAGENTS = {"ai-bunshin:maker": "maker", "ai-bunshin:checker": "checker", "maker": "maker", "checker": "checker"}
PASS_KINDS = ("見積もり", "会議", "振り返り", "調べもの")
WORK_KINDS = ("作業", "確かめ")
RECENT_SEC = 6 * 3600  # ng_guard.py と同じ。記録の行がこの時間のあいだだけ書き込みを許す
RECORD_REL = ("00_タスク管理", "data", "checker_paths.jsonl")

# スキルの名前は、日本語の名前に合わせて比べる（ファイル名の形 work-dev なども同じものとして読む）
ALIASES = {"work-dev": "開発", "work-doc": "文書", "work-article": "記事", "work-proofread": "校閲", "work-ui-test": "画面テスト",
           "work-design": "デザイン", "work-data": "データ集計", "work-training": "研修"}
IGNORED = {"", "なし", "-", "ー", "―", "－", "空", "作法ノート", "確かめ", "確かめる"}  # 確かめ＝欄に入れる印（確かめだけの仕事）。スキルではない

# 4章の type の既定（maker・checker）。type の値は今のまま（資料・開発・分析・研修・調査・分析・設計・本人）
MAKER_DEFAULT = {"資料": {"文書"}, "開発": {"開発"}, "分析": {"データ集計"}, "研修": {"研修"}, "調査・分析・設計": set()}
CHECKER_DEFAULT = {"資料": {"文書"}, "開発": {"開発"}, "分析": {"データ集計"}, "研修": {"研修"}, "調査・分析・設計": {"開発", "文書"}}
CHECKER_EXTRA = {"開発": {"画面テスト"}}  # 欄が無いとき、画面なら足してよいもの（既定とは数えない）
DESIGN_DEFAULT = {"maker": {"デザイン"}, "checker": {"デザイン"}}
ARTICLE_DEFAULT = {"maker": {"記事", "文書"}, "checker": {"記事", "校閲"}}

# 保護の一覧（protected_paths.json）が読めないときの最小の代わり（本人のフォルダの下）
FALLBACK_HOME_PROTECTED = ("設定", "CLAUDE.md", "CLAUDE.local.md", "03_インプット", ".claude", "scripts", ".git")


def nfc(text):
    return unicodedata.normalize("NFC", text)


def real(p):
    return nfc(os.path.realpath(os.path.expanduser(str(p))))


def is_under(f, r):
    return f == r or f.startswith(r.rstrip(os.sep) + os.sep)


# ---- 本人のフォルダ（update_dashboard.py の find_root と同じやり方。hook の cwd も候補に足す） ----

def find_root(payload=None):
    if os.environ.get("AI_BUNSHIN_HOME"):
        d = Path(os.environ["AI_BUNSHIN_HOME"]).resolve()
        return d if (d / "00_タスク管理" / "data" / "tasks.json").exists() else None
    cands = [os.environ.get("CLAUDE_PROJECT_DIR"), (payload or {}).get("cwd") if isinstance(payload, dict) else None, os.getcwd()]
    for c in cands:
        if not c or not isinstance(c, str):
            continue
        try:
            d = Path(c).resolve()
        except (OSError, ValueError):
            continue
        for x in [d, *d.parents]:
            if (x / "00_タスク管理" / "data" / "tasks.json").exists():
                return x
    return None


# ---- 指示書の読み取り ----

def _field_re(name):
    return re.compile(r"^([ \t>*#\-・]*\**)[ \t]*" + re.escape(name) + r"[ \t]*\**[ \t]*[:：][ \t]*(.*?)[ \t]*$", re.M)


def field(prompt, name):
    """指示書の「名前：値」の行（先頭の飾り - * > # ・ と ** は許す）。最初の1つの値。無ければ None。
    値の末尾の ** は、行が ** で始まる（太字）ときだけ外す（パスの末尾の * は残す。02_成果物/* を全体の許可にしない）。"""
    m = _field_re(name).search(prompt)
    if not m:
        return None
    v = m.group(2).strip()
    if "**" in m.group(1) and v.endswith("**"):
        v = v[:-2].rstrip()
    return v.strip("`").strip()


def field_count(prompt, name):
    return len(_field_re(name).findall(prompt))


def strip_paren(s):
    return re.sub(r"[（(][^）)]*[）)]", "", s)


def norm_skill(tok):
    t = tok.strip().strip("`*「」『』[]〔〕").strip()
    if t.lower().startswith("ai-bunshin:"):
        t = t[len("ai-bunshin:"):]
    t = re.sub(r"^S[:：]", "", t)
    t = t.lstrip("＋+").strip()
    t = ALIASES.get(t.lower(), t)
    return t


def parse_skills(value):
    """「開発、画面テスト」「work-dev, work-ui-test」「開発（＋案件の作法ノート）」→ {開発, 画面テスト}。"""
    if value is None:
        return set()
    out = set()
    for tok in re.split(r"[、,，;；\s/／・＋+]+", strip_paren(value)):
        t = norm_skill(tok)
        if t not in IGNORED:
            out.add(t)
    return out


def parse_kind(value):
    if value is None:
        return None
    return strip_paren(value).strip().strip("*`「」").strip()


def task_numbers(prompt):
    """T 番号。「タスク：T460」の行があればその番号を先に、無ければ指示書の中で最初に出てくる番号。"""
    pat = r"(?<![A-Za-z0-9])T(\d{2,5})(?!\d)"
    own = re.findall(pat, field(prompt, "タスク") or "")
    return own + re.findall(pat, prompt)


def load_task(root, tid):
    try:
        d = json.loads((root / "00_タスク管理" / "data" / "tasks.json").read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None
    ts = d.get("tasks") if isinstance(d, dict) else d
    if not isinstance(ts, list):
        return None
    for t in ts:
        if isinstance(t, dict) and t.get("id") == tid:
            return t
    return None


def task_skill_set(task, role):
    """(欄の集合 or None（欄が無い）, 既定の集合, 既定に足してよいもの)。"""
    typ = task.get("type") if isinstance(task.get("type"), str) else ""
    title = task.get("title") if isinstance(task.get("title"), str) else ""
    cat = task.get("category") if isinstance(task.get("category"), str) else ""
    default = set((MAKER_DEFAULT if role == "maker" else CHECKER_DEFAULT).get(typ, set()))
    extra = set(CHECKER_EXTRA.get(typ, set())) if role == "checker" else set()
    if task.get("design") is True:
        default |= DESIGN_DEFAULT[role]
    if typ == "資料" and ("テックブログ" in title or "テックブログ" in cat):
        default |= ARTICLE_DEFAULT[role]
    raw = task.get("skills")
    listed = None
    if isinstance(raw, list):
        listed = parse_skills("、".join(str(x) for x in raw))
    elif isinstance(raw, str) and raw.strip():
        listed = parse_skills(raw)
    return listed, default, extra


# ---- 結果の置き場（5章のパスの決まり） ----

def protected_places(root):
    """置けない場所（実体のパス）。00_タスク管理/data/・protected_paths.json の先。"""
    out = [real(root / "00_タスク管理" / "data")]
    try:
        spec = json.loads((HERE / "protected_paths.json").read_text(encoding="utf-8"))
        entries = spec.get("entries") or []
    except (OSError, ValueError):
        spec, entries = {}, None
    bases = {"home": Path(root), "user_home": Path.home(), "plugin_root": PLUGIN_ROOT}
    if entries is None:
        entries = [{"base": "home", "path": p, "kind": "dir"} for p in FALLBACK_HOME_PROTECTED]
    for e in entries:
        b = bases.get(e.get("base"))
        if b is None or not isinstance(e.get("path"), str):
            continue
        p = b / e["path"] if e["path"] != "." else b
        out.append(real(p))
        if e.get("kind") == "git" and p.is_file():  # worktree・submodule：.git がファイルなら、指す先のフォルダも
            try:
                m = re.match(r"gitdir:\s*(.+)", p.read_text(encoding="utf-8").strip())
                if m:
                    g = Path(m.group(1).strip())
                    out.append(real(g if g.is_absolute() else p.parent / g))
            except OSError:
                pass
    return out


def temp_places():
    out = {real("/tmp")}
    for v in (os.environ.get("TMPDIR"),):
        if v:
            out.add(real(v))
    try:
        import tempfile
        out.add(real(tempfile.gettempdir()))
    except Exception:
        pass
    return out


def work_places(root, value):
    """「作業場所：」の値のパス（実体）。なし・無い行は空。相対パスは本人のフォルダから。"""
    if value is None:
        return []
    v = strip_paren(value).strip()
    if not v or v.startswith("なし"):
        return []
    out = []
    for tok in re.split(r"[、，,;；]\s*|\s+", v):
        tok = tok.strip().strip("`'\"").rstrip("/")
        if not tok or tok in IGNORED:
            continue
        if tok.startswith("~"):
            tok = os.path.expanduser(tok)
        if not os.path.isabs(tok):
            tok = str(Path(root) / tok)
        out.append(real(tok))
    return out


def check_place(value, root, works):
    """結果の置き場の値を調べる。(OK なら実体のパスか None（返事だけ）, 止める理由 or None)。"""
    v = value.strip()
    if re.match(r"^なし[（(]返事だけ[）)]$", v):
        return None, None
    if v.startswith("なし"):
        return None, "「結果の置き場」は「なし（返事だけ）」の形で書いてください"
    v = v.strip("`").strip()
    if re.search(r"\s", v):
        return None, "「結果の置き場」はパス1つだけにしてください（パスのあとに文字・別のパスがあります。補足は別の行に）"
    if not v or re.search(r"[\x00-\x1f*?]", v):
        return None, "「結果の置き場」にパスが読めません（絶対パス1つで書いてください）"
    if v.startswith("~") or v.startswith("$"):
        return None, "「結果の置き場」は絶対パスで書いてください（~ や変数は使えません）"
    if not os.path.isabs(v):
        return None, "「結果の置き場」は絶対パスで書いてください（相対パスは使えません）"
    if ".." in v.replace("\\", "/").split("/"):
        return None, "「結果の置き場」に .. は使えません"
    place = real(v)
    if ".git" in v.replace("\\", "/").split("/") or any(c == ".git" or c.endswith(".git") for c in place.split("/")):
        return None, "「結果の置き場」に .git を含むパスは置けません"
    rr0 = real(root)
    if place != rr0 and os.path.dirname(place) == rr0:
        return None, "「結果の置き場」が本人のフォルダの直下のフォルダ（かファイル）そのものです。その下のフォルダかファイルを指定してください"
    for f in protected_places(root):
        if is_under(place, f) or is_under(f, place):
            return None, "「結果の置き場」が置けない場所（00_タスク管理/data/・設定・.claude・scripts・.git・プラグインなど、またはその親）です"
    for w in works:
        if place == w or is_under(w, place):
            return None, "「結果の置き場」が作業場所そのもの（または親）です。作業場所の中のサブフォルダかファイルを指定してください"
    rr = real(root)
    if not is_under(place, rr):  # 本人のフォルダの外は、作業場所の中か一時の場所だけ
        if not any(is_under(place, w) for w in works) and not any(is_under(place, t) for t in temp_places()):
            return None, "本人のフォルダの外の「結果の置き場」は、作業場所の中か /tmp の下だけ置けます"
    return place, None


def record_place(root, place, prompt, sub):
    head = next((ln.strip() for ln in prompt.splitlines() if ln.strip()), "")
    line = {"ts": time.time(), "at": time.strftime("%Y-%m-%d %H:%M:%S"), "path": place, "head": head[:200], "subagent": sub}
    p = Path(root).joinpath(*RECORD_REL)
    with open(p, "a", encoding="utf-8") as f:
        f.write(json.dumps(line, ensure_ascii=False) + "\n")


# ---- PreToolUse ----

def judge_call(payload):
    """(止める理由 or None, 記録するパス or None)。"""
    ti = payload.get("tool_input") if isinstance(payload.get("tool_input"), dict) else {}
    sub = ti.get("subagent_type")
    role = TARGET_SUBAGENTS.get(sub) if isinstance(sub, str) else None
    if role is None:
        return None, None  # maker・checker 以外は見ない
    prompt = ti.get("prompt") if isinstance(ti.get("prompt"), str) else ""
    root = find_root(payload)
    if root is None:
        return None, None  # 本人のフォルダの外（タスクの欄を照らせない）
    if field_count(prompt, "種別") >= 2:
        return "指示書の「種別」の行が2つ以上あります。1つにしてください", None
    kind = parse_kind(field(prompt, "種別"))
    if kind is None:
        return "指示書に「種別：作業（または 確かめ・見積もり・会議・振り返り・調べもの）」の行がありません", None
    if kind in PASS_KINDS:
        return None, None
    if kind not in WORK_KINDS:
        return f"指示書の「種別」が「{kind}」です。作業・確かめ・見積もり・会議・振り返り・調べもの のどれかで書いてください", None
    nums = task_numbers(prompt)
    if not nums:
        return "指示書に T 番号（例 T460）が見つかりません。タスクの「読むスキル」の欄と照らせないので、タスクの番号を書いてください", None
    tid = "T" + nums[0]
    task = load_task(root, tid)
    if task is None:
        return f"{tid} が tasks.json に見つかりません。タスクの「読むスキル」の欄と照らせません", None
    asked = parse_skills(field(prompt, "読むスキル"))
    listed, default, extra = task_skill_set(task, role)
    allowed = listed if listed is not None else (default | extra)
    if not asked:
        return f"指示書の「読むスキル」が空か、行がありません（{tid} の欄：{('、'.join(sorted(allowed)) or 'なし')}）", None
    over = asked - allowed
    if over:
        return (f"指示書の「読むスキル」にタスク {tid} の欄に無いものがあります：{'、'.join(sorted(over))}"
                f"（欄：{('、'.join(sorted(allowed)) or 'なし')}）"), None
    if not (asked & default):
        return (f"指示書の「読むスキル」が、{tid} の type・デザイン・記事の既定（{('、'.join(sorted(default)) or 'なし')}）"
                "のどれも含んでいません"), None
    if role == "checker":
        place_line = field(prompt, "結果の置き場")
        if place_line is None:
            return "確かめる人の指示書に「結果の置き場：<絶対パス>」（返事だけなら「結果の置き場：なし（返事だけ）」）の行がありません", None
        works = work_places(root, field(prompt, "作業場所"))
        place, why = check_place(place_line, root, works)
        if why:
            return why, None
        return None, place
    return None, None


def pre(payload):
    why, place = judge_call(payload)
    if why:
        sys.stderr.write("部下を呼べません：" + why + "\n")
        return 2
    if place:
        root = find_root(payload)
        ti = payload.get("tool_input") or {}
        record_place(root, place, ti.get("prompt") or "", ti.get("subagent_type"))
    return 0


# ---- SubagentStop（⑤） ----

EMPTY_SKILLS = re.compile(r"^(?:は)?[\s、。.\-ー―—:：]*(?:なし|無し|ない|無|空|未記入|不明|書いていません|書いてありません|記載(?:は)?(?:ありません|なし)|ありません)?[\s。.]*$"
                          r"|書いていません|書いてありません|記載(?:は)?(?:ありません|なし)")


def _skills_line_empty(msg):
    """「読んだスキル」の欄の中身が空・「なし」・「書いていません」か。ラベルと同じ行、空なら次の空でない行（見出し・表の区切りは飛ばす）を見る。"""
    i = msg.index("読んだスキル")
    rest = msg[i + len("読んだスキル"):]
    first, _, tail = rest.partition("\n")
    body = re.sub(r"[*`|]", "", first).strip()
    body = re.sub(r"^[:：\s]+", "", body)
    if not body:
        for ln in tail.splitlines():
            t = re.sub(r"[*`|]", "", ln).strip()
            if not t:
                continue
            if t.startswith("#") or set(t) <= set("-: "):
                break
            body = re.sub(r"^[-・\s]+", "", t)
            break
    return bool(EMPTY_SKILLS.search(body))


def stop(payload):
    at = payload.get("agent_type")
    if not isinstance(at, str) or TARGET_SUBAGENTS.get(at) is None:
        return 0
    msg = payload.get("last_assistant_message")
    msg = msg if isinstance(msg, str) else ""
    if "読んだスキル" in msg:
        if not _skills_line_empty(msg):
            return 0
    head = re.sub(r"^[\s#*>\-・`_]+", "", msg)
    if head.startswith("止まった"):
        return 0
    print(json.dumps({"systemMessage": f"警告：{at} の報告に「読んだスキル」の欄がありません（差し戻しはしません）。"
                                       "確かめる人が、指示書の読むスキルと突き合わせてください"}, ensure_ascii=False))
    return 0


def main():
    try:
        payload = json.loads(sys.stdin.read())
        if not isinstance(payload, dict):
            return 0
        ev = payload.get("hook_event_name")
        if ev == "SubagentStop":
            return stop(payload)
        if ev == "PreToolUse" or "tool_input" in payload:
            return pre(payload)
        return 0
    except Exception as e:  # 読み忘れの守りが壊れても、部下を止めない
        sys.stderr.write(f"skill_guard.py が読み切れませんでした（部下は止めません）：{type(e).__name__}: {e}\n")
        return 1


if __name__ == "__main__":
    for _s in (sys.stdout, sys.stderr):
        try:
            _s.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    try:
        sys.stdin.reconfigure(encoding="utf-8", errors=sys.stdin.errors)
    except Exception:
        pass
    sys.exit(main())
