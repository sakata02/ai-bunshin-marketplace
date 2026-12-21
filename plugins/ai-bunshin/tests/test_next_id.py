"""タスクの番号を出す口 `update_dashboard.py --next-id [N]` と、重なりの文・hook の知らせ・自動の段の通知のテスト（T421・T447）。
- 台帳（.id_ledger.jsonl）：無い／tasks.json より大きい・小さい／読めない行・最後の行が途中で切れた／999 を超える
- 個数：`--next-id 3`・値なし・範囲外。`--next-id` を付けない実行は台帳を触らない（作りもしない）
- validate を通さない（重なっている tasks.json でも番号が出る）／JSON として読めなければ出さない（終了コード 1）
- ロック（OS の排他ロック）：持ち主を強制終了したら次がすぐ取れる／持ったまま約10秒で終了コード 1・案内に PID・
  取れなかった実行が PID のファイルを書き換えない・ロックのファイルは空のまま／fd を子に渡さない／
  2つのプロセスで 50 回ずつ→100 個が全部違う／エラーでもロックを外す／PID の書き直しの失敗は無視する
- Windows の外し方（先頭に戻って LK_UNLCK してから閉じる）は、作り物の msvcrt で呼び順だけ確かめる（Windows の実機では動かしていない）
- 重なりの文（2件の題名・status・assignee・案内）／hook の知らせ（台帳より大きい番号で1行・止めない）
- daily_cycle.sh：「ID が重複」がログにあるときだけ通知の文が変わる
実行：python3 tests/test_next_id.py（失敗があれば終了コード1）。本物の本人のフォルダは使わず、一時フォルダ（AI_BUNSHIN_HOME）だけで動く"""
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.abspath(os.path.join(HERE, "..", "scripts"))
SCRIPT = os.path.join(SCRIPTS, "update_dashboard.py")
CYCLE = os.path.join(SCRIPTS, "auto", "daily_cycle.sh")

_TMP = tempfile.TemporaryDirectory(prefix="nextid_")   # 終わりに自動で消える（試験の中だけ）
BASE = os.path.realpath(_TMP.name)
FAKE_HOME = os.path.join(BASE, "fakehome")
os.makedirs(FAKE_HOME)

_n = [0]


def make_home(tasks=None, raw=None):
    """本人のフォルダ（一時）。tasks は tasks.json の tasks。raw があればそのまま書く（壊れた JSON の試験用）"""
    _n[0] += 1
    home = os.path.join(BASE, f"h{_n[0]}")
    os.makedirs(os.path.join(home, "設定"))
    os.makedirs(os.path.join(home, "00_タスク管理", "data"))
    with open(os.path.join(home, "設定", "config.json"), "w", encoding="utf-8") as f:
        json.dump({"owner": "テスト", "owner_call": "テストさん", "ai_name": "テストAI", "departments": ["総務"]}, f, ensure_ascii=False)
    with open(os.path.join(home, "00_タスク管理", "data", "tasks.json"), "w", encoding="utf-8") as f:
        if raw is not None:
            f.write(raw)
        else:
            json.dump({"project": {"name": "テスト", "daily_capacity_default": 1.0, "holidays": []}, "daily_sprints": [], "sprints": [],
                       "tasks": tasks if tasks is not None else [T("T005")]}, f, ensure_ascii=False)
    return home


def T(id, **kw):
    t = {"id": id, "title": f"タスク{id}", "status": "ToDo", "assignee": "dev-a", "priority": 1, "depends_on": [], "department": "総務"}
    t.update(kw)
    return t


def ddir(home):
    return os.path.join(home, "00_タスク管理", "data")


def ledger_path(home):
    return os.path.join(ddir(home), ".id_ledger.jsonl")


def ledger_ids(home):
    p = ledger_path(home)
    if not os.path.exists(p):
        return None
    out = []
    for line in open(p, encoding="utf-8").read().splitlines():
        try:
            out.append(json.loads(line)["id"])
        except ValueError:
            pass
    return out


def env_for(home, **extra):
    env = {k: v for k, v in os.environ.items() if k not in ("CLAUDE_PROJECT_DIR", "AI_BUNSHIN_AUTO_RUN")}
    env["AI_BUNSHIN_HOME"] = home
    env["HOME"] = FAKE_HOME
    env.update(extra)
    return env


