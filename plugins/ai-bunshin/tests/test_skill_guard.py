"""部下（maker・checker）を呼ぶ前の hook（scripts/skill_guard.py）のテスト。T460 設計 v9 の4章③・5章・10章の破られ方。
pytest でも、このファイルを直接（python3 tests/test_skill_guard.py）でも動く。失敗があれば終了コード1。

10章の破られ方との対応は、テスト名の先頭の番号（b01〜）と、docstring の「10章：」に書く。
本人のフォルダは、このテストが一時フォルダに作る（本物の tasks.json・ホームは触らない）。"""
import json
import os
import subprocess
import sys
import tempfile
import time
import unicodedata

HERE = os.path.dirname(os.path.abspath(__file__))
SG = os.path.join(HERE, "..", "scripts", "skill_guard.py")

TEST_HOME = tempfile.mkdtemp(prefix="sghome_")
OWNER = os.path.realpath(tempfile.mkdtemp(prefix="sgown_"))
OUTSIDE = os.path.realpath(tempfile.mkdtemp(prefix="sgout_"))  # 本人のフォルダの外の作業場所
WORK = os.path.join(OWNER, "02_成果物", "技術開発部", "AI分身")  # 作業場所（確かめる対象）
OKIBA = os.path.join(WORK, "確かめ結果")
TMPD = os.path.join(TEST_HOME, "tmpd")  # hook に渡す $TMPDIR。テストの一時フォルダ（本人のフォルダ・外の作業場所）を含まない別の場所にする
os.makedirs(TMPD, exist_ok=True)
UNDER_SLASH_TMP = os.path.realpath(OUTSIDE).startswith(os.path.realpath("/tmp") + os.sep)  # Linux では一時フォルダが /tmp の下。その場合 /tmp の外のテストはできない
for d in ("設定", os.path.join("00_タスク管理", "data"), "03_インプット", ".claude", "scripts", WORK):
    os.makedirs(os.path.join(OWNER, d), exist_ok=True)
open(os.path.join(OWNER, "設定", "config.json"), "w").write("{}")
RECORD = os.path.join(OWNER, "00_タスク管理", "data", "checker_paths.jsonl")


def _tasks():
    def t(i, typ, title="x", cat="その他", **kw):
        d = {"id": i, "type": typ, "title": title, "category": cat, "status": "未着手"}
        d.update(kw)
        return d
    return {"tasks": [
        t("T101", "開発", "OASYS の画面", "OASYS"),                                   # 欄なし・開発の既定
        t("T102", "資料", "テックブログ：記事の図", "テックブログ"),                  # 記事の既定
        t("T103", "資料", "営業資料", "その他", design=True),                          # design: true の既定
        t("T104", "分析", "アクセス数の集計", "その他"),
        t("T105", "開発", "CRM の画面", "CRM", skills=["開発", "画面テスト", "確かめ"]),  # 欄あり
        t("T106", "調査・分析・設計", "AI 分身の設計", "AI分身"),
        t("T107", "資料", "手順書", "その他"),                                        # 記事ではない
        t("T108", "研修", "研修の教材", "その他"),
        t("T109", "資料", "題に記事とだけ書いた資料（category は空）", ""),
        t("T110", "資料", "記事を書く", "", skills="記事、文書"),                      # 欄が文字列
    ]}


json.dump(_tasks(), open(os.path.join(OWNER, "00_タスク管理", "data", "tasks.json"), "w"), ensure_ascii=False)
os.makedirs(WORK, exist_ok=True)


def prompt(kind="作業", tid="T101", skills="開発", place=None, work=None, extra=""):
    lines = [f"タスク：{tid}", f"種別：{kind}" if kind is not None else "", f"type：開発", f"読むスキル：{skills}" if skills is not None else ""]
    lines.append(f"作業場所：{work if work is not None else WORK}")
    if place is not None:
        lines.append(f"結果の置き場：{place}")
    return "\n".join(x for x in lines if x != "") + ("\n" + extra if extra else "")


