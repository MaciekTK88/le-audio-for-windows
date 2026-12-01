"""Who may change the app's files (Windows security descriptors).

The card-mode scheduled tasks run this app's Python with admin rights and
without a prompt. That is only safe if nobody but administrators can change
what they run: the install folder, every folder and file in it, and the
folders above it (whoever can rename one of those can swap the whole path).

`install_protected` reads the owner and the DACL of each of them and accepts
only these as writers: SYSTEM, Administrators, TrustedInstaller and the
owner-rights SID (the owner must be one of the first three). That gives the
same answer in the elevated switch and in the user's tray, unlike a test
write, which an elevated process always passes. It is stricter than
Windows' own access check (deny ACEs are not counted, any other writer is
refused), which errs on the safe side: such a folder gets a UAC prompt per
switch instead of the tasks.
"""

from __future__ import annotations

import ctypes
import dataclasses
import os
import stat
from ctypes import wintypes
from pathlib import Path

SYSTEM = "S-1-5-18"
ADMINISTRATORS = "S-1-5-32-544"
TRUSTED_INSTALLER = "S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464"
OWNER_RIGHTS = "S-1-3-4"
TRUSTED_OWNERS = frozenset({SYSTEM, ADMINISTRATORS, TRUSTED_INSTALLER})
TRUSTED_WRITERS = TRUSTED_OWNERS | {OWNER_RIGHTS}

# Access rights (winnt.h). On folders FILE_WRITE_DATA is "create files" and
# FILE_APPEND_DATA "create folders".
FILE_WRITE_DATA = 0x2
FILE_APPEND_DATA = 0x4
FILE_WRITE_EA = 0x10
FILE_DELETE_CHILD = 0x40
FILE_WRITE_ATTRIBUTES = 0x100
DELETE = 0x10000
WRITE_DAC = 0x40000
WRITE_OWNER = 0x80000
GENERIC_ALL = 0x10000000
GENERIC_WRITE = 0x40000000
MAXIMUM_ALLOWED = 0x02000000

# Inside the install: anything that changes, adds, removes or re-permissions.
INSIDE = FILE_WRITE_DATA | FILE_APPEND_DATA | FILE_DELETE_CHILD | DELETE | WRITE_DAC | WRITE_OWNER
# The folders above it: renaming them away or changing who may do so.
ABOVE = FILE_DELETE_CHILD | DELETE | WRITE_DAC | WRITE_OWNER

ACCESS_ALLOWED_ACE_TYPE = 0x0
ALLOW_TYPES = frozenset({0x0, 0x4, 0x5, 0x9, 0xB})  # allowed, compound, object, callback, callback object
INHERIT_ONLY_ACE = 0x8


@dataclasses.dataclass(frozen=True)
class Ace:
    kind: int  # ACE type
    flags: int
    mask: int
    sid: str | None  # None when the ACE type keeps its SID elsewhere (object ACEs)


def effective(mask: int) -> int:
    """`mask` with the generic rights mapped to file rights."""
    if mask & GENERIC_ALL:
        return 0xFFFFFFFF
    if mask & GENERIC_WRITE:
        mask |= FILE_WRITE_DATA | FILE_APPEND_DATA | FILE_WRITE_EA | FILE_WRITE_ATTRIBUTES
    return mask


def untrusted_writers(owner: str | None, aces: list[Ace] | None, rights: int) -> list[str]:
    """Who else than the trusted SIDs gets any of `rights` (owner, then ACE
    SIDs). `aces` None is a NULL DACL: everyone gets everything."""
    found = []
    if owner not in TRUSTED_OWNERS:
        found.append(f"owner {owner}")
    if aces is None:
        return [*found, "everyone (no DACL)"]
    for ace in aces:
        if ace.kind not in ALLOW_TYPES or ace.flags & INHERIT_ONLY_ACE:
            continue
        if effective(ace.mask) & rights and (ace.kind != ACCESS_ALLOWED_ACE_TYPE or ace.sid not in TRUSTED_WRITERS):
            found.append(ace.sid or f"ACE type {ace.kind}")
    return found


# --- Reading security descriptors ---------------------------------------------

OWNER_SECURITY_INFORMATION = 0x1
DACL_SECURITY_INFORMATION = 0x4


class _AceHeader(ctypes.Structure):
    _fields_ = [("AceType", ctypes.c_ubyte), ("AceFlags", ctypes.c_ubyte), ("AceSize", wintypes.WORD)]


class _Acl(ctypes.Structure):
    _fields_ = [("AclRevision", ctypes.c_ubyte), ("Sbz1", ctypes.c_ubyte), ("AclSize", wintypes.WORD),
                ("AceCount", wintypes.WORD), ("Sbz2", wintypes.WORD)]


def _advapi() -> ctypes.WinDLL:
    api = ctypes.WinDLL("advapi32", use_last_error=True)
    api.GetFileSecurityW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD,
                                     ctypes.POINTER(wintypes.DWORD)]
    api.GetSecurityDescriptorOwner.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p),
                                               ctypes.POINTER(wintypes.BOOL)]
    api.GetSecurityDescriptorDacl.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.BOOL),
                                              ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(wintypes.BOOL)]
    api.GetAce.argtypes = [ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p)]
    api.ConvertSidToStringSidW.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.LPWSTR)]
    api.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
    api.GetTokenInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD,
                                        ctypes.POINTER(wintypes.DWORD)]
    return api