def run_cli(home, *args, stdin=None, **extra):
    return subprocess.run([sys.executable, SCRIPT, *args], capture_output=True, text=True, cwd=home, env=env_for(home, **extra), input=stdin)


# 外のプロセスにロックを持たせる道具（update_dashboard.py の関数をそのまま使う）
HOLDER = r'''
import os, sys, time, subprocess
sys.path.insert(0, {scripts!r})
import update_dashboard as u
base = u.TASKS_JSON.parent
fd = u._id_lock_acquire(base / u.ID_LOCK_NAME)
assert fd is not None
u._id_pid_write(base / u.ID_PID_NAME)
mode = sys.argv[1]
print("LOCKED", flush=True)
if mode == "hold":
    time.sleep(120)
elif mode == "release_after":
    time.sleep(float(sys.argv[2]))
    u._id_lock_release(fd)
elif mode == "spawn_then_die":
    g = subprocess.Popen(["sleep", "60"], close_fds=False)   # 子に渡る fd だけが残るように、閉じない設定で子を作る
    print("GRANDCHILD", g.pid, flush=True)
    os._exit(0)
'''.format(scripts=SCRIPTS)


def start_holder(home, mode, *args):
    p = subprocess.Popen([sys.executable, "-c", HOLDER, mode, *args], stdout=subprocess.PIPE, text=True, env=env_for(home))
    line = p.stdout.readline().strip()
    assert line == "LOCKED", f"ロックを持つ子が始まらなかった: {line!r}"
    return p


def stop(p):
    """試験の中で作った子だけを止める"""
    try:
        p.kill()
    except OSError:
        pass
    p.wait()
    if p.stdout:
        p.stdout.close()


fails = 0
names = []


def case(fn):
    names.append(fn)
    return fn


def run_all():
    global fails
    for fn in names:
        try:
            fn()
            print(f"  ok   {fn.__name__}")
        except AssertionError as e:
            fails += 1
            print(f"  FAIL {fn.__name__}: {e}")
        except Exception as e:  # noqa: BLE001
            fails += 1
            print(f"  FAIL {fn.__name__}: 例外 {type(e).__name__}: {e}")


def eq(got, want, label=""):
    assert got == want, f"{label} が違う：期待 {want!r} ／ 実際 {got!r}"


# ---------- 番号の決め方（5-1 の手順3〜6・③a〜③e） ----------

@case
def no_ledger_starts_from_tasks_max_and_creates_it():
    home = make_home([T("T005"), T("T012")])
    r = run_cli(home, "--next-id")
    eq((r.returncode, r.stdout), (0, "T013\n"), "終了コードと出力")
    eq(ledger_ids(home), ["T013"], "台帳ができて1行")
    row = json.loads(open(ledger_path(home), encoding="utf-8").read().splitlines()[0])
    eq(sorted(row), ["at", "by", "id"], "台帳の1行の項目")
    eq(row["by"], "chat", "by（自動実行でない）")
    assert len(row["at"]) == 16 and row["at"][10] == " ", f"at の形: {row['at']}"


@case
def auto_run_env_marks_by_auto():
    home = make_home()
    r = run_cli(home, "--next-id", AI_BUNSHIN_AUTO_RUN="x")
    eq(r.returncode, 0, "終了コード")
    eq(json.loads(open(ledger_path(home), encoding="utf-8").read())["by"], "auto", "by")


@case
def ledger_bigger_or_smaller_than_tasks_uses_the_larger():
    home = make_home([T("T005")])
    open(ledger_path(home), "w", encoding="utf-8").write('{"id": "T020", "at": "x", "by": "chat"}\n')
    eq(run_cli(home, "--next-id").stdout, "T021\n", "台帳が大きい")
    home = make_home([T("T005"), T("T030")])
    open(ledger_path(home), "w", encoding="utf-8").write('{"id": "T020", "at": "x", "by": "chat"}\n')
    eq(run_cli(home, "--next-id").stdout, "T031\n", "台帳が小さい")