def call(sub, pr, cwd=None, root=OWNER):
    payload = {"hook_event_name": "PreToolUse", "tool_name": "Agent", "tool_input": {"subagent_type": sub, "prompt": pr}, "cwd": cwd or root}
    env = {**os.environ, "HOME": TEST_HOME, "CLAUDE_PROJECT_DIR": root, "TMPDIR": TMPD}
    env.pop("AI_BUNSHIN_HOME", None)
    p = subprocess.run([sys.executable, SG], input=json.dumps(payload, ensure_ascii=False), capture_output=True, text=True, cwd=root, env=env)
    return p.returncode, p.stderr


def maker(pr):
    return call("ai-bunshin:maker", pr)


def checker(pr):
    return call("ai-bunshin:checker", pr)


def stop_hook(agent_type, msg):
    payload = {"hook_event_name": "SubagentStop", "agent_type": agent_type, "last_assistant_message": msg}
    env = {**os.environ, "HOME": TEST_HOME, "CLAUDE_PROJECT_DIR": OWNER}
    p = subprocess.run([sys.executable, SG], input=json.dumps(payload, ensure_ascii=False), capture_output=True, text=True, cwd=OWNER, env=env)
    return p.returncode, p.stdout


def records():
    if not os.path.exists(RECORD):
        return []
    return [json.loads(x) for x in open(RECORD, encoding="utf-8") if x.strip()]


# ---- b01 今の7人・組み込みは通る ----
def test_b01_explore_passes_without_any_field():
    """10章：③の対象（Explore・外のリポジトリの専用エージェントを止めない）"""
    for sub in ("Explore", "general-purpose", "someplugin:their-agent"):
        assert call(sub, "ただの調べもの（種別も読むスキルも書かない）")[0] == 0, sub


def test_b02_existing_seven_pass_without_any_field():
    """10章：今の名前（buka-a ほか7人）の呼び出しは見ずに通す"""
    for sub in ("ai-bunshin:buka-a", "ai-bunshin:buka-b", "ai-bunshin:dev-a", "ai-bunshin:dev-b", "ai-bunshin:design",
                "ai-bunshin:analyst", "ai-bunshin:trainer", "buka-a", "dev-b"):
        assert call(sub, "T101 を作って")[0] == 0, sub


# ---- b03 種別 ----
def test_b03_no_kind_line_stops():
    """10章：呼び出しの種別（指示書に種別の行を書き忘れる）→ 止める"""
    for fn in (maker, checker):
        rc, err = fn(prompt(kind=None, place="なし（返事だけ）"))
        assert rc == 2 and "種別" in err, (rc, err)


def test_b04_name_only_maker_checker_are_also_checked():
    """10章：名前だけの maker・checker も見る"""
    assert call("maker", prompt(kind=None))[0] == 2
    assert call("checker", prompt(kind=None))[0] == 2
    assert call("maker", prompt())[0] == 0


def test_b05_estimate_meeting_review_research_pass():
    """10章：見積もり・会議・振り返り・調べものは止めない（T 番号つきの見積もりも、種別で見分ける）"""
    for kind in ("見積もり", "会議", "振り返り", "調べもの"):
        assert maker(prompt(kind=kind, skills=None))[0] == 0, kind
        assert checker(prompt(kind=kind, skills=None))[0] == 0, kind  # 置き場の行が無くても通す
    assert maker("種別：見積もり\n\nT101 の見積もり")[0] == 0


def test_b06_unknown_kind_stops():
    rc, err = maker(prompt(kind="その他"))
    assert rc == 2 and "種別" in err


# ---- b07 読むスキル ----
def test_b07_skills_must_be_subset_of_task_field():
    """10章：業務スキルの読み忘れが無い（欄に無いスキルは止める）"""
    assert maker(prompt(tid="T101", skills="開発"))[0] == 0
    rc, err = maker(prompt(tid="T101", skills="開発、記事"))
    assert rc == 2 and "記事" in err, err
    rc, err = maker(prompt(tid="T107", skills="文書、記事"))  # 手順書は記事ではない
    assert rc == 2


