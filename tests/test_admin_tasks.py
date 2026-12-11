"""Prompt-free card switching (scheduled tasks with admin rights): only for an
installed copy that only administrators can change. No admin rights, no
card, no real tasks: everything that would touch them is replaced."""

import sys

import pytest

from leaudio import acl, card_mode, paths, uninstall

USERS = "S-1-5-32-545"
AUTHENTICATED = "S-1-5-11"
SOME_USER = "S-1-5-21-1-2-3-1001"
READ_EXECUTE = 0x1200A9


def ace(sid, mask, flags=0, kind=acl.ACCESS_ALLOWED_ACE_TYPE):
    return acl.Ace(kind, flags, mask, sid)


# The DACL of C:\Program Files on Windows 11 (2026-12-01), as read by acl.read_security.
PROGRAM_FILES = [
    ace(acl.TRUSTED_INSTALLER, 0x1F01FF), ace(acl.TRUSTED_INSTALLER, 0x10000000, 0xA),
    ace(acl.SYSTEM, 0x1301BF), ace(acl.SYSTEM, 0x10000000, 0xB),
    ace(acl.ADMINISTRATORS, 0x1301BF), ace(acl.ADMINISTRATORS, 0x10000000, 0xB),
    ace(USERS, READ_EXECUTE), ace(USERS, 0xA0000000, 0xB),
    ace("S-1-3-0", 0x10000000, 0xB),  # CREATOR OWNER, inherit only
    ace("S-1-15-2-1", READ_EXECUTE), ace("S-1-15-2-2", READ_EXECUTE),
]


def test_program_files_permissions_pass():
    assert acl.untrusted_writers(acl.TRUSTED_INSTALLER, PROGRAM_FILES, acl.INSIDE) == []
    assert acl.untrusted_writers(acl.ADMINISTRATORS, PROGRAM_FILES, acl.ABOVE) == []


def test_anyone_else_who_can_write_fails():
    def writers(owner, extra, rights=acl.INSIDE):
        return acl.untrusted_writers(owner, PROGRAM_FILES + extra, rights)

    assert writers(SOME_USER, []) == [f"owner {SOME_USER}"]  # the owner may always change the DACL
    # Folders under C:\ inherit "Authenticated Users: Modify" (seen with icacls C:\, 2026-12-01).
    assert writers(acl.ADMINISTRATORS, [ace(AUTHENTICATED, 0x1301BF)]) == [AUTHENTICATED]
    assert writers(acl.ADMINISTRATORS, [ace(USERS, acl.FILE_WRITE_DATA)]) == [USERS]
    assert writers(acl.ADMINISTRATORS, [ace(USERS, acl.GENERIC_WRITE)]) == [USERS]
    assert writers(acl.ADMINISTRATORS, [ace(USERS, acl.GENERIC_ALL)]) == [USERS]
    assert writers(acl.ADMINISTRATORS, [ace(None, acl.DELETE, kind=0x5)]) == ["ACE type 5"]
    assert acl.untrusted_writers(acl.ADMINISTRATORS, None, acl.INSIDE) == ["everyone (no DACL)"]
    # Not counted: inherit-only ACEs, deny ACEs, and above the install "create folders" (C:\ has it).
    assert writers(acl.ADMINISTRATORS, [ace(USERS, 0x1301BF, acl.INHERIT_ONLY_ACE)]) == []
    assert writers(acl.ADMINISTRATORS, [ace(USERS, 0x1301BF, kind=0x1)]) == []
    assert writers(acl.ADMINISTRATORS, [ace(AUTHENTICATED, acl.FILE_APPEND_DATA)], acl.ABOVE) == []
    assert writers(acl.ADMINISTRATORS, [ace(AUTHENTICATED, acl.DELETE)], acl.ABOVE) == [AUTHENTICATED]


@pytest.mark.skipif(sys.platform != "win32", reason="Windows security descriptors")
def test_a_folder_the_user_made_is_not_protected(tmp_path):
    (tmp_path / "python").mkdir()
    (tmp_path / "python" / "pythonw.exe").write_bytes(b"")
    protected, why = acl.install_protected(tmp_path)
    assert not protected and "can be changed by" in why
    assert acl.current_user_sid().startswith("S-1-5-")


