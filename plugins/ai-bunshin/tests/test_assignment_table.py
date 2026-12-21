"""仕事の種類と担当の一覧（T111）のテスト。ルール（rules/commander.md）とスクリプト（scripts/update_dashboard.py）が食い違わない。
- A. 部下の名前：役割分担の表の作る人・確かめる人（subagent_type `ai-bunshin:maker`・`ai-bunshin:checker`）が、スクリプトの MEMBER_LABEL と agents/ のファイルに一致する。
     今の7つの名前（buka-a など）は ROLE_OF で maker・checker に読み替わる（T460 の6-1）
- B. 振り分けの表：種類ごとの読むスキルの既定（commander.md の表）が、スクリプトの TYPE_SKILLS と一致する。作る人・確かめる人の欄の「作る人」「確かめる人」が、
     スクリプトの ASSIGNMENT に maker・checker が入っているかと合う（どちらかを変えると落ちる）。
     スクリプトだけが許している作る人（指揮官・部下E・部下A など）は、下の SCRIPT_ONLY_MAKERS に書いたものだけ。増減したら落ちる
- C. 表の崩れ：commander.md のすべての表が Markdown の表として読める（見出し行・区切り行・列の数・前の空行）
- D. 文面：振り分けの回答例は役割名、`! …` に説明がある、確かめる部下（B・D）に作る側向けの「対応表で返す」の行が無い
本物の自分のフォルダは使わない。スクリプトは読み込まず、ast で表だけ取り出す（副作用なし）。
別の場所のファイルで試すときは、環境変数 COMMANDER_PATH・DASH_PATH・AGENTS_DIR で差し替える。
実行：python3 tests/test_assignment_table.py（失敗があれば終了コード1）"""
import ast
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN = os.path.abspath(os.path.join(HERE, ".."))
COMMANDER_PATH = os.environ.get("COMMANDER_PATH") or os.path.join(PLUGIN, "rules", "commander.md")
DASH_PATH = os.environ.get("DASH_PATH") or os.path.join(PLUGIN, "scripts", "update_dashboard.py")
AGENTS_DIR = os.environ.get("AGENTS_DIR") or os.path.join(PLUGIN, "agents")

# スクリプトだけが許している作る人（ルールの表には「作る人」としか書かない。今の名前の作る人・指揮官・design）。
# ここに書いたものと違いが出たら落ちる＝どちらかを変えたときに気づける
SCRIPT_ONLY_MAKERS = {
    "資料": {"buka-a", "指揮官", "design"},
    "調査・分析・設計": set(),
    "開発": {"dev-a", "指揮官", "design"},
    "分析": {"analyst", "指揮官"},
    "研修": {"trainer", "buka-a", "指揮官", "design"},
}
NOT_IN_SCRIPT = {"本人"}   # 本人の仕事は assignee が本人のとき、スクリプトが検査しない（表には書く）

fails = 0


def case(fn):
    global fails
    try:
        fn()
        print(f"  ok   {fn.__name__}")
    except AssertionError as e:
        fails += 1
        print(f"  FAIL {fn.__name__}: {e}")
    except Exception as e:  # noqa: BLE001
        fails += 1
        print(f"  FAIL {fn.__name__}: {e.__class__.__name__}: {e}")
    return fn


def read_lines(path):
    with open(path, encoding="utf-8") as f:
        return f.read().split("\n")


def script_value(name):
    """update_dashboard.py の最上位の代入 name = {...} を、実行せずに取り出す。"""
    with open(DASH_PATH, encoding="utf-8") as f:
        tree = ast.parse(f.read())
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == name for t in node.targets):
            return ast.literal_eval(node.value)
    raise AssertionError(f"{name} がスクリプトに見つからない")


LINES = read_lines(COMMANDER_PATH)


def table_blocks(lines):
    """表の行（先頭が | の行）の連続したまとまり。[(開始行番号(1始まり), [行, ...])]"""
    blocks, cur = [], []
    for i, l in enumerate(lines, 1):
        if l.strip().startswith("|"):
            if not cur:
                cur_start = i
            cur.append(l.strip())
        elif cur:
            blocks.append((cur_start, cur))
            cur = []
    if cur:
        blocks.append((cur_start, cur))
    return blocks


def cells(row):
    return [c.strip() for c in row.strip().strip("|").split("|")]


def is_delimiter(row):
    cs = cells(row)
    return bool(cs) and all(re.fullmatch(r":?-{3,}:?", c) for c in cs)


def table_after(heading_part):
    """見出しの文字列を含む行より後ろで最初の表（行のリスト）。"""
    start = next(i for i, l in enumerate(LINES) if heading_part in l)
    for at, rows in table_blocks(LINES):
        if at > start + 1:
            return rows
    raise AssertionError(f"{heading_part} の後ろに表が無い")


