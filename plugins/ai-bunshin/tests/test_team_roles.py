"""作る人（maker）・確かめる人（checker）の読み替えと、振り分けの警告・チームの数え（T460 実装C2。設計 v9 の6-1）のテスト。
- 読み替え：今の7つの値（buka-a など）は tasks.json にそのまま残り、maker・checker として数える。maker・checker の値も受け付ける
- 振り分けの警告：作る人が checker なのに skills の欄に「確かめ」が無い／確かめる人が作る人と同じ／skills の欄が type の既定を含まない。
  skills の欄が無い古いタスクは type の既定で見るので警告しない。「type に合う部下か」の警告は無い
- チームの数え：今の名前と maker・checker を二重に数えない。金曜のまとめで maker・checker は「やめる候補」に出ない。「部下の追加」ではなく「業務のスキルを足す」
- 本人に見せる Excel の「デザイン」の列は「作る人＋デザイン」
実行：python3 tests/test_team_roles.py（失敗があれば終了コード1）。一時フォルダだけで動く（本物のフォルダは使わない）"""
import json, os, subprocess, sys, tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.environ.get("DASH_PATH") or os.path.abspath(os.path.join(HERE, "..", "scripts", "update_dashboard.py"))   # DASH_PATH で別の場所のスクリプトを試せる
BASE = os.path.realpath(tempfile.mkdtemp(prefix="teamrolechk_"))
FRIDAY = "2026-12-04"
fails = 0
_n = 0

try:
    import openpyxl
except ImportError:
    openpyxl = None


def check(name, ok, detail=""):
    global fails
    print(("OK   " if ok else "FAIL ") + name + ("" if ok else f"\n     {str(detail)[:600]}"))
    if not ok:
        fails += 1


def base_task(tid, **kw):
    t = {"id": tid, "title": f"仕事{tid}", "status": "ToDo", "points": 1, "department": "総務", "priority": 1, "sprint": "S001"}
    t.update(kw)
    return t


def make_home(tasks, team=None):
    """一時の本人のフォルダを作る。team は config の team。"""
    global _n
    _n += 1
    home = os.path.join(BASE, f"home{_n}")
    os.makedirs(os.path.join(home, "設定"))
    os.makedirs(os.path.join(home, "00_タスク管理", "data"))
    cfg = {"owner": "テスト", "owner_call": "テストさん", "ai_name": "テストAI", "departments": ["総務"]}
    if team is not None:
        cfg["team"] = team
    json.dump(cfg, open(os.path.join(home, "設定", "config.json"), "w", encoding="utf-8"), ensure_ascii=False)
    data = {"project": {"name": "テストAI", "daily_capacity_default": 8.0, "holidays": []}, "daily_sprints": [],
            "sprints": [{"id": "S001", "start": "2026-11-30", "end": "2026-12-04", "goal": "g", "status": "進行中", "pdca": "Do"}],
            "tasks": tasks}
    json.dump(data, open(os.path.join(home, "00_タスク管理", "data", "tasks.json"), "w", encoding="utf-8"), ensure_ascii=False)
    return home


def run(args, home, stdin=None):
    env = {k: v for k, v in os.environ.items() if k not in ("AI_BUNSHIN_HOME", "CLAUDE_PROJECT_DIR")}
    env["HOME"] = os.path.join(BASE, "fakehome")
    env["AI_BUNSHIN_HOME"] = home
    return subprocess.run([sys.executable, SCRIPT, *args], capture_output=True, text=True, cwd=home, env=env, input=stdin)


PROBE = r"""
import importlib.util, json, os, sys
spec = importlib.util.spec_from_file_location("ud", sys.argv[1]); m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
tasks = json.load(open("00_タスク管理/data/tasks.json", encoding="utf-8"))["tasks"]
for t in tasks:
    t.setdefault("_flag", "")
print(json.dumps({"warns": m.assignment_warnings(tasks), "role_of": m.ROLE_OF, "label": m.MEMBER_LABEL,
                  "counted": m.counted_team(), "role_name": [m.role_name("maker"), m.role_name("checker"), m.role_name("dev-a")]},
                 ensure_ascii=False))
"""


