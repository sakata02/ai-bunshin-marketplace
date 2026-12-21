#!/usr/bin/env python3
"""指揮官が会話で tasks.json にタスクを足したのに /ai-bunshin:intake を読んでいないとき、注意を1回だけ出す hook（T529 設計 v2）。

止めない（permissionDecision は出さない。終了コードはいつも 0）。出すのは additionalContext の1〜2文だけ。

入口は2つ（hooks.json）。
- SessionStart（`--session`）：会話の始め（/clear・まとめのあとも）に、tasks.json の ID の集合を session ごとに控える。
  控えが既にあれば（resume・compact）上書きしない。
- PostToolUse（引数なし。matcher Bash|Write|Edit|MultiEdit）：その呼び出しが tasks.json を触ったときだけ判定する。
    Write・Edit・MultiEdit は tool_input.file_path が tasks.json、Bash は command に tasks.json の文字があるか、
    tasks.json の mtime が控えより新しいとき。判定のあとは控えの ID 集合と mtime を今の値に直す。
    増えた ID があり、同じ session でまだ注意しておらず、transcript に intake を呼んだ跡が無いときだけ、注意を出す（1 session 1回）。
  PostToolUse では控えを作らない（控えが無ければ黙る）。

黙る場合（出力も書き込みも無し）：自動実行（環境変数 AI_BUNSHIN_AUTO_RUN が空でない）／壊れた入力／部下の呼び出し（入力に agent_id）／
session_id が英数字とハイフン以外／本人のフォルダが見つからない／tasks.json が読めない・壊れている／transcript が読めない・時間切れ。

控えの置き場：00_タスク管理/data/skill_nudge.json（session ごとの辞書。新しい順に20件だけ残す）。一時ファイルに書いて rename する。

「呼んだか」の見方（transcript の JSONL を1行ずつ JSON として読む）：
  type が assistant の message.content の tool_use（name が Skill、input.skill が ai-bunshin:intake）
  か、type が user で message.content が文字列の `<command-name>/ai-bunshin:intake</command-name>`。
  api-request-blob・tool_result・isSidechain の行は見ない。見つけたら控えに「呼んだ」と書き、次からは読まない。
"""
import json
import os
import re
import sys
import time
from pathlib import Path

SKILL = "ai-bunshin:intake"
KEEP = 20
DEADLINE_SEC = 8.0
SID_RE = re.compile(r"^[A-Za-z0-9-]+$")
TOUCH_TOOLS = ("Write", "Edit", "MultiEdit")
CMD_RE = re.compile(r"<command-name>/?" + re.escape(SKILL) + r"</command-name>")
REL = ("00_タスク管理", "data")
TASKS = "tasks.json"
STATE = "skill_nudge.json"


def find_root(payload):
    """update_dashboard.py・skill_guard.py の find_root と同じやり方"""
    if os.environ.get("AI_BUNSHIN_HOME"):
        d = Path(os.environ["AI_BUNSHIN_HOME"]).resolve()
        return d if (d.joinpath(*REL) / TASKS).exists() else None
    cands = [os.environ.get("CLAUDE_PROJECT_DIR"), payload.get("cwd"), os.getcwd()]
    for c in cands:
        if not c or not isinstance(c, str):
            continue
        try:
            d = Path(c).resolve()
        except (OSError, ValueError):
            continue
        for x in [d, *d.parents]:
            if (x.joinpath(*REL) / TASKS).exists():
                return x
    return None


def read_ids(tasks_path):
    """tasks.json の ID の一覧。読めない・形が違うときは None"""
    with open(tasks_path, encoding="utf-8") as f:
        d = json.load(f)
    tasks = d.get("tasks") if isinstance(d, dict) else None
    if not isinstance(tasks, list):
        return None
    return sorted({t["id"] for t in tasks if isinstance(t, dict) and isinstance(t.get("id"), str)})


def load_state(path):
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        if isinstance(d, dict) and isinstance(d.get("sessions"), dict):
            return d
    except FileNotFoundError:
        pass
    except Exception:
        return None  # 壊れていたら触らない（黙る）
    return {"sessions": {}}


