"""Temporary Windows SMB share management with minimal UAC, rollback, and leftover recovery.

Design guarantees:
- Main application stays non-elevated; only start/stop invoke a parameterized PowerShell script via UAC.
- All paths, share names, and credentials pass via a temporary JSON file (immediately deleted), never
  concatenated into command lines.
- Temporary account mode creates a standard local user granted Modify ONLY on the receive folder and
  ChangeAccess on the SMB share (never Everyone), and deletes both on stop.
- Refuses Public networks; if built-in SMB rule is inactive on Private, creates a temporary Private +
  LocalSubnet rule removed on stop without mutating built-in firewall rules.
- Persists active share state to data/smb-session.json so crashes or forced exits surface a cleanup prompt.
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
import json
import os
import re
import secrets
import shutil
import subprocess
import tempfile
import time
from collections import defaultdict
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path

from . import media, transfer
from .library import normalized

SESSION_FILE = "smb-session.json"
IDLE_REMIND_SECONDS = 30 * 60
SHARE_NAME_RE = re.compile(r"^Moments-[A-Z0-9]{4,8}$")
TEMP_USER_RE = re.compile(r"^Moments_[A-Z0-9]{4,6}$")
FW_RULE_RE = re.compile(r"^Moments-SMB-Moments-[A-Z0-9]{4,8}$")
SID_RE = re.compile(r"^S-1-[0-9-]+$")
ERROR_CANCELLED = 1223
SEE_MASK_NOCLOSEPROCESS = 0x00000040
SW_HIDE = 0
INFINITE = 0xFFFFFFFF


class SmbError(Exception):
    def __init__(self, message: str, code: str = ""):
        super().__init__(message)
        self.message = message
        self.code = code


@dataclass
class SmbState:
    share_name: str
    path: str
    username: str
    user_sid: str = ""
    created_user: bool = False
    added_ntfs_sid: str = ""
    created_fw_rule: str = ""
    ip: str = ""
    started_at: str = ""
    network_category: str = ""


_SAFE_UPPER = "ABCDEFGHJKLMNPQRSTUVWXYZ"
_SAFE_LOWER = "abcdefghjkmnpqrstuvwxyz"
_SAFE_DIGITS = "23456789"


def generate_share_name() -> str:
    alphabet = _SAFE_UPPER + _SAFE_DIGITS
    return "Moments-" + "".join(secrets.choice(alphabet) for _ in range(4))


def generate_temp_username() -> str:
    alphabet = _SAFE_UPPER + _SAFE_DIGITS
    return "Moments_" + "".join(secrets.choice(alphabet) for _ in range(4))


def generate_password() -> str:
    """Generate a readable 14-character password guaranteed to satisfy Windows complexity rules."""
    pool = _SAFE_UPPER + _SAFE_LOWER + _SAFE_DIGITS
    core = [
        secrets.choice(_SAFE_UPPER),
        secrets.choice(_SAFE_LOWER),
        secrets.choice(_SAFE_DIGITS),
        *(secrets.choice(pool) for _ in range(9)),
    ]
    secrets.SystemRandom().shuffle(core)
    return "".join(core[:4]) + "-" + "".join(core[4:8]) + "-" + "".join(core[8:])


def validate_share_name(name: str) -> str:
    if not SHARE_NAME_RE.fullmatch(str(name or "")):
        raise ValueError("共享名格式无效")
    return name


def validate_temp_username(name: str) -> str:
    if not TEMP_USER_RE.fullmatch(str(name or "")):
        raise ValueError("临时账号名格式无效")
    return name


def session_path(folder: str | Path) -> Path:
    return Path(folder) / SESSION_FILE


def load_session(folder: str | Path) -> SmbState | None:
    p = session_path(folder)
    if not p.is_file():
        return None
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return None
        share_name = str(raw.get("share_name") or "")
        if not SHARE_NAME_RE.fullmatch(share_name):
            return None
        created_fw = str(raw.get("created_fw_rule") or "")
        if created_fw and not FW_RULE_RE.fullmatch(created_fw):
            created_fw = ""
        username = str(raw.get("username") or "")
        created_user = bool(raw.get("created_user")) and bool(TEMP_USER_RE.fullmatch(username))
        sid = str(raw.get("user_sid") or "")
        if sid and not SID_RE.fullmatch(sid):
            sid = ""
        ntfs_sid = str(raw.get("added_ntfs_sid") or "")
        if ntfs_sid and not SID_RE.fullmatch(ntfs_sid):
            ntfs_sid = ""
        return SmbState(
            share_name=share_name,
            path=str(raw.get("path") or ""),
            username=username,
            user_sid=sid,
            created_user=created_user,
            added_ntfs_sid=ntfs_sid,
            created_fw_rule=created_fw,
            ip=str(raw.get("ip") or ""),
            started_at=str(raw.get("started_at") or ""),
            network_category=str(raw.get("network_category") or ""),
        )
    except (OSError, ValueError, TypeError):
        return None


def save_session(folder: str | Path, state: SmbState):
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    target = session_path(folder)
    tmp = folder / (SESSION_FILE + ".tmp")
    tmp.write_text(json.dumps(asdict(state), ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, target)


def clear_session(folder: str | Path):
    try:
        session_path(folder).unlink()
    except FileNotFoundError:
        pass


def current_windows_account() -> str:
    domain = os.environ.get("USERDOMAIN", "")
    user = os.environ.get("USERNAME", "")
    if domain and user:
        return f"{domain}\\{user}"
    return user


def detect_network_profile(runner=None) -> tuple[str, str]:
    """Return (category, label): category is 'Private' | 'Public' | 'DomainAuthenticated' | 'Unknown'."""
    if runner is not None:
        return runner()
    if os.name != "nt":
        return "Unknown", "非 Windows 系统"
    try:
        cmd = [
            "powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
            "Get-NetConnectionProfile | Select-Object Name,NetworkCategory | ConvertTo-Json -Compress",
        ]
        out = subprocess.check_output(
            cmd, timeout=6, stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ).decode("utf-8", errors="ignore").strip()
        if not out:
            return "Unknown", "未检测到活动网络"
        parsed = json.loads(out)
        items = parsed if isinstance(parsed, list) else [parsed]
        cats = ["" if it.get("NetworkCategory") is None else str(it.get("NetworkCategory")) for it in items]
        names = [str(it.get("Name") or "") for it in items if it.get("Name")]
        # Normalize enum numbers (0=Public, 1=Private, 2=DomainAuthenticated)
        norm = []
        for c in cats:
            if c in ("1", "Private"):
                norm.append("Private")
            elif c in ("2", "DomainAuthenticated"):
                norm.append("DomainAuthenticated")
            elif c in ("0", "Public"):
                norm.append("Public")
        label_suffix = f"（{' / '.join(dict.fromkeys(names))}）" if names else ""
        if "Private" in norm:
            return "Private", "专用网络" + label_suffix
        if "DomainAuthenticated" in norm:
            return "DomainAuthenticated", "域网络" + label_suffix
        if "Public" in norm:
            return "Public", "公用网络" + label_suffix
        return "Unknown", "网络类型未知"
    except (OSError, ValueError, subprocess.SubprocessError):
        return "Unknown", "无法读取网络类型"


# Parameterized PowerShell helper script. Never receives interpolated user input in script text.
_HELPER_SCRIPT = r'''
param(
    [Parameter(Mandatory=$true)][string]$ConfigPath,
    [Parameter(Mandatory=$true)][string]$ResultPath
)
$ErrorActionPreference = 'Stop'
$utf8NoBom = New-Object System.Text.UTF8Encoding($false)

function Write-Result([hashtable]$Obj) {
    $json = $Obj | ConvertTo-Json -Depth 4 -Compress
    $bytes = $utf8NoBom.GetBytes($json)
    $fs = New-Object System.IO.FileStream($ResultPath, [System.IO.FileMode]::OpenOrCreate, [System.IO.FileAccess]::Write, [System.IO.FileShare]::ReadWrite)
    try {
        $fs.SetLength(0)
        $fs.Write($bytes, 0, $bytes.Length)
        $fs.Flush()
    } finally {
        $fs.Dispose()
    }
}

function Remove-TempState($ShareName, $FolderPath, $TempUser, $NtfsSid, $FwRule) {
    $warnings = @()
    if ($ShareName -and ($ShareName -match '^Moments-[A-Z0-9]{4,8}$')) {
        try {
            $sessions = Get-SmbSession -ErrorAction SilentlyContinue
            if ($sessions -and $FolderPath) {
                $prefix = $FolderPath.TrimEnd('\') + '\'
                $openFiles = Get-SmbOpenFile -ErrorAction SilentlyContinue | Where-Object {
                    $_.Path -and $_.Path.StartsWith($prefix, [System.StringComparison]::OrdinalIgnoreCase)
                }
                if ($openFiles) {
                    foreach ($f in $openFiles) {
                        Close-SmbOpenFile -FileId $f.FileId -Force -ErrorAction SilentlyContinue | Out-Null
                    }
                }
            }
            if (Get-SmbShare -Name $ShareName -ErrorAction SilentlyContinue) {
                Remove-SmbShare -Name $ShareName -Force -ErrorAction Stop | Out-Null
            }
        } catch {
            $warnings += ("移除共享失败: " + $_.Exception.Message)
        }
    }
    if ($NtfsSid -and ($NtfsSid -match '^S-1-[0-9-]+$') -and $FolderPath -and (Test-Path -LiteralPath $FolderPath)) {
        try {
            & icacls.exe $FolderPath /remove "*$NtfsSid" | Out-Null
        } catch {
            $warnings += ("移除目录权限失败: " + $_.Exception.Message)
        }
    }
    if ($TempUser -and ($TempUser -match '^Moments_[A-Z0-9]{4,6}$')) {
        try {
            if (Get-LocalUser -Name $TempUser -ErrorAction SilentlyContinue) {
                Remove-LocalUser -Name $TempUser -ErrorAction Stop | Out-Null
            }
        } catch {
            $warnings += ("删除临时账号失败: " + $_.Exception.Message)
        }
    }
    if ($FwRule -and ($FwRule -match '^Moments-SMB-Moments-[A-Z0-9]{4,8}$')) {
        try {
            if (Get-NetFirewallRule -Name $FwRule -ErrorAction SilentlyContinue) {
                Remove-NetFirewallRule -Name $FwRule -ErrorAction Stop | Out-Null
            }
        } catch {
            $warnings += ("移除临时防火墙规则失败: " + $_.Exception.Message)
        }
    }
    return $warnings
}

try {
    $cfg = Get-Content -LiteralPath $ConfigPath -Raw -Encoding UTF8 | ConvertFrom-Json
    $action = [string]$cfg.action

    if ($action -eq 'stop') {
        $tempUser = if ($cfg.created_user) { [string]$cfg.username } else { '' }
        $warns = Remove-TempState ([string]$cfg.share_name) ([string]$cfg.path) $tempUser ([string]$cfg.added_ntfs_sid) ([string]$cfg.created_fw_rule)
        Write-Result @{ ok = ($warns.Count -eq 0); warnings = $warns; error = ($warns -join '; ') }
        exit 0
    }

    if ($action -ne 'start') {
        Write-Result @{ ok = $false; error_code = 'bad_action'; error = '未知操作' }
        exit 1
    }

    $shareName = [string]$cfg.share_name
    $folderPath = [string]$cfg.path
    $createUser = [bool]$cfg.create_user
    $username = [string]$cfg.username
    $password = [string]$cfg.password
    $fwRuleName = 'Moments-SMB-' + $shareName

    if (-not ($shareName -match '^Moments-[A-Z0-9]{4,8}$')) {
        throw '共享名格式无效'
    }
    if (-not (Test-Path -LiteralPath $folderPath -PathType Container)) {
        throw '接收文件夹不存在'
    }

    # Block auto-opening SMB on Public-only networks.
    $profiles = Get-NetConnectionProfile -ErrorAction Stop
    $cats = @($profiles | ForEach-Object { [string]$_.NetworkCategory })
    $isPrivate = ($cats -contains 'Private') -or ($cats -contains '1') -or ($cats -contains 'DomainAuthenticated') -or ($cats -contains '2')
    if (-not $isPrivate) {
        Write-Result @{ ok = $false; error_code = 'public_network'; error = '当前网络为公用网络，已阻止自动开放 SMB 共享。请先将网络切换为“专用网络”。' }
        exit 0
    }

    $createdUserName = ''
    $createdSid = ''
    $addedNtfsSid = ''
    $createdFw = ''
    $shareCreated = $false
    $grantAccount = $username

    try {
        if ($createUser) {
            if (-not ($username -match '^Moments_[A-Z0-9]{4,6}$')) {
                throw '临时账号名格式无效'
            }
            if (Get-LocalUser -Name $username -ErrorAction SilentlyContinue) {
                throw '临时账号已存在，请重试'
            }
            $secPass = ConvertTo-SecureString $password -AsPlainText -Force
            $userObj = New-LocalUser -Name $username -Password $secPass -FullName 'Moments Temporary Share' `
                -Description '我的图库临时传图账号，关闭共享后自动删除' `
                -PasswordNeverExpires -UserMayNotChangePassword -AccountNeverExpires -ErrorAction Stop
            $createdUserName = $username
            $createdSid = [string]$userObj.SID.Value
            $grantAccount = $username

            # Add the temp user to BUILTIN\Users (SID S-1-5-32-545) so SMB logon works across locales.
            try {
                $usersGroup = Get-LocalGroup -SID 'S-1-5-32-545' -ErrorAction Stop
                Add-LocalGroupMember -Group $usersGroup -Member $userObj -ErrorAction Stop | Out-Null
            } catch {
                # Non-fatal if already a member or restricted by policy.
            }

            # Grant Modify only on the chosen receive folder (never Everyone).
            & icacls.exe $folderPath /grant "*${createdSid}:(OI)(CI)M" | Out-Null
            if ($LASTEXITCODE -ne 0) {
                throw '无法授予临时账号目录写入权限'
            }
            $addedNtfsSid = $createdSid
        } else {
            if (-not $grantAccount) {
                throw '未指定现有 Windows 账号'
            }
        }

        New-SmbShare -Name $shareName -Path $folderPath -ChangeAccess $grantAccount -Description '我的图库临时接收目录' -ErrorAction Stop | Out-Null
        $shareCreated = $true

        # Check whether built-in SMB-In rule is already enabled for Private profile.
        $builtin = Get-NetFirewallRule -Name 'FPS-SMB-In-TCP' -ErrorAction SilentlyContinue
        $builtinCoversPrivate = $false
        if ($builtin -and $builtin.Enabled -eq 'True') {
            $prof = [string]$builtin.Profile
            if (($prof -match 'Any') -or ($prof -match 'Private')) {
                $builtinCoversPrivate = $true
            }
        }
        if (-not $builtinCoversPrivate) {
            New-NetFirewallRule -Name $fwRuleName -DisplayName ('我的图库临时 SMB (' + $shareName + ')') `
                -Direction Inbound -Action Allow -Protocol TCP -LocalPort 445 `
                -Profile Private -RemoteAddress LocalSubnet -ErrorAction Stop | Out-Null
            $createdFw = $fwRuleName
        }

        $netCat = if (($cats -contains 'Private') -or ($cats -contains '1')) { 'Private' } else { 'DomainAuthenticated' }
        Write-Result @{
            ok = $true
            share_name = $shareName
            path = $folderPath
            username = $grantAccount
            user_sid = $createdSid
            created_user = ($createdUserName -ne '')
            added_ntfs_sid = $addedNtfsSid
            created_fw_rule = $createdFw
            network_category = $netCat
            error = ''
        }
    } catch {
        $rollbackShare = if ($shareCreated) { $shareName } else { '' }
        Remove-TempState $rollbackShare $folderPath $createdUserName $addedNtfsSid $createdFw | Out-Null
        throw
    }
} catch {
    Write-Result @{ ok = $false; error_code = 'failed'; error = $_.Exception.Message }
    exit 1
}
'''


def build_helper_script() -> str:
    return _HELPER_SCRIPT


class _SHELLEXECUTEINFOW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("fMask", wintypes.ULONG),
        ("hwnd", wintypes.HWND),
        ("lpVerb", wintypes.LPCWSTR),
        ("lpFile", wintypes.LPCWSTR),
        ("lpParameters", wintypes.LPCWSTR),
        ("lpDirectory", wintypes.LPCWSTR),
        ("nShow", ctypes.c_int),
        ("hInstApp", wintypes.HINSTANCE),
        ("lpIDList", ctypes.c_void_p),
        ("lpClass", wintypes.LPCWSTR),
        ("hkeyClass", wintypes.HKEY),
        ("dwHotKey", wintypes.DWORD),
        ("hIconOrMonitor", wintypes.HANDLE),
        ("hProcess", wintypes.HANDLE),
    ]


def _run_elevated_powershell(config: dict) -> dict:
    """Invoke the fixed helper script via UAC using temporary JSON files (cleaned up in finally)."""
    if os.name != "nt":
        raise SmbError("SMB 临时共享仅支持 Windows 系统", "unsupported")
    with tempfile.TemporaryDirectory(prefix="moments-smb-") as td:
        td_path = Path(td)
        script_file = td_path / "helper.ps1"
        cfg_file = td_path / "config.json"
        res_file = td_path / "result.json"
        # Pre-create result.json as the non-elevated user so in-place truncation preserves read/delete ACLs.
        script_file.write_text(_HELPER_SCRIPT, encoding="utf-8-sig")
        cfg_file.write_text(json.dumps(config, ensure_ascii=False), encoding="utf-8")
        res_file.write_text("", encoding="utf-8")

        params = f'-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File "{script_file}" -ConfigPath "{cfg_file}" -ResultPath "{res_file}"'
        sei = _SHELLEXECUTEINFOW()
        sei.cbSize = ctypes.sizeof(sei)
        sei.fMask = SEE_MASK_NOCLOSEPROCESS
        sei.lpVerb = "runas"
        sei.lpFile = "powershell.exe"
        sei.lpParameters = params
        sei.nShow = SW_HIDE

        shell32 = ctypes.WinDLL("shell32.dll", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32.dll", use_last_error=True)
        shell32.ShellExecuteExW.argtypes = [ctypes.POINTER(_SHELLEXECUTEINFOW)]
        shell32.ShellExecuteExW.restype = wintypes.BOOL

        if not shell32.ShellExecuteExW(ctypes.byref(sei)):
            err = ctypes.get_last_error()
            if err == ERROR_CANCELLED:
                raise SmbError("已取消管理员授权，未修改系统共享设置", "cancelled")
            raise SmbError(f"无法启动管理员助手（错误码 {err}）", "uac_failed")

        if sei.hProcess:
            try:
                kernel32.WaitForSingleObject(sei.hProcess, INFINITE)
            finally:
                kernel32.CloseHandle(sei.hProcess)

        if not res_file.is_file():
            raise SmbError("管理员助手未返回结果，请检查系统权限或重试", "no_result")
        try:
            raw = res_file.read_text(encoding="utf-8").strip()
            if not raw:
                raise SmbError("管理员助手未写入结果，请重试", "empty_result")
            return json.loads(raw)
        except SmbError:
            raise
        except (OSError, ValueError) as exc:
            raise SmbError(f"无法解析管理员助手返回结果：{exc}", "bad_result") from exc


def start_share(
    catalog,
    receive_dir: str | Path,
    *,
    create_temp_user: bool = True,
    display_ip: str | None = None,
    runner=None,
) -> tuple[SmbState, str]:
    """Create a temporary SMB share and persist smb-session.json. Returns (state, plaintext_password)."""
    existing = load_session(catalog.folder)
    if existing is not None:
        raise SmbError(
            f"检测到上次未关闭的临时共享（{existing.share_name}），请先清理后再开启新的共享",
            "leftover",
        )
    dest = transfer.safe_receive_dir(catalog, receive_dir)
    share_name = generate_share_name()
    if create_temp_user:
        username = generate_temp_username()
        password = generate_password()
    else:
        username = current_windows_account()
        password = ""
        if not username:
            raise SmbError("无法获取当前 Windows 账号名，请使用临时账号模式", "no_user")

    lan_ips = transfer.list_lan_ips()
    ip = display_ip or (lan_ips[0] if lan_ips else "127.0.0.1")
    cfg = dict(
        action="start",
        share_name=share_name,
        path=str(dest),
        create_user=bool(create_temp_user),
        username=username,
        password=password,
    )
    exec_fn = runner or _run_elevated_powershell
    res = exec_fn(cfg)
    if not res.get("ok"):
        raise SmbError(res.get("error") or "开启临时共享失败", res.get("error_code") or "failed")

    state = SmbState(
        share_name=str(res.get("share_name") or share_name),
        path=str(dest),
        username=str(res.get("username") or username),
        user_sid=str(res.get("user_sid") or ""),
        created_user=bool(res.get("created_user")),
        added_ntfs_sid=str(res.get("added_ntfs_sid") or ""),
        created_fw_rule=str(res.get("created_fw_rule") or ""),
        ip=ip,
        started_at=datetime.now().isoformat(" ", timespec="seconds"),
        network_category=str(res.get("network_category") or ""),
    )
    save_session(catalog.folder, state)
    return state, password


def stop_share(catalog, state: SmbState | None = None, *, runner=None) -> list[str]:
    """Remove the SMB share, temp account, NTFS ACE, and temporary firewall rule. Returns warnings."""
    target = state or load_session(catalog.folder)
    if target is None:
        return []
    cfg = dict(
        action="stop",
        share_name=target.share_name,
        path=target.path,
        username=target.username,
        created_user=bool(target.created_user),
        added_ntfs_sid=target.added_ntfs_sid,
        created_fw_rule=target.created_fw_rule,
    )
    exec_fn = runner or _run_elevated_powershell
    res = exec_fn(cfg)
    warnings = list(res.get("warnings") or [])
    if not res.get("ok") and not warnings:
        raise SmbError(res.get("error") or "关闭临时共享失败", res.get("error_code") or "failed")
    if not warnings:
        clear_session(catalog.folder)
    return warnings


@dataclass(slots=True)
class IncomingFile:
    name: str
    path: str
    size: int
    status: str  # "writing" | "ready"
    kind: str


class DirectoryWatcher:
    """Lightweight poll-based watcher scoped to an open SMB dialog."""

    def __init__(self, folder: str | Path):
        self.folder = Path(folder)
        self.baseline: dict[str, tuple[int, int]] = {}
        self._prev: dict[str, tuple[int, int]] = {}
        self.last_change = time.monotonic()
        self.reset()

    def _scan_files(self) -> dict[str, tuple[str, int, int]]:
        found = {}
        if not self.folder.is_dir():
            return found
        todo = [str(self.folder)]
        while todo:
            cur = todo.pop()
            try:
                with os.scandir(cur) as it:
                    for ent in it:
                        try:
                            if ent.is_symlink() or ent.is_junction():
                                continue
                            if ent.is_dir(follow_symlinks=False):
                                todo.append(ent.path)
                                continue
                            ext = os.path.splitext(ent.name)[1].lower()
                            if ext not in media.SUPPORTED:
                                continue
                            st = ent.stat(follow_symlinks=False)
                            found[normalized(ent.path)] = (ent.path, int(st.st_size), int(st.st_mtime_ns))
                        except OSError:
                            continue
            except OSError:
                continue
        return found

    def reset(self):
        snap = self._scan_files()
        self.baseline = {k: (v[1], v[2]) for k, v in snap.items()}
        self._prev = {}
        self.last_change = time.monotonic()

    @staticmethod
    def _is_readable(path: str) -> bool:
        try:
            with open(path, "rb") as fp:
                fp.read(1)
            return True
        except OSError:
            return False

    def poll(self) -> tuple[list[IncomingFile], int, int]:
        """Return (new_files, ready_bytes, live_pair_count)."""
        snap = self._scan_files()
        incoming: list[IncomingFile] = []
        changed = False
        stem_kinds = defaultdict(set)
        next_prev = {}
        ready_bytes = 0

        for key, (path, size, mtime) in sorted(snap.items(), key=lambda x: x[1][2], reverse=True):
            if self.baseline.get(key) == (size, mtime):
                continue
            next_prev[key] = (size, mtime)
            prev_sig = self._prev.get(key)
            if prev_sig is None or prev_sig != (size, mtime):
                changed = True
                status = "writing"
            elif size > 0 and self._is_readable(path):
                status = "ready"
                ready_bytes += size
            else:
                status = "writing"
            k = media.kind(path)
            p_obj = Path(path)
            if status == "ready" and k in ("photo", "video"):
                stem_kinds[(normalized(p_obj.parent), p_obj.stem.casefold())].add(k)
            incoming.append(IncomingFile(name=p_obj.name, path=path, size=size, status=status, kind=k))

        if changed:
            self.last_change = time.monotonic()
        self._prev = next_prev
        live_pairs = sum(1 for kinds in stem_kinds.values() if {"photo", "video"} <= kinds)
        return incoming, ready_bytes, live_pairs