def probe(tasks, team=None):
    home = make_home(tasks, team)
    env = {k: v for k, v in os.environ.items() if k not in ("AI_BUNSHIN_HOME", "CLAUDE_PROJECT_DIR")}
    env["HOME"] = os.path.join(BASE, "fakehome")
    env["AI_BUNSHIN_HOME"] = home
    r = subprocess.run([sys.executable, "-c", PROBE, SCRIPT], capture_output=True, text=True, cwd=home, env=env)
    assert r.returncode == 0, r.stderr[-500:]
    return json.loads(r.stdout.strip().splitlines()[-1])


def warns(*tasks, team=None):
    return probe(list(tasks), team)["warns"]


def has(ws, *words):
    return any(all(w in x for w in words) for x in ws)


# --- 1. 読み替え ---
print("## 1. 読み替え")
p = probe([base_task("T001", type="開発", assignee="dev-a", reviewer="dev-b")])
ro = p["role_of"]
check("今の7つの値の読み替え（6-1 の表どおり）",
      all(ro[k] == v for k, v in {"buka-a": "maker", "buka-b": "checker", "dev-a": "maker", "dev-b": "checker", "design": "maker",
                                   "analyst": "maker", "trainer": "maker"}.items()), ro)
check("maker・checker の値も読み替えの表にある（そのまま）", ro["maker"] == "maker" and ro["checker"] == "checker", ro)
check("本人に見せる名前：maker は作る人・checker は確かめる人・dev-a は今のまま部下C",
      p["role_name"] == ["作る人", "確かめる人", "部下C"], p["role_name"])

# --- 2. 振り分けの警告 ---
print("## 2. 振り分けの警告")
w = warns(base_task("T001", type="開発", assignee="dev-a", reviewer="dev-b"),
          base_task("T002", type="資料", assignee="buka-a", reviewer="buka-b"),
          base_task("T003", type="分析", assignee="analyst", reviewer="buka-b"),
          base_task("T004", type="研修", assignee="trainer", reviewer="buka-b"))
check("skills の欄が無い古いタスクは、今の名前の組み合わせでも警告しない", w == [], w)
w = warns(base_task("T001", type="開発", assignee="buka-a", reviewer="buka-b"),
          base_task("T002", type="資料", assignee="dev-a", reviewer="dev-b"))
check("「type に合う部下か」の警告は無い（開発なのに buka-a・資料なのに dev-a でも）", w == [], w)
w = warns(base_task("T001", type="開発", assignee="maker", reviewer="checker", skills=["開発"]),
          base_task("T002", type="資料", assignee="maker", reviewer="checker", skills=["文書"]))
check("maker・checker の値のタスクを受け付ける（警告なし）", w == [], w)

w = warns(base_task("T001", type="開発", assignee="dev-b", reviewer="指揮官", skills=["開発"]))
check("作る人が checker（dev-b）で skills に「確かめ」が無い → 警告", has(w, "T001", "作る人が 部下D", "確かめ"), w)
w = warns(base_task("T001", type="開発", assignee="dev-b", reviewer="指揮官", skills=["確かめ", "開発"]))
check("作る人が checker でも skills に「確かめ」があれば警告しない（確かめだけの仕事）", w == [], w)
w = warns(base_task("T001", type="開発", assignee="checker", reviewer="指揮官", skills=["開発"]))
check("作る人の値が checker でも同じ（role_name で作る人でなく確かめる人と出る）", has(w, "T001", "確かめる人", "確かめ"), w)
w = warns(base_task("T001", type="開発", assignee="dev-a", reviewer="dev-a"))
check("確かめる人が作る人と同じ → 警告（skills の欄が無くても）", has(w, "T001", "確かめる人が作る人と同じ", "部下C"), w)
w = warns(base_task("T001", type="調査・分析・設計", assignee="指揮官", reviewer="指揮官"))
check("指揮官が作って指揮官が確かめるのも警告", has(w, "T001", "同じ", "指揮官"), w)
w = warns(base_task("T001", type="開発", assignee="dev-a", reviewer="dev-b", skills=["文書"]))
check("skills の欄が type の既定を含まない → 警告（開発なのに文書だけ）", has(w, "T001", "既定", "文書", "開発"), w)
w = warns(base_task("T001", type="開発", assignee="dev-a", reviewer="dev-b", skills=["開発", "画面テスト"]),
          base_task("T002", type="開発", assignee="dev-a", reviewer="dev-b", skills=["〔S:開発〕"]),
          base_task("T003", type="開発", assignee="dev-a", reviewer="dev-b", skills=["ai-bunshin:work-開発"]))