@case
def unreadable_ledger_lines_are_skipped_with_a_count():
    home = make_home([T("T005")])
    junk = '{"id": "T010", "at": "x", "by": "chat"}\nこわれた行\n{"id": "T0\n[1, 2]\n{"id": 7}\n{"id": "T015", "at": "x", "by": "chat"}\n'
    open(ledger_path(home), "w", encoding="utf-8").write(junk)
    r = run_cli(home, "--next-id")
    eq((r.returncode, r.stdout), (0, "T016\n"), "読めた行の最大の次")
    assert "読めない行が 4 行" in r.stderr, f"案内に件数が出ていない: {r.stderr!r}"
    assert open(ledger_path(home), encoding="utf-8").read().startswith(junk), "台帳の元の中身を書き換えた"


@case
def truncated_last_line_gets_a_newline_before_the_next_append():
    home = make_home([T("T005")])
    open(ledger_path(home), "w", encoding="utf-8").write('{"id": "T010", "at": "x", "by": "chat"}\n{"id": "T01')   # 改行なしで切れた
    r = run_cli(home, "--next-id", "2")
    eq((r.returncode, r.stdout), (0, "T011\nT012\n"), "切れた行は読まない。T010 の次")
    eq(ledger_ids(home), ["T010", "T011", "T012"], "切れた行にくっつかず、新しい行が読める")
    r = run_cli(home, "--next-id")
    eq(r.stdout, "T013\n", "続けてもらえる")


@case
def count_argument_and_no_argument():
    home = make_home([T("T005")])
    r = run_cli(home, "--next-id", "3")
    eq((r.returncode, r.stdout), (0, "T006\nT007\nT008\n"), "3つ")
    eq(ledger_ids(home), ["T006", "T007", "T008"], "台帳に3行")
    r = run_cli(home, "--next-id")
    eq(r.stdout, "T009\n", "値なしは1つ")
    r = run_cli(home, "--next-id", "20")
    eq(len(r.stdout.split()), 20, "20 個まで出せる")
    for bad in ("0", "21", "abc", "-1"):
        r = run_cli(home, "--next-id", bad)
        eq((r.returncode != 0, r.stdout), (True, ""), f"--next-id {bad} は番号を出さない")
    eq(len(ledger_ids(home)), 3 + 1 + 20, "範囲外では台帳が増えない")


@case
def runs_without_next_id_do_not_touch_the_ledger():
    home = make_home([T("T005")])
    r = run_cli(home, "--today", "2026-11-06", "--now", "2026-11-06 09:00")
    eq(r.returncode, 0, f"ふつうの実行 {r.stderr}")
    for n in (".id_ledger.jsonl", ".id_ledger.lock", ".id_ledger.pid"):
        assert not os.path.exists(os.path.join(ddir(home), n)), f"{n} を作った"
    run_cli(home, "--next-id")
    before = open(ledger_path(home), "rb").read(), os.stat(ledger_path(home)).st_mtime_ns
    for args in (["--today", "2026-11-06", "--now", "2026-11-06 09:00"], ["--task", "T005"], ["--plan-context", "--today", "2026-11-06"]):
        run_cli(home, *args)
    eq((open(ledger_path(home), "rb").read(), os.stat(ledger_path(home)).st_mtime_ns), before, "台帳の中身と更新時刻")


@case
def next_id_writes_nothing_but_the_ledger_lock_and_pid():
    home = make_home([T("T005")])
    tasks_before = open(os.path.join(ddir(home), "tasks.json"), "rb").read()
    run_cli(home, "--next-id", "2")
    eq(sorted(os.listdir(ddir(home))), [".id_ledger.jsonl", ".id_ledger.lock", ".id_ledger.pid", "tasks.json"], "data/ の中身")
    eq(open(os.path.join(ddir(home), "tasks.json"), "rb").read(), tasks_before, "tasks.json は書かない")
    eq(os.path.getsize(os.path.join(ddir(home), ".id_ledger.lock")), 0, "ロックのファイルは空のまま")
    assert not os.path.exists(os.path.join(home, "00_タスク管理", "タスクボード.md")), "ボードを作った"


@case
def duplicates_do_not_stop_it_and_broken_json_does():
    home = make_home([T("T005"), T("T005")])   # validate では止まる形
    assert run_cli(home, "--today", "2026-11-06").returncode != 0, "前提：重なりは検査で止まる"
    r = run_cli(home, "--next-id")
    eq((r.returncode, r.stdout), (0, "T006\n"), "重なっていても番号が出る")
    home = make_home(raw='{"tasks": [')
    r = run_cli(home, "--next-id")
    eq((r.returncode, r.stdout), (1, ""), "JSON として読めないと出さない")
    assert r.stderr.strip(), "日本語の案内が出ていない"
    eq(ledger_ids(home), None, "台帳は作らない")
    home = make_home(raw='{"tasks": {"a": 1}}')
    r = run_cli(home, "--next-id")
    eq((r.returncode, r.stdout), (1, ""), "tasks が一覧でないと出さない")