def test_b08_empty_or_missing_skills_stops():
    rc, err = maker(prompt(skills=None))
    assert rc == 2 and "読むスキル" in err
    assert maker(prompt(skills="なし"))[0] == 2


def test_b09_must_include_one_default():
    """10章：type の既定・design の既定・記事の既定のどれか1つ以上を含む。T430 の3段（図・本文・校閲）"""
    # 欄あり（開発・画面テスト）：既定の「開発」を含まない台本作りだけの指示書は止める
    assert maker(prompt(tid="T105", skills="画面テスト"))[0] == 2
    assert maker(prompt(tid="T105", skills="開発、画面テスト"))[0] == 0
    # 記事（type が資料で題か category にテックブログ）：図は デザイン が無いので 文書、校閲は checker に 記事・校閲
    assert maker(prompt(tid="T102", skills="記事"))[0] == 0
    assert checker(prompt(kind="確かめ", tid="T102", skills="校閲", place="なし（返事だけ）"))[0] == 0
    assert checker(prompt(kind="確かめ", tid="T102", skills="記事、校閲", place="なし（返事だけ）"))[0] == 0
    # maker に 校閲 は入らない（checker だけの既定）
    assert maker(prompt(tid="T102", skills="校閲"))[0] == 2


def test_b10_type_default_when_no_field():
    """欄が無いタスクは4章の type の既定表を使う"""
    assert maker(prompt(tid="T101", skills="開発"))[0] == 0
    assert maker(prompt(tid="T104", skills="データ集計"))[0] == 0
    assert maker(prompt(tid="T108", skills="研修"))[0] == 0
    assert maker(prompt(tid="T104", skills="文書"))[0] == 2
    # checker は 開発 に画面テストを足してよい
    assert checker(prompt(kind="確かめ", tid="T101", skills="開発、画面テスト", place="なし（返事だけ）"))[0] == 0
    assert maker(prompt(tid="T101", skills="開発、画面テスト"))[0] == 2  # maker には足せない
    # 調査・分析・設計：checker は 開発 か 文書
    assert checker(prompt(kind="確かめ", tid="T106", skills="文書", place="なし（返事だけ）"))[0] == 0
    assert checker(prompt(kind="確かめ", tid="T106", skills="開発", place="なし（返事だけ）"))[0] == 0


def test_b11_design_true_default_and_article_by_title_or_category():
    """10章：記事の見分け（type が資料で、題か category にテックブログ。note・「記事」の言葉では見分けない）"""
    assert maker(prompt(tid="T103", skills="デザイン"))[0] == 0  # design: true の既定
    assert maker(prompt(tid="T103", skills="文書"))[0] == 0
    assert maker(prompt(tid="T109", skills="記事"))[0] == 2  # 題に「記事」とあるだけでは記事の既定は入らない
    assert maker(prompt(tid="T110", skills="記事、文書"))[0] == 0  # 欄に書いてある（既定の文書を含む）
    assert maker(prompt(tid="T110", skills="記事"))[0] == 2  # 欄にあっても、題・category が記事でなければ既定は 文書 だけ


def test_b12_skill_name_forms():
    """work-dev・ai-bunshin: つき・〔S:開発〕・括弧の補足も同じスキルとして読む"""
    assert maker(prompt(tid="T101", skills="work-dev"))[0] == 0
    assert maker(prompt(tid="T101", skills="〔S:開発〕（＋案件の作法ノート）"))[0] == 0
    assert maker(prompt(tid="T101", skills="ai-bunshin:work-dev"))[0] == 0
    assert maker(prompt(tid="T105", skills="work-dev, work-ui-test"))[0] == 0