def test_a_checkout_never_gets_tasks(monkeypatch):
    monkeypatch.setattr(card_mode, "PACKAGED", False)
    monkeypatch.setattr(acl, "install_protected", lambda path: pytest.fail("no need to look"))
    allowed, why = card_mode.tasks_allowed()
    assert not allowed and "checkout" in why
    monkeypatch.setattr(card_mode, "PACKAGED", True)
    monkeypatch.setattr(acl, "install_protected", lambda path: (False, "D:\\Apps can be changed by S-1-5-11"))
    assert card_mode.tasks_allowed() == (False, "D:\\Apps can be changed by S-1-5-11")
    monkeypatch.setattr(acl, "install_protected", lambda path: (True, ""))
    assert card_mode.tasks_allowed() == (True, "")


@pytest.fixture
def switch(monkeypatch, tmp_path):
    """card_mode.request() with the card, UAC and the tasks replaced."""
    calls = []
    modes = iter(["windows", "windows", "le"])
    monkeypatch.setattr(card_mode, "current_mode", lambda state=None: next(modes))
    monkeypatch.setattr(card_mode, "restart_pending", lambda: False)
    monkeypatch.setattr(card_mode, "is_admin", lambda: False)
    monkeypatch.setattr(card_mode.time, "sleep", lambda s: None)
    monkeypatch.setattr(card_mode, "RESULT_PATH", tmp_path / "admin" / "card-mode.json")
    monkeypatch.setattr(card_mode, "RELOAD_FIRMWARE_FLAG", tmp_path / "state" / "reload-firmware")
    monkeypatch.setattr(card_mode, "run_elevated", lambda args: calls.append(["uac", *args]))
    monkeypatch.setattr(card_mode, "run_task", lambda mode: calls.append(["task", mode]))
    monkeypatch.setattr(acl, "current_user_sid", lambda: SOME_USER)
    return calls


def test_a_checkout_switches_with_a_uac_prompt(switch, monkeypatch, tmp_path):
    monkeypatch.setattr(card_mode, "PACKAGED", False)
    monkeypatch.setattr(card_mode, "tasks_installed", lambda: pytest.fail("tasks are not for a checkout"))
    assert card_mode.request("le").startswith("Switched")
    assert switch == [["uac", "switch", "le", "--for-sid", SOME_USER]]
    # No firmware-restart request any more (it once left the card off the USB bus, 2026-12-02).
    assert not (tmp_path / "state" / "reload-firmware").exists()


def test_a_protected_install_uses_the_tasks_or_sets_them_up(switch, monkeypatch):
    monkeypatch.setattr(card_mode, "PACKAGED", True)
    monkeypatch.setattr(acl, "install_protected", lambda path: (True, ""))
    monkeypatch.setattr(card_mode, "tasks_installed", lambda: True)
    card_mode.request("le")
    assert switch == [["task", "le"]]


def test_a_protected_install_without_tasks_asks_once_and_sets_them_up(switch, monkeypatch):
    monkeypatch.setattr(card_mode, "PACKAGED", True)
    monkeypatch.setattr(acl, "install_protected", lambda path: (True, ""))
    monkeypatch.setattr(card_mode, "tasks_installed", lambda: False)
    card_mode.request("le")
    assert switch == [["uac", "setup-and-switch", "le", "--for-sid", SOME_USER]]


def test_reboot_needed_is_reported_without_waiting(switch, monkeypatch):
    monkeypatch.setattr(card_mode, "PACKAGED", False)
    monkeypatch.setattr(card_mode, "current_mode", lambda state=None: "windows")
    monkeypatch.setattr(card_mode, "run_elevated",
                        lambda args: card_mode._write_result({"mode": "le", "reboot_needed": True}))
    assert "restart Windows" in card_mode.request("le", timeout=5)


def test_setup_registers_only_for_a_protected_install_and_the_same_account(monkeypatch):
    calls = []
    monkeypatch.setattr(card_mode, "install_tasks", lambda: calls.append("install"))
    monkeypatch.setattr(card_mode, "remove_tasks_of_this_copy", lambda: calls.append("remove"))
    monkeypatch.setattr(acl, "current_user_sid", lambda: SOME_USER)
    monkeypatch.setattr(card_mode, "tasks_allowed", lambda: (False, "a developer checkout"))
    assert "checkout" in card_mode.setup_tasks(SOME_USER) and calls == ["remove"]
    calls.clear()
    monkeypatch.setattr(card_mode, "tasks_allowed", lambda: (True, ""))
    assert "administrator" in card_mode.setup_tasks("S-1-5-21-9-9-9-500") and calls == []
    assert "administrator" in card_mode.setup_tasks(None) and calls == []
    assert card_mode.setup_tasks(SOME_USER) == "registered the switch tasks" and calls == ["install"]


