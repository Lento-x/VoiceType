@echo off
chcp 65001 >nul
title VoiceType - VIVO 无障碍永久自愈一键激活工具
echo ================================================================
echo   VoiceType - VIVO / OriginOS 无障碍永久常驻与 0.1 秒自愈激活
echo ================================================================
echo.
echo 请先在 VIVO 手机上完成以下准备：
echo   1. 打开手机「设置 - 关于手机 - 软件信息」，连点 7 次「软件版本号」开启开发者选项
echo   2. 进入「设置 - 系统管理 - 开发者选项」，打开「USB 调试」
echo   3. 用数据线将手机连上电脑，手机弹窗点「允许 USB 调试」
echo.

set "ADB_EXE=%LOCALAPPDATA%\Android\Sdk\platform-tools\adb.exe"
if not exist "%ADB_EXE%" set "ADB_EXE=adb"

echo [1/4] 正在检测已连接的 VIVO 手机...
"%ADB_EXE%" devices
echo.

if exist "%~dp0VoiceType-Android.apk" (
    echo [2/4] 正在自动覆盖安装最新版 VoiceType-Android.apk ...
    "%ADB_EXE%" install -r "%~dp0VoiceType-Android.apk"
) else (
    echo [2/4] 跳过安装（请确保手机已安装最新 VoiceType-Android.apk）
)
echo.

echo [3/4] 正在授予系统级无障碍自愈权限 (WRITE_SECURE_SETTINGS) 与省电白名单...
"%ADB_EXE%" shell pm grant com.voicetype.android android.permission.WRITE_SECURE_SETTINGS
"%ADB_EXE%" shell pm grant com.voicetype.android android.permission.RECORD_AUDIO 2>nul
"%ADB_EXE%" shell pm grant com.voicetype.android android.permission.POST_NOTIFICATIONS 2>nul
"%ADB_EXE%" shell appops set com.voicetype.android SYSTEM_ALERT_WINDOW allow 2>nul
"%ADB_EXE%" shell dumpsys deviceidle whitelist +com.voicetype.android 2>nul
echo.

echo [4/4] 正在直接激活 VoiceType 无障碍服务并拉起主界面...
"%ADB_EXE%" shell cmd accessibility start-service com.voicetype.android/com.voicetype.android.service.VoiceTypeAccessibilityService 2>nul
"%ADB_EXE%" shell am start -n com.voicetype.android/.MainActivity
echo.
echo ================================================================
echo   大功告成！现在可以拔掉数据线了。
echo   即使今后 VIVO 系统在后台偷关无障碍，VoiceType 也会在 0.1 秒内自动重开！
echo ================================================================
pause