@case
def next_id_comes_before_the_config_check():
    home = make_home([T("T005")])
    open(os.path.join(home, "設定", "config.json"), "w", encoding="utf-8").write("{こわれた")   # 設定が読めない状態
    assert run_cli(home, "--today", "2026-11-06").returncode != 0, "前提：設定が壊れていると、ふつうの実行は止まる"
    r = run_cli(home, "--next-id")
    eq((r.returncode, r.stdout), (0, "T006\n"), "設定が壊れていても番号は出る（設定の検査より前）")


@case
def numbers_over_999_get_four_digits_and_keep_going():
    home = make_home([T("T998")])
    r = run_cli(home, "--next-id", "3")
    eq(r.stdout, "T999\nT1000\nT1001\n", "999 を超えたら桁が増える")
    eq(run_cli(home, "--next-id").stdout, "T1002\n", "台帳から続く")


@case
def non_task_ids_are_ignored_for_the_maximum():
    home = make_home([T("T005"), T("X900"), T("T12a"), T("T")])
    eq(run_cli(home, "--next-id").stdout, "T006\n", "T+数字だけを数える")


# ---------- ロック（5-1 の手順1・7・②・②c・②p） ----------

@case
def killing_the_holder_frees_the_lock_at_once():
    home = make_home()
    p = start_holder(home, "hold")
    try:
        p.kill()
        p.wait()
        t0 = time.time()
        r = run_cli(home, "--next-id")
        eq((r.returncode, r.stdout), (0, "T006\n"), "持ち主が終わったあと")
        assert time.time() - t0 < 5, f"すぐ取れなかった（{time.time() - t0:.1f} 秒）"
    finally:
        stop(p)


@case
def a_stuck_holder_means_about_ten_seconds_then_exit_1_with_the_pid():
    home = make_home()
    p = start_holder(home, "hold")
    try:
        pid_file = os.path.join(ddir(home), ".id_ledger.pid")
        eq(open(pid_file, encoding="utf-8").read(), f"{p.pid}\n", "持ち主の PID（ロックの間も読める）")
        eq(os.path.getsize(os.path.join(ddir(home), ".id_ledger.lock")), 0, "ロックのファイルは空のまま")
        t0 = time.time()
        r = run_cli(home, "--next-id")
        waited = time.time() - t0
        eq((r.returncode, r.stdout), (1, ""), "番号を出さない")
        assert 8 <= waited <= 20, f"待った時間が約10秒でない: {waited:.1f}"
        assert f"PID {p.pid}" in r.stderr, f"案内に持ち主の PID が出ていない: {r.stderr!r}"
        assert f"ps -p {p.pid} -o command=" in r.stderr and f"kill {p.pid}" in r.stderr, "確かめ方と止め方の案内が無い"
        assert "taskkill" not in r.stderr and r.stderr.strip().endswith("やり直してください。"), f"文末・Windows の案内: {r.stderr!r}"
        assert "最大+1 で登録せず" in r.stderr, "最大+1 に逃げない案内が無い"
        eq(open(pid_file, encoding="utf-8").read(), f"{p.pid}\n", "取れなかった実行が PID のファイルを書き換えない")
        eq(ledger_ids(home), None, "台帳は作らない")
    finally:
        stop(p)


@case
def a_holder_that_lets_go_in_time_lets_the_waiter_in():
    home = make_home()
    p = start_holder(home, "release_after", "2")
    try:
        t0 = time.time()
        r = run_cli(home, "--next-id")
        waited = time.time() - t0
        eq((r.returncode, r.stdout), (0, "T006\n"), "離したあとに取れる")
        assert 1 <= waited < 9, f"待った時間: {waited:.1f}"
        assert open(os.path.join(ddir(home), ".id_ledger.pid")).read() != f"{p.pid}\n", "取ったあとに PID を書き直す"
    finally:
        stop(p)