check("既定を含めば警告しない・〔S:開発〕・work-開発 の書き方も開発にそろえる", w == [], w)
w = warns(base_task("T001", type="資料", assignee="buka-a", reviewer="buka-b", skills=["デザイン"], design=True),
          base_task("T002", type="資料", assignee="buka-a", reviewer="buka-b", skills=["記事"], title="テックブログ：今週の記事"),
          base_task("T003", type="資料", assignee="buka-a", reviewer="buka-b", skills=["校閲"], category="テックブログ"))
check("design: true は「デザイン」・記事（題か category に「テックブログ」）は「記事」「校閲」だけでも既定を含む", w == [], w)
w = warns(base_task("T001", type="資料", assignee="buka-a", reviewer="buka-b", skills=["記事"], title="ふつうの資料"))
check("題・category に「テックブログ」が無ければ記事の既定は効かない（資料なのに記事だけ → 警告）", has(w, "T001", "既定"), w)
w = warns(base_task("T001", type="本人の仕事", assignee="dev-a", reviewer="dev-b", skills=["なんでも"]))
check("既定の無い type（本人の仕事など）は skills の既定を見ない", w == [], w)

# 欄の形が崩れていても止まらない
w = warns(base_task("T001", type="開発", assignee="dev-a", reviewer="dev-b", skills=["work-dev"]),
          base_task("T002", type="資料", assignee="buka-a", reviewer="buka-b", skills=["work-doc"]),
          base_task("T003", type="開発", assignee="dev-b", reviewer="指揮官", skills=["確かめる", "開発"]),
          base_task("T004", type="開発", assignee="dev-b", reviewer="指揮官", skills=["確かめ", "work-dev"]),
          base_task("T005", type="研修", assignee="trainer", reviewer="buka-b", skills=["Training"]),
          base_task("T006", type="開発", assignee="dev-a", reviewer="dev-b", skills=["画面テスト", "dev"]))
check("書き方のゆれ（work-dev・work-doc・確かめる・Training・dev）を決まった値にそろえる（誤警告しない）", w == [], w)
w = warns(base_task("T001", type="開発", assignee="dev-b", reviewer="指揮官", skills=["確かめ"]),
          base_task("T002", type="資料", assignee="buka-b", reviewer="指揮官", skills=["確かめ"], design=True))
check("「確かめ」だけの欄は、type の既定を含むかを見ない（警告しない）。確かめ・作る人が checker でも", w == [], w)
w = warns(base_task("T001", type="開発", assignee="dev-b", reviewer="指揮官", skills=["確かめ", "文書"]))
check("「確かめ」のほかに別の業務だけを入れたときは、type の既定を含まない警告が出る", has(w, "T001", "既定", "開発"), w)
w = warns(base_task("T001", type="開発", assignee="dev-a", reviewer="dev-b", skills=[]),
          base_task("T002", type="開発", assignee="dev-a", reviewer="dev-b", skills=None),
          base_task("T003", type="開発", assignee="dev-a", reviewer="dev-b", skills=123),
          base_task("T004", type="開発", assignee="dev-a", reviewer="dev-b", skills=[None, 5, {"a": 1}]),
          base_task("T005", type="開発", assignee="dev-a", reviewer="dev-b", skills="開発、確かめ"))
check("skills が空・null・数・変な要素・文字でも落ちない（欄が読めないものは古いタスクと同じ扱い）", w == [] or all("T005" not in x for x in w), w)

w = warns(base_task("T001", type="開発", assignee="dev-b", reviewer="dev-b", skills=["開発"], status="完了"),
          base_task("T002", type="本人の仕事", assignee="テスト", reviewer="テスト"))