def test_the_elevated_switch_of_a_checkout_removes_its_old_tasks(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(card_mode, "PACKAGED", False)
    monkeypatch.setattr(card_mode, "ADMIN_DIR", tmp_path)
    monkeypatch.setattr(card_mode, "LOG_PATH", tmp_path / "card-mode.log")
    monkeypatch.setattr(card_mode, "RESULT_PATH", tmp_path / "card-mode.json")
    monkeypatch.setattr(card_mode, "remove_tasks_of_this_copy", lambda: calls.append("remove"))
    monkeypatch.setattr(card_mode, "install_mode", lambda mode: calls.append(mode) or {"mode": mode})
    card_mode.main(["switch", "windows"])
    assert calls == ["remove", "windows"]
    assert (tmp_path / "card-mode.json").is_file()


def test_old_tasks_of_this_copy_are_removed(monkeypatch):
    removed = []
    monkeypatch.setattr(card_mode, "_remove_task_folders", lambda folders: removed.append(folders))
    monkeypatch.setattr(card_mode, "_task_executables", lambda: [card_mode.pythonw(), card_mode.pythonw()])
    card_mode.remove_tasks_of_this_copy()
    assert removed == [(card_mode.TASK_PATH, *card_mode.OLD_TASK_PATHS)]
    removed.clear()
    monkeypatch.setattr(card_mode, "_task_executables", lambda: [r"C:\Program Files\X\python\pythonw.exe"])
    card_mode.remove_tasks_of_this_copy()  # another copy's tasks stay; the pre-rename ones go
    assert removed == [card_mode.OLD_TASK_PATHS]


def test_the_elevated_side_writes_next_to_its_code_whatever_the_environment(monkeypatch, tmp_path):
    monkeypatch.setenv("LEAUDIO_DATA_DIR", str(tmp_path / "chosen by someone"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "also chosen"))
    assert paths.admin_dir(packaged=True) == paths.APP_DIR / "card-mode"
    assert paths.admin_dir(packaged=False) == paths.REPO_ROOT / "reports"
    assert card_mode.LOG_PATH.parent == card_mode.RESULT_PATH.parent == paths.ADMIN_DIR


def test_the_uninstaller_deletes_only_the_known_data_folder(monkeypatch, tmp_path):
    chosen = tmp_path / "chosen by an environment variable"
    chosen.mkdir()
    monkeypatch.setenv("LEAUDIO_DATA_DIR", str(chosen))
    monkeypatch.setattr(paths, "local_app_data", lambda: tmp_path / "Local")
    assert uninstall.user_data_dir() == tmp_path / "Local" / "LE Audio for Windows"
    monkeypatch.setattr(uninstall.tray, "request_quit", lambda: True)
    monkeypatch.setattr(card_mode, "current_mode", lambda: "windows")
    monkeypatch.setattr(card_mode, "remove_tasks", lambda: None)
    monkeypatch.setattr(uninstall.autostart, "remove_shortcuts", lambda app_dir: [])
    uninstall.run(silent=False, ask=lambda text, default_no: True)
    assert chosen.is_dir()  # not the uninstaller's to delete
    data = tmp_path / "Local" / "LE Audio for Windows" / "state"
    data.mkdir(parents=True)
    done = uninstall.run(silent=False, ask=lambda text, default_no: True)
    assert not data.parent.exists() and any("deleted" in line for line in done)


def test_local_app_data_comes_from_windows(monkeypatch):
    if sys.platform != "win32":
        pytest.skip("Windows known folders")
    real = paths.local_app_data()
    monkeypatch.setenv("LOCALAPPDATA", r"C:\somewhere else")
    assert paths.local_app_data() == real


OTHER_USER = "S-1-5-21-1-2-3-1002"


def test_each_account_has_its_own_switch_tasks(monkeypatch):
    """With one pair of fixed names, a second account's setup re-registered
    the tasks for itself (they run as the account that set them up)."""
    mine, theirs = card_mode.task_names(SOME_USER), card_mode.task_names(OTHER_USER)
    assert set(mine) == set(theirs) == set(card_mode.MODES)
    assert not set(mine.values()) & set(theirs.values())
    assert not set(mine.values()) & set(card_mode.TASK_NAMES.values())  # not the pre-2026-12-06 names
    for name in mine.values():  # what Task Scheduler refuses in a task name
        assert not set(name) & set(r'\/:*?"<>|'), name
    scripts = []

    def powershell(script, **env):
        scripts.append((script, env))
        return card_mode.subprocess.CompletedProcess([], 0, stdout="", stderr="")

    monkeypatch.setattr(card_mode, "_powershell", powershell)
    monkeypatch.setattr(acl, "current_user_sid", lambda: SOME_USER)
    card_mode.tasks_installed()
    assert scripts[-1][1]["AZ_NAMES"].split("|") == list(mine.values())  # only this account's pair counts
    card_mode.run_task("le")
    assert scripts[-1][1]["AZ_NAME"] == mine["le"]
    card_mode.install_tasks()
    register = next(env for script, env in scripts if "Register-ScheduledTask" in script)
    assert (register["AZ_LE"], register["AZ_WIN"]) == (mine["le"], mine["windows"])
    assert register["AZ_OLD"].split("|") == list(card_mode.TASK_NAMES.values())  # the shared old pair goes


def test_the_task_scripts_parse(monkeypatch):
    """The PowerShell the elevated side runs, checked by PowerShell's own
    parser without running it (registering tasks needs admin rights)."""
    if sys.platform != "win32":
        pytest.skip("PowerShell")
    scripts = []

    def powershell(script, **env):
        scripts.append(script)
        return card_mode.subprocess.CompletedProcess([], 0, stdout="", stderr="")

    monkeypatch.setattr(card_mode, "_powershell", powershell)
    monkeypatch.setattr(acl, "current_user_sid", lambda: SOME_USER)
    card_mode.install_tasks()
    card_mode._task_executables(["a", "b"])
    card_mode.run_task("windows")
    card_mode._remove_task_folders(card_mode.OLD_TASK_PATHS)
    check = ("$errors = $null; [void][System.Management.Automation.Language.Parser]::ParseInput("
             "$env:AZ_SCRIPT, [ref]$null, [ref]$errors); $errors | ForEach-Object { $_.Message }")
    for script in scripts:
        result = card_mode.subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", check],
            env=dict(card_mode.os.environ, AZ_SCRIPT=script), capture_output=True, text=True, timeout=60)
        assert result.returncode == 0 and not result.stdout.strip(), (script, result.stdout, result.stderr)