@case
def the_lock_fd_does_not_reach_a_child_process():
    home = make_home()
    p = start_holder(home, "spawn_then_die")
    grandchild = None
    try:
        parts = p.stdout.readline().split()   # GRANDCHILD <pid>
        grandchild = int(parts[1])
        p.wait()
        # 子（sleep）はまだ生きている。fd が渡っていれば、ここで取れない
        os.kill(grandchild, 0)
        t0 = time.time()
        r = run_cli(home, "--next-id")
        eq((r.returncode, r.stdout), (0, "T006\n"), "持ち主が終わった直後（子は生きている）")
        assert time.time() - t0 < 5, f"子が fd を持っていて取れなかった（{time.time() - t0:.1f} 秒）"
    finally:
        stop(p)
        if grandchild:   # 試験の中で作った sleep だけを止める
            try:
                os.kill(grandchild, signal.SIGTERM)
            except OSError:
                pass


@case
def two_processes_take_fifty_each_and_all_hundred_differ():
    home = make_home([T("T005")])
    worker = ("import sys; sys.path.insert(0, %r)\nimport update_dashboard as u\nimport sys\n"
              "rc = [u.issue_next_ids(1) for _ in range(50)]\nsys.exit(0 if all(x == 0 for x in rc) else 1)\n") % SCRIPTS
    ps = [subprocess.Popen([sys.executable, "-c", worker], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env_for(home))
          for _ in range(2)]
    outs = [p.communicate(timeout=120) for p in ps]
    eq([p.returncode for p in ps], [0, 0], f"どちらも全部成功 {[o[1] for o in outs]}")
    ids = [x for o in outs for x in o[0].split()]
    eq(len(ids), 100, "100 個")
    eq(len(set(ids)), 100, "全部違う")
    eq(sorted(ids), [f"T{n:03d}" for n in range(6, 106)], "連続している")
    eq(sorted(ledger_ids(home)), sorted(ids), "台帳に同じ100行")


# 遅れを入れて同時に走らせる子（読みの途中で相手が割り込める窓を広げる。ロックを読みの前に外す壊し方だと、番号が重なる）
SLOW_CHILD = r'''
import sys, time
sys.path.insert(0, {scripts!r})
sys.argv = ["update_dashboard.py", "--next-id"]
import update_dashboard as u
orig = u._read_id_ledger
def slow(p):
    r = orig(p)
    time.sleep(0.7)
    return r
u._read_id_ledger = slow
sys.exit(u.main())
'''.format(scripts=SCRIPTS)

# 台帳への書き込みを数える子（N 行が1回の write であること）
WRITE_COUNT_CHILD = r'''
import json, os, sys
sys.path.insert(0, {scripts!r})
sys.argv = ["update_dashboard.py", "--next-id", "3"]
import update_dashboard as u
real = os.write
hits = []
def counting(fd, data):
    if b'"id": "T' in bytes(data):
        hits.append(bytes(data).count(b'"id": "T'))
    return real(fd, data)
os.write = counting
rc = u.main()
sys.stderr.write("WRITES " + json.dumps(hits) + "\n")
sys.exit(rc)
'''.format(scripts=SCRIPTS)


@case
def a_slow_read_does_not_let_two_runs_take_the_same_number():
    home = make_home([T("T005")])
    ps = [subprocess.Popen([sys.executable, "-c", SLOW_CHILD], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                           env=env_for(home), cwd=home) for _ in range(2)]
    outs = [p.communicate(timeout=60) for p in ps]
    eq([p.returncode for p in ps], [0, 0], f"どちらも成功 {[o[1] for o in outs]}")
    eq(sorted(o[0].strip() for o in outs), ["T006", "T007"], "読みに遅れがあっても、2つの番号が違う（読み・決定・書き足しがロックの下）")
    eq(sorted(ledger_ids(home)), ["T006", "T007"], "台帳に2行")


@case
def n_lines_are_written_in_one_write():
    home = make_home([T("T005")])
    r = subprocess.run([sys.executable, "-c", WRITE_COUNT_CHILD], capture_output=True, text=True, env=env_for(home), cwd=home)
    eq((r.returncode, r.stdout), (0, "T006\nT007\nT008\n"), f"番号 {r.stderr}")
    line = [l for l in r.stderr.splitlines() if l.startswith("WRITES ")]
    eq(line, ["WRITES [3]"], "台帳への書き込みは1回で、3行まとめて")


