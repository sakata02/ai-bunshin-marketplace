"""指揮官への注意の hook（scripts/skill_nudge.py。T529 設計 v2）のテスト。
pytest でも、このファイルを直接（python3 tests/test_skill_nudge.py）でも動く。失敗があれば終了コード1。

本人のフォルダは一時フォルダに作る（AI_BUNSHIN_HOME で指す。本物の tasks.json・skill_nudge.json は触らない）。
実行する自分の環境に AI_BUNSHIN_AUTO_RUN があっても、環境から外して動かす（自動実行のテストだけ入れる）。
"""
import json
import os
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN = os.path.abspath(os.path.join(HERE, ".."))
SN = os.path.join(PLUGIN, "scripts", "skill_nudge.py")
SG = os.path.join(PLUGIN, "scripts", "skill_guard.py")
NG = os.path.join(PLUGIN, "scripts", "ng_guard.py")

SID = "11111111-2222-3333-4444-555555555555"


def make_home(ids=("T001", "T002")):
    home = os.path.realpath(tempfile.mkdtemp(prefix="snhome_"))
    os.makedirs(os.path.join(home, "00_タスク管理", "data"))
    write_tasks(home, ids)
    return home


def tasks_path(home):
    return os.path.join(home, "00_タスク管理", "data", "tasks.json")


def state_path(home):
    return os.path.join(home, "00_タスク管理", "data", "skill_nudge.json")


def write_tasks(home, ids, bump=True):
    p = tasks_path(home)
    before = os.stat(p).st_mtime if os.path.exists(p) else 0
    with open(p, "w", encoding="utf-8") as f:
        json.dump({"schema_version": 1, "tasks": [{"id": i, "title": "x"} for i in ids]}, f, ensure_ascii=False)
    if bump:  # mtime の粒度に頼らず、確実に新しくする
        os.utime(p, (before + 5, before + 5) if before else None)


def run(args, payload, home, env_extra=None, raw=None):
    env = {k: v for k, v in os.environ.items() if k not in ("AI_BUNSHIN_AUTO_RUN", "AI_BUNSHIN_HOME", "CLAUDE_PROJECT_DIR")}
    env["AI_BUNSHIN_HOME"] = home
    env["PYTHONUTF8"] = "1"
    env.update(env_extra or {})
    data = raw if raw is not None else json.dumps(payload, ensure_ascii=False)
    r = subprocess.run([sys.executable, SN] + args, input=data.encode("utf-8"), capture_output=True, env=env, timeout=30)
    return r.returncode, r.stdout.decode("utf-8"), r.stderr.decode("utf-8")


def session(home, sid=SID, **kw):
    return run(["--session"], {"hook_event_name": "SessionStart", "session_id": sid, **kw}, home)


def post(home, transcript, tool="Edit", sid=SID, tool_input=None, **kw):
    if tool_input is None:
        tool_input = {"file_path": tasks_path(home)} if tool != "Bash" else {"command": "python3 add_task.py tasks.json"}
    return run([], {"hook_event_name": "PostToolUse", "session_id": sid, "transcript_path": transcript,
                    "tool_name": tool, "tool_input": tool_input, **kw}, home)


def silent(res):
    rc, out, _ = res
    return rc == 0 and out.strip() == ""


def nudged(res):
    rc, out, _ = res
    if rc != 0 or not out.strip():
        return False
    j = json.loads(out)
    h = j["hookSpecificOutput"]
    return h["hookEventName"] == "PostToolUse" and "/ai-bunshin:intake" in h["additionalContext"] and "permissionDecision" not in h


def transcript(lines):
    p = os.path.join(tempfile.mkdtemp(prefix="sntr_"), "t.jsonl")
    with open(p, "w", encoding="utf-8") as f:
        for o in lines:
            f.write((o if isinstance(o, str) else json.dumps(o, ensure_ascii=False)) + "\n")
    return p


def tool_use(skill, name="Skill", sidechain=False):
    return {"type": "assistant", "isSidechain": sidechain,
            "message": {"role": "assistant", "content": [{"type": "tool_use", "id": "x", "name": name, "input": {"skill": skill}}]}}


def user_cmd(text):
    return {"type": "user", "message": {"role": "user", "content": text}}