def test_reading_this_accounts_tasks_needs_no_admin():
    """The real query (unelevated): this test PC's checkout has no tasks."""
    if sys.platform != "win32":
        pytest.skip("Task Scheduler")
    assert card_mode._task_executables(list(card_mode.task_names(SOME_USER).values())) == []


def test_the_uninstall_log_is_never_written_through_a_link(tmp_path):
    """The clean-up runs elevated; its log folder is the user's. A file (or
    a link) waiting under the log's name is removed, not written through."""
    elsewhere = tmp_path / "someone else's file"
    elsewhere.write_text("keep me", encoding="utf-8")
    path = tmp_path / uninstall.LOG_NAME
    try:
        import os

        os.link(elsewhere, path)  # a hard link planted under the log's name
    except OSError:
        path.write_text("an old log", encoding="utf-8")
    log = uninstall.open_log(path)
    assert log is not None
    log.write("clean-up\n")
    log.close()
    assert elsewhere.read_text(encoding="utf-8") == "keep me"
    assert path.read_text(encoding="utf-8") == "clean-up\n"
    (tmp_path / "a folder").mkdir()
    assert uninstall.open_log(tmp_path / "a folder") is None  # in the way: no file log, no error


def test_the_uninstall_log_folder_comes_from_windows(monkeypatch, tmp_path):
    monkeypatch.setenv("TEMP", str(tmp_path / "chosen by someone"))
    monkeypatch.setattr(paths, "local_app_data", lambda: tmp_path / "Local")
    assert uninstall.log_path() == tmp_path / "Local" / "Temp" / uninstall.LOG_NAME