@case
def the_lock_is_released_after_an_error():
    sys.path.insert(0, SCRIPTS)
    import update_dashboard as u
    home = make_home([T("T005")])
    os.makedirs(ledger_path(home))   # 台帳の場所がフォルダ＝読めない・書けない
    old = u.TASKS_JSON
    u.TASKS_JSON = u.Path(os.path.join(ddir(home), "tasks.json"))
    try:
        assert u.issue_next_ids(1) == 1, "台帳が使えないのに成功した"
        fd = u._id_lock_acquire(u.TASKS_JSON.parent / u.ID_LOCK_NAME)
        assert fd is not None, "エラーのあと、ロックを外していない"
        u._id_lock_release(fd)
    finally:
        u.TASKS_JSON = old


@case
def a_failing_pid_write_does_not_stop_the_number():
    home = make_home([T("T005")])
    os.makedirs(os.path.join(ddir(home), ".id_ledger.pid"))   # PID のファイルの場所がフォルダ＝書けない
    r = run_cli(home, "--next-id")
    eq((r.returncode, r.stdout), (0, "T006\n"), "案内のファイルの失敗で止めない")


@case
def pid_file_reading_is_careful():
    sys.path.insert(0, SCRIPTS)
    import update_dashboard as u
    d = os.path.join(BASE, "pidread")
    os.makedirs(d)
    p = os.path.join(d, "pid")
    for content, want in ((b"123\n", 123), (b"123", None), (b"", None), (b"12x\n", None), (b"99999999999\n", None), (b"1\n2\n", None)):
        open(p, "wb").write(content)
        eq(u._id_pid_read(p), want, f"PID ファイルの中身 {content!r}")
    eq(u._id_pid_read(os.path.join(d, "nothing")), None, "ファイルが無い")


# ---------- Windows の外し方（作り物の msvcrt で呼び順だけ） ----------

@case
def windows_release_goes_back_to_the_start_and_unlocks_before_closing():
    sys.path.insert(0, SCRIPTS)
    import update_dashboard as u

    class FakeMsvcrt:
        LK_NBLCK, LK_UNLCK = 2, 0
        calls = []

        @classmethod
        def locking(cls, fd, mode, nbytes):
            cls.calls.append((mode, nbytes, os.lseek(fd, 0, os.SEEK_CUR)))   # 呼ばれたときのファイルの位置も記録

    lock = os.path.join(BASE, "fake_win.lock")
    saved = u.msvcrt
    u.msvcrt = FakeMsvcrt
    try:
        fd = u._id_lock_acquire(u.Path(lock))
        assert fd is not None
        os.lseek(fd, 7, os.SEEK_SET)   # 位置が動いていても、外すときは先頭に戻る
        u._id_lock_release(fd)
        eq(FakeMsvcrt.calls, [(2, 1, 0), (0, 1, 0)], "取る：先頭の1バイトに LK_NBLCK／外す：先頭に戻って LK_UNLCK")
        try:
            os.fstat(fd)
            raise AssertionError("外したあとに閉じていない")
        except OSError:
            pass
    finally:
        u.msvcrt = saved


# ---------- 重なりの文（5-2） ----------

@case
def duplicate_message_names_both_tasks_and_points_to_next_id():
    sys.path.insert(0, SCRIPTS)
    import update_dashboard as u
    data = {"project": {"holidays": []}, "daily_sprints": [], "sprints": [],
            "tasks": [T("T406", title="朝の分の長い題名をここに書いておく二十文字より長い", status="完了", done_date="2026-11-27", assignee="dev-a"),
                      T("T407"),
                      T("T406", title="会話の分", status="ToDo", assignee="buka-a", created="2026-11-27")]}
    errs = [e for e in u.validate(data) if "重複" in e]
    eq(len(errs), 1, "重なりの文は1件")
    e = errs[0]
    for want in ("ID が重複しています: T406", "1件目『朝の分の長い題名をここに書いておく二十文…』完了・dev-a", "2件目『会話の分』ToDo・buka-a・created 2026-11-27",
                 "`--next-id` で出す（手で選ばない）", "depends_on・related・note・daily_sprints の中の T406"):
        assert want in e, f"文に「{want}」が無い: {e}"
    for bad in ("後から", "先に足された"):
        assert bad not in e, f"どちらが後かを言い切っている: {e}"
    assert "T408" not in e, "付け替え先の番号を文に入れている（検査のたびに欠番が増える）"
    # 3件重なったときは、2件目・3件目それぞれ1行ずつ
    data["tasks"].append(T("T406", title="3つ目"))
    errs = [e for e in u.validate(data) if "重複" in e]
    eq(len(errs), 2, "3件重なったら2行")
    assert "3件目『3つ目』" in errs[1], errs[1]