def _sid_text(api: ctypes.WinDLL, sid: int | None) -> str | None:
    if not sid:
        return None
    text = wintypes.LPWSTR()
    if not api.ConvertSidToStringSidW(sid, ctypes.byref(text)):
        return None
    try:
        return text.value
    finally:
        ctypes.windll.kernel32.LocalFree(text)


def read_security(path: Path, api: ctypes.WinDLL | None = None) -> tuple[str | None, list[Ace] | None]:
    """(owner SID, ACEs of the DACL) of a file or folder; OSError if unreadable."""
    api = api or _advapi()
    needed = wintypes.DWORD(0)
    flags = OWNER_SECURITY_INFORMATION | DACL_SECURITY_INFORMATION
    api.GetFileSecurityW(str(path), flags, None, 0, ctypes.byref(needed))
    if not needed.value:
        raise ctypes.WinError(ctypes.get_last_error())
    buffer = ctypes.create_string_buffer(needed.value)
    if not api.GetFileSecurityW(str(path), flags, buffer, needed, ctypes.byref(needed)):
        raise ctypes.WinError(ctypes.get_last_error())
    owner = ctypes.c_void_p()
    defaulted = wintypes.BOOL()
    if not api.GetSecurityDescriptorOwner(buffer, ctypes.byref(owner), ctypes.byref(defaulted)):
        raise ctypes.WinError(ctypes.get_last_error())
    present = wintypes.BOOL()
    acl = ctypes.c_void_p()
    if not api.GetSecurityDescriptorDacl(buffer, ctypes.byref(present), ctypes.byref(acl), ctypes.byref(defaulted)):
        raise ctypes.WinError(ctypes.get_last_error())
    owner_sid = _sid_text(api, owner.value)
    if not present.value or not acl.value:
        return owner_sid, None
    aces = []
    for index in range(ctypes.cast(acl, ctypes.POINTER(_Acl)).contents.AceCount):
        pointer = ctypes.c_void_p()
        if not api.GetAce(acl, index, ctypes.byref(pointer)):
            raise ctypes.WinError(ctypes.get_last_error())
        header = ctypes.cast(pointer, ctypes.POINTER(_AceHeader)).contents
        mask = ctypes.cast(pointer.value + 4, ctypes.POINTER(wintypes.DWORD)).contents.value
        # ACCESS_ALLOWED_ACE and ACCESS_DENIED_ACE: header, mask, then the SID.
        sid = _sid_text(api, pointer.value + 8) if header.AceType in (0x0, 0x1) else None
        aces.append(Ace(header.AceType, header.AceFlags, mask, sid))
    return owner_sid, aces


def install_protected(app_dir: Path) -> tuple[bool, str]:
    """(True, "") if only administrators can change `app_dir`, its contents
    and the folders above it; else (False, the first reason found)."""
    if os.name != "nt":
        return False, "not Windows"
    api = _advapi()
    app_dir = Path(app_dir).resolve()

    def check(path: Path, rights: int) -> str | None:
        try:
            owner, aces = read_security(path, api)
        except OSError as error:
            return f"cannot read the permissions of {path} ({error})"
        writers = untrusted_writers(owner, aces, rights)
        return f"{path} can be changed by {', '.join(writers)}" if writers else None

    for parent in app_dir.parents:
        if problem := check(parent, ABOVE):
            return False, problem
    if not app_dir.is_dir():
        return False, f"{app_dir} is not a folder"
    pending = [app_dir]
    while pending:
        folder = pending.pop()
        if problem := check(folder, INSIDE):
            return False, problem
        try:
            entries = list(os.scandir(folder))
        except OSError as error:
            return False, f"cannot list {folder} ({error})"
        for entry in entries:
            path = Path(entry.path)
            try:
                attributes = entry.stat(follow_symlinks=False).st_file_attributes
            except OSError as error:
                return False, f"cannot read {path} ({error})"
            if attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:  # symlink or junction
                return False, f"{path} is a link"
            if entry.is_dir(follow_symlinks=False):
                pending.append(path)
            elif problem := check(path, INSIDE):
                return False, problem
    return True, ""


def current_user_sid() -> str:
    """The SID of the account this process runs as (an elevated process of
    another account, e.g. an admin who typed their password into the UAC
    prompt of a standard user, gets that admin's SID)."""
    api = _advapi()
    token = wintypes.HANDLE()
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    if not api.OpenProcessToken(kernel32.GetCurrentProcess(), 0x8, ctypes.byref(token)):  # TOKEN_QUERY
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        needed = wintypes.DWORD(0)
        api.GetTokenInformation(token, 1, None, 0, ctypes.byref(needed))  # TokenUser
        buffer = ctypes.create_string_buffer(needed.value)
        if not api.GetTokenInformation(token, 1, buffer, needed, ctypes.byref(needed)):
            raise ctypes.WinError(ctypes.get_last_error())
        sid = ctypes.cast(buffer, ctypes.POINTER(ctypes.c_void_p)).contents.value  # TOKEN_USER.User.Sid
        text = _sid_text(api, sid)
        if text is None:
            raise OSError("could not read the account SID")
        return text
    finally:
        kernel32.CloseHandle(token)