def role_table():
    return table_after("## 役割分担")


def assignment_table():
    return table_after("### 振り分け（誰がやるか）")


def ids(cell):
    return set(re.findall(r"`([^`]+)`", cell))


# ---------- A. 部下の名前 ----------
print("## A. 部下の名前")


@case
def a1_roles_table_members_match_member_label():
    label = script_value("MEMBER_LABEL")   # {"buka-a": "部下A", ..., "maker": "作る人", "checker": "確かめる人"}
    rows = {}
    for r in role_table()[2:]:
        c = cells(r)
        m = re.match(r"(.+?)（subagent_type `ai-bunshin:([^`]+)`）", c[0])
        if m:
            rows[m.group(2)] = m.group(1)
    assert rows == {"maker": "作る人", "checker": "確かめる人"}, f"役割分担の表 {rows}"
    for k, v in rows.items():
        assert label.get(k) == v, f"{k} は {label.get(k)} のはずが {v}"


@case
def a2_every_member_has_an_agent_file():
    label = script_value("MEMBER_LABEL")
    files = {n[:-3] for n in os.listdir(AGENTS_DIR) if n.endswith(".md")}
    assert set(label) == files, f"スクリプト {sorted(label)} ／ agents/ {sorted(files)}"


@case
def a3_legacy_names_read_as_maker_or_checker():
    """今の7つの名前の読み替え（設計 v9 の6-1）。部下の名前の読み替えは ROLE_OF にだけある。"""
    label, role_of = script_value("MEMBER_LABEL"), script_value("ROLE_OF")
    legacy = {k for k in label if k not in ("maker", "checker")}
    assert set(role_of) == set(label), f"ROLE_OF {sorted(role_of)} ／ MEMBER_LABEL {sorted(label)}"
    assert {role_of[k] for k in legacy} == {"maker", "checker"}, role_of
    for k, v in {"buka-a": "maker", "buka-b": "checker", "dev-a": "maker", "dev-b": "checker", "design": "maker",
                 "analyst": "maker", "trainer": "maker"}.items():
        assert role_of[k] == v, f"{k} は {role_of[k]} のはずが {v}"


# ---------- B. 振り分けの表 ----------
print("## B. 振り分けの表とスクリプト")


def commander_assignment():
    """種類 → (作る人の欄の文, 確かめる人の欄の文)。"""
    out = {}
    for r in assignment_table()[2:]:
        c = cells(r)
        typ = next(iter(ids(c[0])))
        out[typ] = (c[2], c[3])
    return out


SKILL_WORDS = ["文書", "開発", "データ集計", "研修", "記事", "校閲", "画面テスト", "デザイン"]


@case
def b1_same_types():
    types = set(commander_assignment())
    script = set(script_value("ASSIGNMENT"))
    assert types - NOT_IN_SCRIPT == script, f"ルールの表 {sorted(types)} ／ スクリプト {sorted(script)}"
    assert NOT_IN_SCRIPT <= types, "本人の行が表に無い"
    assert set(script_value("TYPE_SKILLS")) <= script, "TYPE_SKILLS に ASSIGNMENT に無い種類がある"


@case
def b2_table_says_maker_and_checker_when_the_script_allows_them():
    table, script = commander_assignment(), script_value("ASSIGNMENT")
    for typ, (mk, rv) in table.items():
        if typ in NOT_IN_SCRIPT:
            continue
        if "作る人" in mk and not mk.startswith("`指揮官`"):   # 指揮官が作る行は、データ集計を出す先として「作る人」と書いてあるだけ
            assert "maker" in script[typ][0], f"{typ}：表は作る人と書くが、スクリプトの作る人に maker が無い"
        if "確かめる人" in rv:
            assert "checker" in script[typ][1], f"{typ}：表は確かめる人と書くが、スクリプトの確かめる人に checker が無い"
        assert "確かめる人" in rv, f"{typ}：確かめる人の欄に「確かめる人」が無い：{rv[:40]}"


@case
def b3_default_skills_in_the_table_match_the_script():
    """表の「作る人（文書…）」の括弧の中の既定スキルが、スクリプトの TYPE_SKILLS（調査・分析・設計は確かめる人の欄）と合う。"""
    table, skills = commander_assignment(), script_value("TYPE_SKILLS")
    for typ, want in skills.items():
        mk, rv = table[typ]
        cell = rv if typ == "調査・分析・設計" else mk
        for sk in want:
            assert sk in cell, f"{typ}：既定のスキル「{sk}」が表の「{cell[:50]}」に無い"
    assert "記事" in table["資料"][0] and "校閲" in table["資料"][1], "資料の行に記事・校閲の既定が無い"
    for typ, (mk, rv) in table.items():
        if typ in skills and not mk.startswith("`指揮官`"):
            for sk in SKILL_WORDS:
                if sk in mk + rv:
                    allowed = set(skills[typ]) | {"記事", "校閲", "画面テスト"}
                    assert sk in allowed, f"{typ}：表にあるスキル「{sk}」がスクリプトの既定（{skills[typ]}）に無い"


