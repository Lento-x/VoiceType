@echo off
setlocal EnableExtensions DisableDelayedExpansion
for /f "tokens=2 delims=:" %%C in ('chcp') do set "VT_CP=%%C"
chcp 65001 >nul
set "VT_RESULT=1"
set "VT_ADB=%LOCALAPPDATA%\Android\Sdk\platform-tools\adb.exe"
if not exist "%VT_ADB%" if defined ANDROID_HOME set "VT_ADB=%ANDROID_HOME%\platform-tools\adb.exe"
if not exist "%VT_ADB%" if defined ANDROID_SDK_ROOT set "VT_ADB=%ANDROID_SDK_ROOT%\platform-tools\adb.exe"
if not exist "%VT_ADB%" for %%A in (adb.exe) do set "VT_ADB=%%~$PATH:A"
if not defined VT_ADB goto missing_adb
if not exist "%VT_ADB%" goto missing_adb
set "VT_APK=%~dp0VoiceType-Android.apk"
if exist "%~dp0dist\新版\VoiceType-Android.apk" set "VT_APK=%~dp0dist\新版\VoiceType-Android.apk"
if exist "%~dp0release\VoiceType-Android.apk" set "VT_APK=%~dp0release\VoiceType-Android.apk"
set "VT_PACKAGE=com.voicetype.android"
echo ================================================================
echo   VoiceType  /  VIVO 与 iQOO 后台自动恢复辅助工具
echo ================================================================
echo 仅在你希望额外授权时使用。普通安装直接打开 APK 即可。
echo 请只连接目标手机或平板，打开 USB 调试，并在设备上允许这台电脑。
echo.

set "VT_COUNT=0"
set "VT_SERIAL="
for /f "skip=1 tokens=1,2" %%A in ('""%VT_ADB%" devices"') do (
    set /a VT_COUNT+=1 >nul
    if "%%B"=="device" set "VT_SERIAL=%%A"
)
if not "%VT_COUNT%"=="1" goto device_error
if not defined VT_SERIAL goto device_error
set VT_SERIAL | "%SystemRoot%\System32\findstr.exe" /r /x "VT_SERIAL=[0-9A-Za-z][0-9A-Za-z_.:-]*" >nul
if errorlevel 1 goto device_error

echo 目标序列号  %VT_SERIAL%
"%VT_ADB%" -s "%VT_SERIAL%" shell getprop ro.product.model
if errorlevel 1 goto device_error
echo.
echo 授权范围包括修改安全设置 ^(WRITE_SECURE_SETTINGS^)、麦克风、通知、
echo 悬浮窗和电池白名单。系统可能拒绝部分设置。工具不会开启通知读取权限。
echo 授权后仅在应用的总开关和自动恢复开关都开启时尝试重连无障碍。
echo.
echo   [A] 只为已安装的 VoiceType 授权，保留当前版本
echo   [I] 先覆盖安装，再授权。安装文件为
echo       "%VT_APK%"
echo   [Q] 退出，保持设备原状
"%SystemRoot%\System32\choice.exe" /C QAI /N /M "核对设备与授权范围后选择 [Q/A/I] "
set "VT_OPT=%ERRORLEVEL%"
if "%VT_OPT%"=="2" goto authorize
if not "%VT_OPT%"=="3" goto cancelled
if not exist "%VT_APK%" goto missing_apk
"%VT_ADB%" -s "%VT_SERIAL%" install -r "%VT_APK%"
if errorlevel 1 goto install_error

:authorize
"%VT_ADB%" -s "%VT_SERIAL%" shell pm path %VT_PACKAGE% | "%SystemRoot%\System32\findstr.exe" /b "package:" >nul
if errorlevel 1 goto missing_app
"%VT_ADB%" -s "%VT_SERIAL%" shell pm grant %VT_PACKAGE% android.permission.WRITE_SECURE_SETTINGS
if errorlevel 1 goto grant_error
"%VT_ADB%" -s "%VT_SERIAL%" shell dumpsys package %VT_PACKAGE% | "%SystemRoot%\System32\findstr.exe" /l /c:"android.permission.WRITE_SECURE_SETTINGS: granted=true" >nul
if errorlevel 1 goto grant_error
echo 已核实 WRITE_SECURE_SETTINGS 授权。
set "VT_WARN=0"
"%VT_ADB%" -s "%VT_SERIAL%" shell pm grant %VT_PACKAGE% android.permission.RECORD_AUDIO
if errorlevel 1 set "VT_WARN=1"
"%VT_ADB%" -s "%VT_SERIAL%" shell getprop ro.build.version.sdk | "%SystemRoot%\System32\findstr.exe" /r /x "3[3-9] [4-9][0-9] [1-9][0-9][0-9]" >nul
if not errorlevel 1 (
    "%VT_ADB%" -s "%VT_SERIAL%" shell pm grant %VT_PACKAGE% android.permission.POST_NOTIFICATIONS
    if errorlevel 1 set "VT_WARN=1"
)
"%VT_ADB%" -s "%VT_SERIAL%" shell appops set %VT_PACKAGE% SYSTEM_ALERT_WINDOW allow
if errorlevel 1 set "VT_WARN=1"
"%VT_ADB%" -s "%VT_SERIAL%" shell dumpsys deviceidle whitelist +%VT_PACKAGE%
if errorlevel 1 set "VT_WARN=1"
"%VT_ADB%" -s "%VT_SERIAL%" shell am start -W -n %VT_PACKAGE%/.MainActivity
if errorlevel 1 set "VT_WARN=1"
if "%VT_WARN%"=="1" echo 部分设置或启动请求失败，请手动打开应用核对。
echo 请在 VoiceType 的「权限」页确认各项状态，以无障碍显示已连接为准。
echo 厂商后台限制仍可能影响重连。要停止自动恢复，请先在应用内关闭相应开关。
echo 本次操作结束后，可在设备上关闭 USB 调试。
set "VT_RESULT=%VT_WARN%"
goto finish

:missing_adb
echo 未找到 adb.exe，请先安装 Android SDK 的 Platform-Tools。
goto finish
:device_error
echo 需要恰好一台已授权且在线的设备。请断开其他设备或关闭模拟器后重试。
goto finish
:missing_apk
echo 找不到安装文件。可先在设备上手动安装，再选择 A。
goto finish
:install_error
echo 覆盖安装未成功，已停止授权。请检查设备上的确认提示、包签名和版本。
goto finish
:missing_app
echo 未能核实设备上已安装 VoiceType，已停止授权。
goto finish
:grant_error
echo 未能确认安全设置授权，已停止后续步骤。仍可在手机或平板上手动开启无障碍。
goto finish
:cancelled
echo 已取消，未安装或授权。
set "VT_RESULT=0"
:finish
pause
if defined VT_CP chcp %VT_CP% >nul
exit /b %VT_RESULT%