def save_state(path, state):
    sessions = state["sessions"]
    if len(sessions) > KEEP:
        newest = sorted(sessions.items(), key=lambda kv: kv[1].get("t", 0), reverse=True)[:KEEP]
        state["sessions"] = dict(newest)
    tmp = f"{path}.tmp{os.getpid()}"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def called_intake(transcript_path, deadline):
    """transcript に intake を呼んだ跡があるか。True／False。読めない・時間切れは None（黙る）"""
    if not transcript_path or not isinstance(transcript_path, str):
        return None
    try:
        f = open(transcript_path, encoding="utf-8", errors="replace")
    except OSError:
        return None
    found = False
    with f:
        for i, line in enumerate(f):
            if i % 500 == 0 and time.monotonic() > deadline:
                return None
            if "Skill" not in line and "command-name" not in line:
                continue
            if SKILL not in line:
                continue
            try:
                o = json.loads(line)
            except ValueError:
                continue
            if not isinstance(o, dict) or o.get("isSidechain"):
                continue
            msg = o.get("message")
            if not isinstance(msg, dict):
                continue
            content = msg.get("content")
            if o.get("type") == "assistant" and isinstance(content, list):
                for c in content:
                    if (isinstance(c, dict) and c.get("type") == "tool_use" and c.get("name") == "Skill"
                            and isinstance(c.get("input"), dict) and c["input"].get("skill") == SKILL):
                        found = True
            elif o.get("type") == "user" and isinstance(content, str) and CMD_RE.search(content):
                found = True
            if found:
                return True
    return False


def touches_tasks(payload, state_entry, tasks_path):
    tool = payload.get("tool_name")
    ti = payload.get("tool_input")
    if not isinstance(ti, dict):
        return False
    if tool in TOUCH_TOOLS:
        fp = ti.get("file_path")
        return isinstance(fp, str) and os.path.basename(fp) == TASKS
    if tool == "Bash":
        cmd = ti.get("command")
        if isinstance(cmd, str) and TASKS in cmd:
            return True
        try:
            return tasks_path.stat().st_mtime > float(state_entry.get("mtime", 0))
        except (OSError, ValueError, TypeError):
            return False
    return False


def nudge_text(new_ids):
    shown = "・".join(new_ids[:3]) + (f" ほか{len(new_ids) - 3}件" if len(new_ids) > 3 else "")
    return (f"タスクが増えました（{shown}。この会話が足したとは限りません）。登録は /ai-bunshin:intake の手順なので、"
            f"まだなら Skill で {SKILL} を読んでください（止めはしません）。")


def run_session(payload):
    root = find_root(payload)
    sid = payload.get("session_id")
    if root is None or not isinstance(sid, str) or not SID_RE.match(sid):
        return
    data = root.joinpath(*REL)
    ids = read_ids(data / TASKS)
    state = load_state(data / STATE)
    if ids is None or state is None or sid in state["sessions"]:
        return
    state["sessions"][sid] = {"ids": ids, "mtime": (data / TASKS).stat().st_mtime, "t": time.time(),
                              "called": {}, "warned": {}}
    save_state(data / STATE, state)


def run_post(payload):
    sid = payload.get("session_id")
    if payload.get("agent_id") or not isinstance(sid, str) or not SID_RE.match(sid):
        return None
    if payload.get("tool_name") not in ("Bash",) + TOUCH_TOOLS:
        return None
    root = find_root(payload)
    if root is None:
        return None
    data = root.joinpath(*REL)
    state = load_state(data / STATE)
    entry = state["sessions"].get(sid) if state else None
    if not isinstance(entry, dict):
        return None  # 控えが無ければ黙る（PostToolUse では控えを作らない）
    tasks_path = data / TASKS
    if not touches_tasks(payload, entry, tasks_path):
        return None
    ids = read_ids(tasks_path)
    if ids is None:
        return None
    mtime = tasks_path.stat().st_mtime
    new = sorted(set(ids) - set(entry.get("ids", [])))
    out = None
    entry.setdefault("called", {})
    entry.setdefault("warned", {})
    if new and not entry["warned"].get("intake") and not entry["called"].get("intake"):
        res = called_intake(payload.get("transcript_path"), time.monotonic() + DEADLINE_SEC)
        if res is True:
            entry["called"]["intake"] = True
        elif res is False:
            entry["warned"]["intake"] = True
            out = nudge_text(new)
    entry["ids"], entry["mtime"], entry["t"] = ids, mtime, time.time()
    save_state(data / STATE, state)
    return out


def main():
    if os.environ.get("AI_BUNSHIN_AUTO_RUN"):
        return
    raw = sys.stdin.read()
    payload = json.loads(raw)
    if not isinstance(payload, dict):
        return
    if "--session" in sys.argv[1:]:
        run_session(payload)
        return
    text = run_post(payload)
    if text:
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": text}},
                         ensure_ascii=False))


if __name__ == "__main__":
    try:
        main()
    except BaseException:  # 壊れても何も止めない
        pass
    sys.exit(0)