@case
def duplicate_message_comes_out_of_the_cli_and_still_stops():
    home = make_home([T("T005", title="AAA"), T("T005", title="BBB")])
    r = run_cli(home, "--today", "2026-11-06")
    assert r.returncode != 0, "重なりで止まらなかった"
    assert "1件目『AAA』" in r.stderr and "2件目『BBB』" in r.stderr and "--next-id" in r.stderr, r.stderr


# ---------- hook の知らせ（5-5） ----------

def run_hook(home):
    payload = json.dumps({"tool_input": {"file_path": os.path.join(ddir(home), "tasks.json")}, "cwd": home})
    return run_cli(home, "--hook", "--today", "2026-11-06", "--now", "2026-11-06 09:00", stdin=payload)


def hook_text(r):
    return json.loads(r.stdout)["hookSpecificOutput"]["additionalContext"] if r.stdout.strip() else ""


@case
def hook_warns_when_the_biggest_number_is_beyond_the_ledger():
    home = make_home([T("T005"), T("T012")])
    r = run_hook(home)
    eq(r.returncode, 0, "台帳が無いとき：終了コード")
    assert "番号の知らせ" not in hook_text(r), "台帳が無いのに知らせた"
    open(ledger_path(home), "w", encoding="utf-8").write('{"id": "T010", "at": "x", "by": "chat"}\n')
    before = open(ledger_path(home), "rb").read()
    r = run_hook(home)
    eq(r.returncode, 0, "知らせても止めない")
    text = hook_text(r)
    assert text.startswith("[番号の知らせ] T012 は `--next-id` で出した番号ではありません（重なりの恐れ）"), text[:120]
    eq(text.count("[番号の知らせ]"), 1, "知らせは1行")
    eq(open(ledger_path(home), "rb").read(), before, "hook は台帳を書き換えない")
    assert not os.path.exists(os.path.join(ddir(home), ".id_ledger.lock")), "hook がロックを作った"
    # 台帳が追いついたら出ない
    open(ledger_path(home), "a", encoding="utf-8").write('{"id": "T012", "at": "x", "by": "chat"}\n')
    assert "番号の知らせ" not in hook_text(run_hook(home)), "追いついたのに知らせた"


@case
def hook_skips_rows_it_cannot_read_and_never_fails():
    home = make_home([T("T005"), T("T012")])
    open(ledger_path(home), "w", encoding="utf-8").write('{"id": "T012", "at": "x", "by": "chat"}\n{"id": "T01')   # 書き足し中の途中の行
    r = run_hook(home)
    eq(r.returncode, 0, "終了コード")
    assert "番号の知らせ" not in hook_text(r), "途中の行を飛ばして読めた行（T012）と比べるので、知らせない"
    open(ledger_path(home), "w", encoding="utf-8").write("全部こわれた\n")
    r = run_hook(home)
    eq(r.returncode, 0, "全部読めない台帳でも止めない")
    assert "番号の知らせ" not in hook_text(r), "比べられないときは知らせない"


@case
def hook_still_stops_on_duplicates_before_the_notice():
    home = make_home([T("T005"), T("T005")])
    open(ledger_path(home), "w", encoding="utf-8").write('{"id": "T001", "at": "x", "by": "chat"}\n')
    r = run_hook(home)
    eq(r.returncode, 2, "重なりは今までどおり終了コード 2")
    assert "ID が重複しています: T005" in r.stderr, r.stderr


# ---------- 自動の段（5-3） ----------

STUB = '''import sys
a = sys.argv[1:]
if "--session" in a:
    sys.exit(0)
sys.stderr.write({msg!r})
'''