check("完了したタスクと本人のタスクは見ない", w == [], w)
w = warns(base_task("T001", type="開発", assignee=None, reviewer=None))
check("作る人が未設定なら（未設定）と出る（今までどおり）", has(w, "T001", "（未設定）"), w)
w = warns(base_task("T001", assignee="dev-a", reviewer="dev-b"))
check("種類（type）が未設定の警告は今までどおり", has(w, "T001", "種類"), w)
w = warns(base_task("T001", type="開発", assignee="maker", reviewer="checker", skills=["開発"]), team={"off": ["maker"]})
check("team.off に入れた maker は「使わない」と警告", has(w, "T001", "作る人", "team.off"), w)

# --- 3. チームの数え ---
print("## 3. チームの数え")
ALL_LEGACY = ["buka-a", "buka-b", "dev-a", "dev-b", "design", "analyst", "trainer"]
check("今の7人だけ使うとき：数えるのは今の7人（maker・checker を足して9にしない）",
      probe([base_task("T001", type="開発", assignee="dev-a", reviewer="dev-b")])["counted"] == ALL_LEGACY,
      probe([base_task("T001", type="開発", assignee="dev-a", reviewer="dev-b")])["counted"])
check("今の名前を全部使わない（team.off）とき：数えるのは maker・checker の2人",
      probe([base_task("T001", type="開発")], team={"off": ALL_LEGACY})["counted"] == ["maker", "checker"], "")
check("作る側（buka-a・dev-a・design・analyst・trainer）を全部使わないとき：確かめる側2人＋maker で3人",
      probe([base_task("T001", type="開発")], team={"off": ["buka-a", "dev-a", "design", "analyst", "trainer"]})["counted"]
      == ["buka-b", "dev-b", "maker"], "")
check("maker を使わない（team.off）なら数えない",
      probe([base_task("T001", type="開発")], team={"off": ALL_LEGACY + ["maker"]})["counted"] == ["checker"], "")

OLD = base_task("T000", type="開発", assignee="dev-a", reviewer="dev-b", status="完了", start="2026-10-01", done_date="2026-10-02")
RECENT = dict(status="完了", start="2026-12-01", done_date="2026-12-02")


def team_lines(tasks, team=None):
    r = run(["--today", FRIDAY, "--review-context"], make_home(tasks, team))
    assert r.returncode == 0 and "Traceback" not in r.stderr, r.stderr[-500:]
    out = r.stdout.splitlines()
    i = next(i for i, l in enumerate(out) if l.startswith("## チームのまとめ"))
    j = next((k for k in range(i + 1, len(out)) if out[k].startswith("## ")), len(out))
    return out[i:j]


tl = team_lines([OLD, base_task("T001", type="開発", assignee="dev-a", reviewer="dev-b", **RECENT)])
check("金曜のまとめ：使う部下の数／上限は 7／7（二重に数えない）", any("使う部下の数／上限：7／7" in l for l in tl), tl[:3])
check("金曜のまとめ：今の名前で書かれた仕事だけなら、maker・checker の行は出さない", not any("（maker）" in l or "（checker）" in l for l in tl), tl)
check("金曜のまとめ：呼ばれていない今の名前（部下E）は今までどおりやめる候補に出る", any("部下E" in l and "やめる候補" in l for l in tl), tl)

tl = team_lines([OLD, base_task("T001", type="開発", assignee="maker", reviewer="checker", **RECENT)])
mc = [l for l in tl if "（maker）" in l or "（checker）" in l]
check("金曜のまとめ：maker・checker で書かれた仕事は1行ずつ見せ、人数には入れない（7／7 のまま）",
      len(mc) == 2 and all("人数には入れない" in l for l in mc) and any("7／7" in l for l in tl), tl)
check("金曜のまとめ：maker・checker はやめる候補に出ない", not any(("（maker）" in l or "（checker）" in l) and "やめる候補" in l for l in tl), mc)

tl = team_lines([OLD], team={"off": ALL_LEGACY})
check("今の名前を全部使わないとき：2／7 で、maker・checker の行が出る", any("使う部下の数／上限：2／7" in l for l in tl)
      and any("（maker）" in l for l in tl) and any("（checker）" in l for l in tl), tl)