EMPTY_T = [user_cmd("タスク追加して"), {"type": "assistant", "message": {"content": [{"type": "text", "text": "はい"}]}}]
BLOB = {"type": "api-request-blob", "body": "system-reminder ... ai-bunshin:intake ... Skill ... <command-name>/ai-bunshin:intake</command-name>"}
TOOL_RESULT = {"type": "user", "message": {"role": "user", "content": [
    {"type": "tool_result", "tool_use_id": "x", "content": "<command-name>/ai-bunshin:intake</command-name> Skill ai-bunshin:intake"}]}}


def started(ids=("T001", "T002")):
    home = make_home(ids)
    assert silent(session(home))
    return home


# ---- 1. 新しい ID あり／なし ----
def test_n01_new_id_nudges_once_with_context():
    home = started()
    write_tasks(home, ["T001", "T002", "T003"])
    res = post(home, transcript(EMPTY_T))
    assert nudged(res), res
    assert "T003" in json.loads(res[1])["hookSpecificOutput"]["additionalContext"]


def test_n02_no_new_id_is_silent():
    home = started()
    write_tasks(home, ["T001", "T002"])  # 触ったが増えていない
    assert silent(post(home, transcript(EMPTY_T)))


# ---- 2. intake を呼んだ／呼ばない ----
def test_n03_skill_tool_use_means_called():
    home = started()
    write_tasks(home, ["T001", "T002", "T003"])
    assert silent(post(home, transcript(EMPTY_T + [tool_use("ai-bunshin:intake")])))


def test_n04_command_name_means_called():
    home = started()
    write_tasks(home, ["T001", "T002", "T003"])
    t = transcript(EMPTY_T + [user_cmd("<command-message>x</command-message>\n<command-name>/ai-bunshin:intake</command-name>")])
    assert silent(post(home, t))


def test_n05_other_skill_does_not_count():
    home = started()
    write_tasks(home, ["T001", "T002", "T003"])
    assert nudged(post(home, transcript(EMPTY_T + [tool_use("ai-bunshin:dev"), tool_use("ai-bunshin:intake", name="Read")])))


def test_n06_blob_and_tool_result_and_sidechain_do_not_count():
    home = started()
    write_tasks(home, ["T001", "T002", "T003"])
    t = transcript(EMPTY_T + [BLOB, TOOL_RESULT, tool_use("ai-bunshin:intake", sidechain=True)])
    assert nudged(post(home, t))


def test_n07_called_is_remembered_and_transcript_not_read_again():
    home = started()
    write_tasks(home, ["T001", "T002", "T003"])
    t = transcript(EMPTY_T + [tool_use("ai-bunshin:intake")])
    assert silent(post(home, t))
    st = json.load(open(state_path(home), encoding="utf-8"))
    assert st["sessions"][SID]["called"].get("intake") is True
    write_tasks(home, ["T001", "T002", "T003", "T004"])
    assert silent(post(home, os.path.join(tempfile.mkdtemp(), "no-such.jsonl")))  # 読めなくても、呼んだ記録で黙る


# ---- 3. 同じ session の2回目は出ない ----
def test_n08_second_time_in_same_session_is_silent():
    home = started()
    t = transcript(EMPTY_T)
    write_tasks(home, ["T001", "T002", "T003"])
    assert nudged(post(home, t))
    write_tasks(home, ["T001", "T002", "T003", "T004"])
    assert silent(post(home, t))


def test_n09_other_session_gets_its_own_nudge():
    home = make_home()
    other = "99999999-aaaa-bbbb-cccc-dddddddddddd"
    assert silent(session(home)) and silent(session(home, sid=other))
    write_tasks(home, ["T001", "T002", "T003"])
    assert nudged(post(home, transcript(EMPTY_T)))
    assert nudged(post(home, transcript(EMPTY_T), sid=other))


# ---- 4. 自動実行 ----
def test_n10_auto_run_is_silent_and_writes_nothing():
    home = make_home()
    rc = run(["--session"], {"session_id": SID}, home, env_extra={"AI_BUNSHIN_AUTO_RUN": "20261218-0900"})
    assert silent(rc) and not os.path.exists(state_path(home))
    assert silent(session(home))
    write_tasks(home, ["T001", "T002", "T003"])
    before = open(state_path(home), encoding="utf-8").read()
    res = run([], {"session_id": SID, "transcript_path": transcript(EMPTY_T), "tool_name": "Edit",
                   "tool_input": {"file_path": tasks_path(home)}}, home, env_extra={"AI_BUNSHIN_AUTO_RUN": "20261218-0900"})
    assert silent(res) and open(state_path(home), encoding="utf-8").read() == before


