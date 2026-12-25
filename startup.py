"""Windows 开机自启动管理（通过 shell:startup 创建/移除快捷方式，无黑框）。"""

from __future__ import annotations

import logging
import os
import subprocess
import sys
from pathlib import Path

from config import get_app_dir

logger = logging.getLogger(__name__)

STARTUP_SHORTCUT_NAME = "VoiceType.lnk"
_CREATE_NO_WINDOW = 0x08000000


def get_startup_dir() -> Path:
    """获取当前用户的 Windows shell:startup 目录。"""
    appdata = os.environ.get("APPDATA")
    if appdata:
        return Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"
    return Path.home() / "AppData" / "Roaming" / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"


def get_startup_shortcut_path() -> Path:
    return get_startup_dir() / STARTUP_SHORTCUT_NAME


def is_autostart_enabled() -> bool:
    return get_startup_shortcut_path().exists()


def resolve_launch_target(target_exe: Path | None = None) -> tuple[Path, str, Path]:
    """解析开机自启目标程序路径、命令行参数与工作目录。"""
    app_dir = get_app_dir()
    if target_exe is not None:
        resolved = target_exe.resolve()
        return resolved, "", resolved.parent

    if getattr(sys, "frozen", False):
        exe = Path(sys.executable).resolve()
        return exe, "", exe.parent

    packaged_exe = app_dir / "VoiceType.exe"
    if packaged_exe.exists():
        return packaged_exe.resolve(), "", app_dir

    # 源码模式回退到 pythonw.exe（无控制台窗口）
    py_exe = Path(sys.executable).resolve()
    pythonw = py_exe.with_name("pythonw.exe")
    launcher = pythonw if pythonw.exists() else py_exe
    main_py = (app_dir / "main.py").resolve()
    return launcher, f'"{main_py}"', app_dir


def _ps_quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def set_autostart(enabled: bool, target_exe: Path | None = None) -> tuple[bool, str]:
    """开启或关闭 Windows 开机自启（在 shell:startup 创建/删除 VoiceType.lnk）。"""
    shortcut = get_startup_shortcut_path()

    if not enabled:
        try:
            if shortcut.exists():
                shortcut.unlink()
                logger.info("已移除开机自启快捷方式: %s", shortcut)
            return True, "已关闭开机自启动"
        except Exception as exc:
            logger.error("移除开机自启快捷方式失败: %s", exc)
            return False, f"关闭开机自启动失败: {exc}"

    try:
        shortcut.parent.mkdir(parents=True, exist_ok=True)
        target_path, arguments, work_dir = resolve_launch_target(target_exe)
        icon_path = f"{target_path},0" if target_path.suffix.lower() == ".exe" else ""

        lines = [
            "$WshShell = New-Object -ComObject WScript.Shell",
            f"$Shortcut = $WshShell.CreateShortcut({_ps_quote(str(shortcut))})",
            f"$Shortcut.TargetPath = {_ps_quote(str(target_path))}",
            f"$Shortcut.WorkingDirectory = {_ps_quote(str(work_dir))}",
            "$Shortcut.Description = 'VoiceType Windows 全局语音转文字常驻工具'",
        ]
        if arguments:
            lines.append(f"$Shortcut.Arguments = {_ps_quote(arguments)}")
        if icon_path:
            lines.append(f"$Shortcut.IconLocation = {_ps_quote(icon_path)}")
        lines.append("$Shortcut.Save()")

        ps_script = "; ".join(lines)
        proc = subprocess.run(
            [
                "powershell.exe",
                "-NoProfile",
                "-NonInteractive",
                "-WindowStyle",
                "Hidden",
                "-Command",
                ps_script,
            ],
            capture_output=True,
            text=True,
            timeout=15,
            creationflags=_CREATE_NO_WINDOW if sys.platform == "win32" else 0,
        )
        if proc.returncode != 0 or not shortcut.exists():
            err_msg = (proc.stderr or proc.stdout or "未知错误").strip()
            raise RuntimeError(err_msg)

        logger.info("已创建开机自启快捷方式: %s -> %s", shortcut, target_path)
        return True, f"已开启开机自启动（{target_path.name}）"
    except Exception as exc:
        logger.error("创建开机自启快捷方式失败: %s", exc)
        return False, f"开启开机自启动失败: {exc}"