check("今の名前を全部使わないとき：仕事が0件でも（2週間以上たっていても）maker・checker はやめる候補に出ない",
      not any(("（maker）" in l or "（checker）" in l) and "やめる候補" in l for l in tl), tl)
mk = next(l for l in tl if "（maker）" in l)
check("使わない今の名前の仕事（dev-a の完了）は maker の件数に数える（直近14日が0でも、ここでは過去分なので 0）", "直近7日 0 件" in mk, mk)
tl = team_lines([OLD, base_task("T001", type="開発", assignee="dev-a", reviewer="dev-b", **RECENT)], team={"off": ALL_LEGACY})
mk = next(l for l in tl if "（maker）" in l)
ck = next(l for l in tl if "（checker）" in l)
check("今の名前の仕事は maker・checker の件数に読み替えて数える", "直近7日 1 件" in mk and "直近7日 1 件" in ck, (mk, ck))

OLD_ALL = [dict(OLD, id=f"T00{i}", assignee=a, reviewer=r) for i, (a, r) in
           enumerate([("buka-a", "buka-b"), ("dev-a", "dev-b"), ("design", None), ("analyst", None), ("trainer", None)], start=1)]
OLD_ALL = [dict(t, type="開発") for t in OLD_ALL]
tl = team_lines(OLD_ALL + [base_task("T050", type="開発", assignee="maker", reviewer="checker", **RECENT)])
cands = [l for l in tl if "やめる候補" in l]
check("maker・checker の値で書いた最近の仕事（欄なし）：今の7人は、同じ役として数えるので1人も「やめる候補」に出ない", cands == [], cands)
tl = team_lines(OLD_ALL + [base_task("T050", type="開発", assignee="maker", reviewer="checker", skills=["開発"], **RECENT)])
cands = "".join(l for l in tl if "やめる候補" in l)
check("欄で業務が分かるとき（開発）：開発の2人（部下C・D）だけに足す。ほかの人は今までどおりやめる候補",
      "部下C" not in cands and "部下D" not in cands and all(x in cands for x in ("部下A", "部下B", "部下E", "部下F", "部下G")), cands)
tl = team_lines(OLD_ALL + [base_task("T050", type="資料", assignee="checker", reviewer="指揮官", skills=["確かめ", "デザイン"], **RECENT)])
cands = "".join(l for l in tl if "やめる候補" in l)
check("確かめる人（checker）の仕事は、確かめる側の人にだけ足す（作る側の部下は足さない）。業務がデザインなら該当する確かめる人がいないので、確かめる側の全員（部下B・D）に足す",
      "部下B" not in cands and "部下D" not in cands and "部下A" in cands, cands)

two = [OLD] + [base_task(f"T10{i}", type="資料", assignee="buka-a", reviewer="buka-b", note="役：法務の目", **RECENT) for i in (1, 2)]
tl = team_lines(two)
rl = next(l for l in tl if "役を渡した仕事" in l)
check("役を渡した仕事が2回以上：「業務のスキルを足す候補」と出る（部下を足す候補とは出さない）",
      "業務のスキルを足す候補" in rl and "部下を足す" not in rl, rl)

# --- 4. Excel の「デザイン」の列 ---
print("## 4. 表示")
if openpyxl is None:
    print("SKIP Excel の列（openpyxl が無い）")
else:
    home = make_home([base_task("T001", type="資料", assignee="buka-a", reviewer="buka-b", design=True),
                      base_task("T002", type="資料", assignee="buka-a", reviewer="buka-b")])
    r = run(["--today", FRIDAY], home)
    check("通常の更新が落ちない", r.returncode == 0 and "Traceback" not in r.stderr, r.stderr[-400:])
    wb = openpyxl.load_workbook(os.path.join(home, "00_タスク管理", "タスク管理.xlsx"))
    vals = [str(c.value) for ws in wb for row in ws.iter_rows() for c in row if c.value is not None]
    check("design: true のタスクは「作る人＋デザイン」と出て、部下E とは出ない", "作る人＋デザイン" in vals and "部下E" not in vals, "")

print(f"\n{'失敗 ' + str(fails) + ' 件' if fails else 'すべて通りました'}")
sys.exit(1 if fails else 0)