# ---- 5. 壊れても黙る（出力空・終了コード0） ----
def test_n11_broken_inputs_are_silent():
    home = started()
    write_tasks(home, ["T001", "T002", "T003"])
    for raw in ("", "not json", "[1,2]", "null", '{"tool_name": 5}', "{}"):
        assert silent(run([], None, home, raw=raw)), raw
        assert silent(run(["--session"], None, home, raw=raw)), raw


def test_n12_broken_tasks_json_is_silent_and_state_kept():
    home = started()
    before = open(state_path(home), encoding="utf-8").read()
    with open(tasks_path(home), "w", encoding="utf-8") as f:
        f.write('{"tasks": [{"id": "T00')
    assert silent(post(home, transcript(EMPTY_T)))
    assert open(state_path(home), encoding="utf-8").read() == before
    with open(tasks_path(home), "w", encoding="utf-8") as f:
        f.write('{"tasks": "x"}')
    assert silent(post(home, transcript(EMPTY_T)))


def test_n13_transcript_missing_or_unreadable_is_silent():
    home = started()
    write_tasks(home, ["T001", "T002", "T003"])
    assert silent(post(home, os.path.join(tempfile.mkdtemp(), "none.jsonl")))
    # 黙ったときは「出した」にしない：次に読めるときは出る
    write_tasks(home, ["T001", "T002", "T003", "T004"])
    assert nudged(post(home, transcript(EMPTY_T)))


def test_n14_broken_state_file_is_silent():
    home = started()
    with open(state_path(home), "w", encoding="utf-8") as f:
        f.write("{broken")
    write_tasks(home, ["T001", "T002", "T003"])
    assert silent(post(home, transcript(EMPTY_T)))
    assert silent(session(home, sid="22222222-0000-0000-0000-000000000000"))
    assert open(state_path(home), encoding="utf-8").read() == "{broken"


def test_n15_no_owner_folder_is_silent():
    empty = os.path.realpath(tempfile.mkdtemp(prefix="snnone_"))
    assert silent(run([], {"session_id": SID, "tool_name": "Edit", "tool_input": {"file_path": "/x/tasks.json"}, "cwd": empty}, empty))


# ---- 6. tasks.json を触らない呼び出しでは判定しない ----
def test_n16_edit_of_other_file_does_not_judge():
    home = started()
    write_tasks(home, ["T001", "T002", "T003"])  # 別の書き手が足した
    before = open(state_path(home), encoding="utf-8").read()
    res = post(home, transcript(EMPTY_T), tool_input={"file_path": os.path.join(home, "memo.md")})
    assert silent(res) and open(state_path(home), encoding="utf-8").read() == before


def test_n17_bash_without_tasks_json_judges_only_when_mtime_changed():
    home = started()
    t = transcript(EMPTY_T)
    ti = {"command": "ls -la"}
    before = open(state_path(home), encoding="utf-8").read()
    assert silent(post(home, t, tool="Bash", tool_input=ti))
    assert open(state_path(home), encoding="utf-8").read() == before  # mtime が同じ：読まず、書かない
    write_tasks(home, ["T001", "T002", "T003"])  # mtime が新しい
    assert nudged(post(home, t, tool="Bash", tool_input=ti))


def test_n18_bash_with_tasks_json_and_multiedit_judge():
    home = started()
    write_tasks(home, ["T001", "T002", "T003"], bump=False)
    assert nudged(post(home, transcript(EMPTY_T), tool="Bash", tool_input={"command": "cat tasks.json | head"}))
    home2 = started()
    write_tasks(home2, ["T001", "T002", "T003"])
    assert nudged(post(home2, transcript(EMPTY_T), tool="MultiEdit"))


def test_n19_other_tools_are_ignored():
    home = started()
    write_tasks(home, ["T001", "T002", "T003"])
    assert silent(post(home, transcript(EMPTY_T), tool="Read"))


def test_n20_update_after_judging_absorbs_others_additions():
    home = started()
    t = transcript(EMPTY_T + [tool_use("ai-bunshin:intake")])
    write_tasks(home, ["T001", "T002", "T003"])
    assert silent(post(home, t))
    st = json.load(open(state_path(home), encoding="utf-8"))
    assert st["sessions"][SID]["ids"] == ["T001", "T002", "T003"]


# ---- 7. 控えのこと ----
def test_n21_bad_session_id_is_silent_and_writes_nothing():
    home = make_home()
    for sid in ("../evil", "a/b", "a b", "", "x;y", "日本語"):
        assert silent(session(home, sid=sid)), sid
    assert not os.path.exists(state_path(home))
    assert silent(session(home))
    write_tasks(home, ["T001", "T002", "T003"])
    assert silent(post(home, transcript(EMPTY_T), sid="../evil"))