def test_b13_task_not_found_or_no_number_stops():
    rc, err = maker(prompt(tid="T999"))
    assert rc == 2 and "T999" in err
    rc, err = maker("種別：作業\n読むスキル：開発")
    assert rc == 2 and "タスク：T0XX" in err and "頭の行" in err, err
    # 本文（頭の行の外）に T 番号があっても、頭の行に「タスク：」が無ければ使わない
    rc, err = maker("種別：作業\n読むスキル：開発\n\n## 前提\nT101 の続き\nタスク：T101")
    assert rc == 2 and "タスク：T0XX" in err, err


def test_b13b_only_head_lines_are_read():
    """試しの指摘2・3：頭の行（6つの名前の行が続く間）だけを読む。差し戻しの指摘を貼っても、引用の中の種別・タスクを読まない"""
    pasted = "\n\n## 部下D の指摘（貼り付け）\n> 種別：作業\n> タスク：T104\n> 読むスキル：データ集計\n\n種別：確かめ\nタスク：T104\n"
    assert maker(prompt(tid="T101", skills="開発") + pasted)[0] == 0  # T101 の欄で照らす・種別は2つと数えない
    assert maker(prompt(tid="T101", skills="データ集計") + pasted)[0] == 2  # 本文の読むスキルは使わない
    # 先頭の空行は飛ばす。## で始まる行の前までが頭
    assert maker("\n\n" + prompt(tid="T101", skills="開発"))[0] == 0
    pr = prompt(tid="T101", skills="開発").replace("種別：作業\n", "## 前提\n種別：作業\n")  # 種別が見出しのあと（本文）にある
    assert maker(pr)[0] == 2
    # 前提は6行のあと（空行を挟む）。T 番号が前提にあっても、「タスク：」の行の番号を使う
    assert maker(prompt(tid="T101", skills="開発") + "\n\n前提：T104 の集計が済んでいる")[0] == 0


def test_b13c_pasted_review_without_blank_line_passes():
    """最後の確かめの指摘1：6行のすぐ下に空行なしで指摘（> 種別：… を含む）を貼っても、引用は頭ではない"""
    quoted = "\n> 種別：作業\n> タスク：T104\n> 読むスキル：データ集計\n> 結果の置き場：/x"
    assert maker(prompt(tid="T101", skills="開発") + quoted)[0] == 0
    assert maker(prompt(tid="T101", skills="データ集計") + quoted)[0] == 2  # 引用の読むスキルは使わない
    assert checker(prompt(kind="確かめ", place="なし（返事だけ）") + quoted)[0] == 0
    # 空行を1つ入れて ## 前回の指摘 の見出しの下に貼る形（決めた型）も通る
    assert maker(prompt(tid="T101", skills="開発") + "\n\n## 前回の指摘\n1. [中] 種別：作業 の行が…" + quoted)[0] == 0


def test_b13d_leading_heading_is_skipped_but_premise_first_stops():
    """最後の確かめの指摘2：先頭の見出し行は飛ばす。前提が6行より先だと頭が空になり、止まり理由に「6行から始めて」が出る"""
    assert maker("### T101\n" + prompt(tid="T101", skills="開発"))[0] == 0
    assert maker("\n\n# 指示書\n\n" + prompt(tid="T101", skills="開発"))[0] == 0
    # 前提が6行のあと（空行を挟む）なら通る
    assert maker(prompt(tid="T101", skills="開発") + "\n\n## 前提\n- 道具：確認済み")[0] == 0
    # 前提が先だと止まる。理由の文に「頭の6行から始めてください」が出る
    for pr in ("前提：T101 の続き\n" + prompt(tid="T101", skills="開発"), "## 前提\n- 道具\n" + prompt(tid="T101", skills="開発"),
               "T101 の依頼\n" + prompt(tid="T101", skills="開発")):
        for fn in (maker, checker):
            rc, err = fn(pr)
            assert rc == 2 and "指示書は頭の6行から始めてください（見出し・前提・前回の指摘は6行のあと）" in err, (pr, err)
    # 6行の途中に前提が挟まる → そこで頭が終わる（タスクの行だけが頭）→ 種別が無いので止まる
    rc, err = maker("タスク：T101\n前提：x\n種別：作業\n読むスキル：開発")
    assert rc == 2 and "種別" in err, err