@case
def b4_script_only_makers_are_exactly_the_known_ones():
    """スクリプトの作る人のうち、表で「作る人」と書いた分（maker）を除いたものが、控えと同じ。"""
    script, table = script_value("ASSIGNMENT"), commander_assignment()
    for typ, known in SCRIPT_ONLY_MAKERS.items():
        extra = script[typ][0] - {"maker"} - ({"指揮官"} if "`指揮官`" in table[typ][0] else set())   # 表に指揮官と書いた行は控えに数えない
        assert extra == known, f"{typ}：スクリプトだけの作る人 {sorted(extra)} ／ 控え {sorted(known)}"
    assert set(SCRIPT_ONLY_MAKERS) == set(script), "控えの種類がスクリプトと違う"


@case
def b5_owner_row_exists_and_has_no_reviewer():
    row = next(cells(r) for r in assignment_table()[2:] if "`本人`" in cells(r)[0])
    assert row[2] == "本人" and row[3] in ("—", "-"), row


# ---------- C. 表の崩れ ----------
print("## C. commander.md の表")


@case
def c1_every_table_has_header_delimiter_and_same_columns():
    blocks = table_blocks(LINES)
    assert len(blocks) >= 6, f"表が少ない（{len(blocks)}）"
    for at, rows in blocks:
        assert len(rows) >= 3, f"{at} 行目：表が見出しと区切りだけ、または行が1つだけ切れている（{len(rows)} 行）"
        assert is_delimiter(rows[1]), f"{at} 行目：2行目が区切り行（|---|）でない（見出しの無い表の続きかもしれない）"
        n = len(cells(rows[0]))
        for k, r in enumerate(rows):
            assert len(cells(r)) == n, f"{at + k} 行目：列の数が {len(cells(r))}（見出しは {n}）"


@case
def c2_a_blank_line_comes_before_every_table():
    """直前が文章の行だと、表として読まれない書き方がある。表の前は空行にする。"""
    for at, rows in table_blocks(LINES):
        before = LINES[at - 2] if at >= 2 else ""
        assert not before.strip(), f"{at} 行目の表の前が空行でない：{before[:30]}"


@case
def c3_no_stray_row_after_a_blank_line_in_the_roles_table():
    """役割分担の表に、本人の行が入っている（空行で切れて表の外に出ていない）。"""
    assert any(r.startswith("| **本人**") for r in role_table()), "本人の行が役割分担の表の外にある"


# ---------- D. 文面 ----------
print("## D. 文面")


def commander_text():
    return "\n".join(LINES)


@case
def d1_assignment_example_uses_role_names():
    t = commander_text()
    assert "開発なので部下C" not in t, "振り分けの回答例が「開発なので部下C」のまま"
    ex = next((l for l in LINES if "回答に1行で伝える" in l), "")
    assert "作る人" in ex and "確かめる人" in ex, f"振り分けの回答例に「作る人」「確かめる人」が無い：{ex[:80]}"
    assert "部下C" not in ex and "部下D" not in ex, f"振り分けの回答例に部下C・部下D が残っている：{ex[:80]}"


@case
def d2_bang_commands_are_explained():
    t = commander_text()
    for m in re.finditer(r"`! …`", t):
        near = t[m.start():m.start() + 120]
        assert "入力欄" in near, f"`! …` の近くに説明が無い：{near[:50]}"
    assert t.count("`! …`") >= 2


@case
def d3_reviewer_agents_do_not_have_the_makers_reply_table_line():
    for name in ("buka-b", "dev-b"):
        t = open(os.path.join(AGENTS_DIR, name + ".md"), encoding="utf-8").read()
        assert "確かめる人の指摘には" not in t, f"{name}.md に作る側向けの「確かめる人の指摘には…対応表で返す」が残っている"
        assert "修正の対応表が指摘と1対1か" in t, f"{name}.md から確かめる側の行が消えている"


@case
def d4_makers_keep_the_reply_table_line():
    for name in ("buka-a", "dev-a"):
        t = open(os.path.join(AGENTS_DIR, name + ".md"), encoding="utf-8").read()
        assert "確かめる人の指摘には" in t, f"{name}.md から「対応表で返す」が消えている"


print(f"\n失敗 {fails} 件")
sys.exit(1 if fails else 0)