def test_n22_no_state_for_session_means_silent_and_post_does_not_create_it():
    home = make_home()  # SessionStart を通していない
    write_tasks(home, ["T001", "T002", "T003"])
    assert silent(post(home, transcript(EMPTY_T)))
    assert not os.path.exists(state_path(home))


def test_n23_session_start_does_not_overwrite_existing_state():
    home = started()
    write_tasks(home, ["T001", "T002", "T003"])
    assert nudged(post(home, transcript(EMPTY_T)))
    assert silent(session(home))  # resume・compact
    st = json.load(open(state_path(home), encoding="utf-8"))
    assert st["sessions"][SID]["warned"].get("intake") is True


def test_n24_only_newest_20_sessions_are_kept():
    home = make_home()
    for i in range(25):
        assert silent(session(home, sid=f"s{i:02d}"))
        time.sleep(0.002)
    st = json.load(open(state_path(home), encoding="utf-8"))
    assert len(st["sessions"]) == 20 and "s24" in st["sessions"] and "s00" not in st["sessions"]


def test_n25_agent_id_is_silent():
    home = started()
    write_tasks(home, ["T001", "T002", "T003"])
    assert silent(post(home, transcript(EMPTY_T), agent_id="agent-abc"))


def test_n26_message_is_short_and_never_blocks():
    home = started()
    write_tasks(home, ["T001", "T002", "T003", "T004", "T005", "T006"])
    rc, out, _ = post(home, transcript(EMPTY_T))
    h = json.loads(out)["hookSpecificOutput"]
    assert rc == 0 and set(h) == {"hookEventName", "additionalContext"}
    import re
    body = re.sub(r"（[^）]*）", "", h["additionalContext"])  # かっこの中の「。」は数えない
    assert len(h["additionalContext"]) < 200 and body.count("。") <= 2, h["additionalContext"]


# ---- 守りの確認（既存の見張りと hooks.json） ----
def test_n27_guards_untouched_by_this_change():
    """T529 の差分に skill_guard.py・ng_guard.py が入っていない（ブランチを切った時の 76d6bf0 と比べる。この版の後の別タスクで直すときは、その分の基準を更新する）"""
    base = "76d6bf0"
    if subprocess.run(["git", "-C", PLUGIN, "cat-file", "-e", base], capture_output=True).returncode != 0:
        return  # 控えの外で動かしているとき（基準のコミットが無い）は比べられない
    r = subprocess.run(["git", "-C", PLUGIN, "diff", "--stat", base, "--", "scripts/skill_guard.py", "scripts/ng_guard.py"],
                       capture_output=True, text=True)
    assert r.returncode == 0 and r.stdout.strip() == "", r.stdout + r.stderr


def test_n28_hooks_json_has_the_two_entries_and_agent_group_unchanged():
    hooks = json.load(open(os.path.join(PLUGIN, "hooks", "hooks.json"), encoding="utf-8"))["hooks"]
    post_g = [g for g in hooks["PostToolUse"] if "skill_nudge.py" in g["hooks"][0]["command"]]
    assert len(post_g) == 1 and post_g[0]["matcher"] == "Bash|Write|Edit|MultiEdit"
    assert post_g[0]["hooks"][0]["command"].endswith('skill_nudge.py"')
    assert hooks["PostToolUse"][0]["hooks"][0]["command"].endswith("update_dashboard.py\" --hook")  # 今の hook が先
    ss = [h["command"] for g in hooks["SessionStart"] for h in g["hooks"] if "skill_nudge.py" in h["command"]]
    assert len(ss) == 1 and ss[0].endswith('skill_nudge.py" --session')
    agent = [g for g in hooks["PreToolUse"] if g.get("matcher") == "Agent"]
    assert len(agent) == 1 and len(agent[0]["hooks"]) == 1 and "skill_guard.py" in agent[0]["hooks"][0]["command"]
    for g in post_g:
        assert all(h["command"].startswith('bash "${CLAUDE_PLUGIN_ROOT}/scripts/run_py.sh"') for h in g["hooks"])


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
        except Exception as e:  # noqa
            fail += 1
            print("  ERROR", name, repr(e)[:300])
    print(f"失敗 {fail} 件 / {len(TESTS)} 件")
    sys.exit(1 if fail else 0)