def test_b13e_decorated_and_backtick_lines_pass():
    """最後の確かめの指摘7③：行頭の - * ** とバッククォートで囲んだ行、半角・全角のコロンも読む"""
    pr = "\n".join(["`タスク：T101`", "`種別：作業`", "`type：開発`", "`読むスキル：開発`", f"`作業場所：{WORK}`"])
    assert maker(pr)[0] == 0
    pr = "\n".join(["- タスク:T101", "* 種別: 作業", "**type**：開発", "- **読むスキル**：開発", f"作業場所：{WORK}"])
    assert maker(pr)[0] == 0
    assert maker(pr.replace("開発\n- **読むスキル**：開発", "開発\n- **読むスキル**：データ集計"))[0] == 2  # 飾っても欄と照らす


def test_b14_outside_owner_folder_passes():
    """本人のフォルダの外（タスクの欄が無い所）では見ない"""
    rc, _ = call("ai-bunshin:maker", "種別なし", root=OUTSIDE)
    assert rc == 0


# ---- b15 結果の置き場（5章） ----
def test_b15_checker_needs_place_line():
    """10章：結果の置き場の行を書き忘れる → ③で止める"""
    rc, err = checker(prompt(kind="確かめ", place=None))
    assert rc == 2 and "結果の置き場" in err


def test_b16_place_none_passes_and_is_not_recorded():
    before = len(records())
    assert checker(prompt(kind="確かめ", place="なし（返事だけ）"))[0] == 0
    assert checker(prompt(kind="確かめ", place="なし(返事だけ)"))[0] == 0
    assert len(records()) == before
    assert checker(prompt(kind="確かめ", place="なし"))[0] == 2  # 形が違う


def test_b17_relative_tilde_dotdot_stop():
    """10章：結果の置き場の形（絶対パス以外・~・..）"""
    for bad in ("確かめ結果/x", "./x", "~/x", "$HOME/x", f"{WORK}/../../03_インプット/x", f"{WORK}/確かめ結果/../../.."):
        rc, err = checker(prompt(kind="確かめ", place=bad))
        assert rc == 2, bad


def test_b18_data_dir_and_protected_places_stop():
    """10章：置けない場所（00_タスク管理/data/・protected_paths.json の先）"""
    for bad in (os.path.join(OWNER, "00_タスク管理", "data", "x"), os.path.join(OWNER, "00_タスク管理", "data"),
                os.path.join(OWNER, "00_タスク管理", "data", "checker_paths.jsonl"),
                os.path.join(OWNER, "設定", "x"), os.path.join(OWNER, ".claude", "x"), os.path.join(OWNER, "scripts", "x"),
                os.path.join(OWNER, "03_インプット", "x"), os.path.join(OWNER, "CLAUDE.md")):
        rc, err = checker(prompt(kind="確かめ", place=bad))
        assert rc == 2, bad


def test_b19_parent_of_protected_place_stops():
    """置き場が置けない場所の親（00_タスク管理・本人のフォルダそのもの）だと、その下の data に書けてしまうので止める"""
    assert checker(prompt(kind="確かめ", place=os.path.join(OWNER, "00_タスク管理")))[0] == 2
    assert checker(prompt(kind="確かめ", place=OWNER))[0] == 2


def test_b20_work_place_itself_stops_but_file_inside_passes():
    """10章：作業場所そのものは置けない。作業場所の中のサブフォルダ・ファイルは置ける"""
    rc, err = checker(prompt(kind="確かめ", place=WORK))
    assert rc == 2 and "作業場所" in err, err
    assert checker(prompt(kind="確かめ", place=os.path.dirname(WORK)))[0] == 2  # 親も不可
    f = os.path.join(WORK, "20261208_確かめ結果.md")
    assert checker(prompt(kind="確かめ", place=f))[0] == 0
    assert checker(prompt(kind="確かめ", place=OKIBA))[0] == 0