def make_cycle(name, msg):
    d = os.path.join(BASE, name)
    plugin = os.path.join(d, "plugin")
    os.makedirs(os.path.join(plugin, "scripts", "auto"))
    shutil.copy(CYCLE, os.path.join(plugin, "scripts", "auto", "daily_cycle.sh"))
    for f in ("lock_check.py", "watch_check.py", "ng_guard.py", "ng_guard_legacy.py"):
        shutil.copy(os.path.join(SCRIPTS, f), os.path.join(plugin, "scripts", f))
    shutil.copy(os.path.join(SCRIPTS, "auto", "run_limited.py"), os.path.join(plugin, "scripts", "auto", "run_limited.py"))
    with open(os.path.join(plugin, "scripts", "update_dashboard.py"), "w", encoding="utf-8") as f:
        f.write(STUB.format(msg=msg))
    home = os.path.join(d, "owner")
    os.makedirs(os.path.join(home, "設定"))
    os.makedirs(os.path.join(home, "scripts", "auto"))
    json.dump({"ai_name": "テストAI"}, open(os.path.join(home, "設定", "config.json"), "w", encoding="utf-8"), ensure_ascii=False)
    bindir = os.path.join(d, "bin")
    os.makedirs(bindir)
    notes = os.path.join(d, "notifications.txt")
    with open(os.path.join(bindir, "claude"), "w") as f:
        f.write("#!/bin/sh\necho done\nexit 0\n")
    with open(os.path.join(bindir, "osascript"), "w") as f:
        f.write(f'#!/bin/sh\necho "$@" >> "{notes}"\nexit 0\n')
    for n in ("claude", "osascript"):
        os.chmod(os.path.join(bindir, n), 0o755)
    return plugin, home, bindir, notes


def run_cycle(plugin, home, bindir, phase):
    env = env_for(home)
    env["PATH"] = bindir + os.pathsep + env.get("PATH", "")
    return subprocess.run(["/bin/zsh", os.path.join(plugin, "scripts", "auto", "daily_cycle.sh"), phase],
                          capture_output=True, text=True, env=env, timeout=60)


def day_log(home):
    d = os.path.join(home, "scripts", "auto", "logs")
    return "".join(open(os.path.join(d, n), encoding="utf-8").read() for n in sorted(os.listdir(d)) if n.endswith(".log"))


@case
def cycle_notice_changes_only_for_id_duplicates():
    for phase in ("plan", "review"):
        plugin, home, bindir, notes = make_cycle(f"dup_{phase}", "ダッシュボード更新に失敗: tasks.json の内容に問題があります:\n- ID が重複しています: T406（1件目…）\n")
        r = run_cycle(plugin, home, bindir, phase)
        eq(r.returncode, 1, f"{phase} は止まる")
        text = open(notes, encoding="utf-8").read()
        assert "ID の重なりで止まりました。会話で開けば直し方を案内します" in text, f"通知の文: {text!r}"
        assert "準備に失敗" not in text, f"ふつうの失敗の文が出た: {text!r}"
        assert "ID の重なりで止まりました。会話で開けば直し方を案内します" in day_log(home), "ログに同じ文が無い"
        plugin, home, bindir, notes = make_cycle(f"other_{phase}", "ダッシュボード更新に失敗: 別の理由\n")
        r = run_cycle(plugin, home, bindir, phase)
        eq(r.returncode, 1, f"{phase}（別の失敗）は止まる")
        text = open(notes, encoding="utf-8").read()
        assert "準備に失敗しました" in text and "ID の重なり" not in text, f"通知の文: {text!r}"


@case
def cycle_ignores_id_duplicate_lines_from_earlier_runs_the_same_day():
    for phase in ("plan", "review"):
        plugin, home, bindir, notes = make_cycle(f"old_{phase}", "ダッシュボード更新に失敗: 別の理由\n")
        logs = os.path.join(home, "scripts", "auto", "logs")
        os.makedirs(logs)
        today = subprocess.run(["date", "+%Y%m%d"], capture_output=True, text=True).stdout.strip()
        open(os.path.join(logs, f"{today}.log"), "w", encoding="utf-8").write("[09:00:00 plan] - ID が重複しています: T406（前の段のログ）\n")
        r = run_cycle(plugin, home, bindir, phase)
        eq(r.returncode, 1, f"{phase} は止まる")
        text = open(notes, encoding="utf-8").read()
        assert "準備に失敗しました" in text and "ID の重なり" not in text, f"前の段のログを拾って文を変えた: {text!r}"


run_all()
print(f"失敗 {fails} 件（{len(names)} 項目）")
sys.exit(1 if fails else 0)