def test_b21_passing_place_is_recorded():
    """通ったら checker_paths.jsonl に1行（時刻・パス・指示書の頭の1行）"""
    n = len(records())
    f = os.path.join(WORK, "記録の確かめ.md")
    t0 = time.time()
    assert checker(prompt(kind="確かめ", tid="T101", place=f))[0] == 0
    rs = records()
    assert len(rs) == n + 1
    r = rs[-1]
    assert r["path"] == f and t0 - 2 <= r["ts"] <= time.time() + 2 and r["head"].startswith("タスク：T101"), r
    assert "at" in r
    # maker は記録しない
    assert maker(prompt()) and len(records()) == n + 1


def test_b22_symlink_into_data_dir_stops_by_realpath():
    """10章：シンボリックリンクで置けない場所に入る置き場は、実体で比べて止める"""
    link = os.path.join(OWNER, "02_成果物", "近道")
    if not os.path.lexists(link):
        os.symlink(os.path.join(OWNER, "00_タスク管理", "data"), link)
    assert checker(prompt(kind="確かめ", place=os.path.join(link, "x.md")))[0] == 2


def test_b23_nfd_path_is_recorded_as_nfc():
    n = len(records())
    nfd = unicodedata.normalize("NFD", os.path.join(WORK, "がぎぐ確かめ.md"))
    assert checker(prompt(kind="確かめ", place=nfd))[0] == 0
    assert len(records()) == n + 1, "記録が増えない"
    r = records()[-1]
    assert r["path"] == unicodedata.normalize("NFC", r["path"]), r


def test_b24_outside_owner_place_only_in_work_or_tmp():
    """本人のフォルダの外は、指示書の作業場所の中か /tmp だけ"""
    assert checker(prompt(kind="確かめ", work=OUTSIDE, place=os.path.join(OUTSIDE, "r.md")))[0] == 0
    assert checker(prompt(kind="確かめ", work=OUTSIDE, place=os.path.join(OUTSIDE, "..", "x")))[0] == 2  # ..
    other = os.path.realpath(tempfile.mkdtemp(prefix="sgother_"))
    if not UNDER_SLASH_TMP:
        assert checker(prompt(kind="確かめ", work=OUTSIDE, place=os.path.join(other, "r.md")))[0] == 2
    assert checker(prompt(kind="確かめ", work=OUTSIDE, place=OUTSIDE))[0] == 2  # 作業場所そのもの
    assert checker(prompt(kind="確かめ", place="/tmp/sg_t460_r.md"))[0] == 0


def test_b25_no_work_place_line_is_treated_as_none():
    """作業場所の行が無い・なし のとき、作業場所そのものの縛りだけ働かない（ほかの縛りは同じ）"""
    pr = "タスク：T101\n種別：確かめ\n読むスキル：開発\n結果の置き場：" + os.path.join(WORK, "a.md")
    assert checker(pr)[0] == 0
    assert checker(prompt(kind="確かめ", work="なし", place=os.path.join(OWNER, "設定", "a")))[0] == 2


def test_b25b_place_with_trailing_text_or_two_paths_stops():
    """部下D 指摘6①：置き場の後ろに文字（補足・2つ目のパス）があると、そのまま1つのパスとして記録しない"""
    f = os.path.join(WORK, "a.md")
    n = len(records())
    for bad in (f + " （確かめの結果）", f + " " + os.path.join(WORK, "b.md"), f + "\t補足"):
        rc, err = checker(prompt(kind="確かめ", place=bad))
        assert rc == 2 and "パス1つ" in err, (bad, rc, err)
    assert len(records()) == n


def test_b25c_trailing_star_is_not_a_blanket_permission():
    """部下D 指摘6②：末尾の * を外して 02_成果物/* が全体の許可にならない。太字の ** だけは外す"""
    n = len(records())
    assert checker(prompt(kind="確かめ", place=os.path.join(OWNER, "02_成果物", "*")))[0] == 2
    assert checker(prompt(kind="確かめ", place=os.path.join(WORK, "*")))[0] == 2
    assert checker(prompt(kind="確かめ", place=os.path.join(WORK, "a", "*", "b.md")))[0] == 2  # 深い所の *
    assert checker(prompt(kind="確かめ", place=os.path.join(WORK, "a", "?", "b.md")))[0] == 2
    assert len(records()) == n
    ok = os.path.join(WORK, "太字の確かめ.md")
    assert checker("**種別：確かめ**\n" + prompt(kind=None, place=None) + "\n**結果の置き場：" + ok + "**")[0] == 0
    assert records()[-1]["path"] == ok


def test_b25d_top_level_folder_itself_stops():
    """部下D 指摘6③：本人のフォルダの直下のフォルダそのもの（深さ1）は置けない。その下は置ける"""
    for bad in (os.path.join(OWNER, "02_成果物"), os.path.join(OWNER, "確かめ結果"), os.path.join(OWNER, "結果.md")):
        rc, err = checker(prompt(kind="確かめ", place=bad))
        assert rc == 2 and "直下" in err, (bad, rc, err)
    assert checker(prompt(kind="確かめ", place=os.path.join(OWNER, "02_成果物", "確かめ")))[0] == 0


def test_b25e_git_in_place_stops():
    """部下D 指摘6④：作業場所の .git/hooks の中を置き場にできない"""
    for bad in (os.path.join(WORK, ".git", "hooks"), os.path.join(WORK, ".git"), os.path.join(WORK, "x.git", "a")):
        rc, err = checker(prompt(kind="確かめ", place=bad))
        assert rc == 2 and ".git" in err, (bad, rc, err)


def test_b03b_two_kind_lines_stop():
    """部下D 指摘6⑤：「種別：」の行が2つ以上なら、先の1つを使わず止める"""
    for fn in (maker, checker):
        pr = "種別：調べもの\n" + prompt(kind="作業", place="なし（返事だけ）")
        rc, err = fn(pr)
        assert rc == 2 and "2つ以上" in err, (rc, err)


def test_b26_maker_is_not_asked_for_place():
    assert maker(prompt(place=None))[0] == 0


def test_b27_hook_failure_does_not_block():
    """この hook が壊れても部下は止めない（終了コード2にしない）"""
    env = {**os.environ, "HOME": TEST_HOME, "CLAUDE_PROJECT_DIR": OWNER}
    p = subprocess.run([sys.executable, SG], input="これはJSONではない", capture_output=True, text=True, cwd=OWNER, env=env)
    assert p.returncode != 2


# ---- ⑤ SubagentStop は見ない（警告が指揮官に届かなかったため外した） ----
def test_b30_subagent_stop_is_ignored():
    """SubagentStop が入ってきても何も出さない・止めない"""
    for at in ("ai-bunshin:maker", "ai-bunshin:checker", "maker", "checker"):
        rc, out = stop_hook(at, "作りました。読んだスキルは書いていません。")
        assert rc == 0 and out.strip() == "", (at, out)


def test_b31_hooks_json_has_no_subagent_stop():
    hooks = json.load(open(os.path.join(HERE, "..", "hooks", "hooks.json"), encoding="utf-8"))["hooks"]
    assert "SubagentStop" not in hooks
    agent = [g for g in hooks["PreToolUse"] if g.get("matcher") == "Agent"]
    assert len(agent) == 1 and "skill_guard.py" in agent[0]["hooks"][0]["command"]


TESTS = [(k, v) for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]

if __name__ == "__main__":
    fail = 0
    for name, fn in TESTS:
        try:
            fn()
            print("  ok  ", name)
        except AssertionError as e:
            fail += 1
            print("  FAIL", name, repr(e)[:300])
    print(f"失敗 {fail} 件 / {len(TESTS)} 件")
    sys.exit(1 if fail else 0)
