# VoiceType — Windows & Android 跨端全局语音转文字常驻工具

轻量级全局语音输入工具（**Windows 10/11 Python 桌面版 + Android / VIVO OriginOS 原生 Kotlin 版**）：**一键/按住说话、大模型去口癖润色与上下文同音纠偏、直接无感写入任意输入框**，全程绝不抢占光标焦点。

## 核心特性

- **按住说话（Push-to-Talk）**：全局监听自定义快捷键（默认 `alt_r` 右 Alt，也可改为 `f2`、`f8`、`ctrl+alt` 等），按住录音、松开自动转写；按住不足 `0.4` 秒自动视为误触丢弃。
- **精致玻璃拟态悬浮胶囊（绝不抢焦点）**：采用 Win32 `UpdateLayeredWindow` 每像素透明 + 2× 超采样抗锯齿 + 柔和投影 + 淡入淡出动画（录音时显示 7 根圆角声波条与计时，转写时显示流光旋转环），严格设置 `WS_EX_NOACTIVATE` + `SW_SHOWNOACTIVATE` + 鼠标穿透，绝不抢走任何软件光标焦点。
- **上下文感知同音词纠偏（轻量稳妥版）**：按住录音期间在后台通过 Windows 原生 UI Automation 无感读取当前对话框内容与输入框草稿，结合纯内存 5 分钟同窗口近期转写滚动记忆，自动纠正“见在 / 违在”等特定译法与专业术语同音错字；内置密码框自动识别与隐私黑名单保护。
- **中文输入法兼容粘贴 & 剪贴板零污染**：底层调用 Windows 原生 `SendInput` 发送 `Ctrl+V`（绕开拼音候选框不吞字不乱码），自动标记屏蔽 Win11 剪贴板历史，并在 0.3 秒后自动恢复你原本复制的剪贴板内容。
- **多模型后端一键切换**：
  - **`bailian`（默认）**：阿里云百炼 `qwen-audio-3.1-asr-flash`（批处理模式），原生传入 System Prompt 与个人词库热词实现去口癖润色。
  - **`gemini`**：官方 `google-genai` SDK，默认使用最新快速模型 **`gemini-helium`**（已替换弃用的 `gemini-2.5-flash`），一步将音频与 System Prompt 发送完成听写与润色；也可在配置中改为专用听写模型 `gemini-transcribe-1`。
  - **`deepseek`**：先调用 DeepSeek `/v1/tools/asr` 获取逐字稿，智能润色模式下当字数超过 `15` 字时自动调用 `deepseek-chat` 执行去口癖、改口修正与标点润色。
- **现代侧边栏可视化设置界面**：双击托盘图标（或右键 → **打开设置窗口…**）即可通过卡片切换模型后端、填写各平台 API Key、配置上下文感知与个人词库、一键预览悬浮条效果及开关 Windows 开机自启，点击“保存并生效”即时生效。
- **容错缓存与系统托盘**：每次有效录音先原子缓存至 `temp/last_recording.wav`，断网或接口波动时保留音频并弹出 Windows 通知，通过右下角托盘菜单随时**重试上次转写**、切换后端、切换“智能润色 / 忠实逐字”模式或编辑配置。

---

## 项目目录结构

```text
VoiceType/
├── main.py                  # 主程序入口（单实例锁、生命周期、状态机协调）
├── config.py                # 配置加载、保存、.env 密钥解析与 PyInstaller 路径适配
├── hotkey.py                # 全局按住说话快捷键监听器（防连发、忽略注入键、可选按键拦截）
├── recorder.py              # 16kHz 单声道 16-bit PCM WAV 录音与实时音量电平采集
├── context_reader.py        # Windows UIA 上下文读取 + 近期转写滚动记忆 + 隐私黑名单
├── clipboard_paste.py       # Win32 剪贴板安全备份恢复 + SendInput 稳定 Ctrl+V
├── ui.py                    # UpdateLayeredWindow 玻璃拟态悬浮胶囊、winsound 提示音、pystray 托盘
├── settings_ui.py           # 现代侧边栏可视化设置窗口（接口卡片、密钥、上下文、词库、预览）
├── startup.py               # Windows shell:startup 开机自启快捷方式管理
├── assets/voicetype.ico     # 应用与快捷方式图标
├── transcriber/
│   ├── __init__.py          # 统一接口导出与工厂函数 create_transcriber
│   ├── base.py              # 抽象基类 Transcriber、Prompt 构造与词库注入
│   ├── bailian.py           # 阿里云百炼 qwen-audio-3.1-asr-flash 后端
│   ├── gemini.py            # Google GenAI SDK (gemini-helium / gemini-transcribe-1) 后端
│   └── deepseek.py          # DeepSeek /v1/tools/asr + >15字 deepseek-chat 润色后端
├── tests/
│   └── test_core.py         # 核心模块单元测试
├── config.example.yaml      # 示例配置文件（首次运行自动复制为 config.yaml）
├── .env.example             # 环境变量密钥模板
├── requirements.txt         # Python 依赖清单
└── .gitignore               # 排除 .env、config.yaml、temp/ 等敏感与临时文件
```

---

## 1. Windows 依赖安装步骤

建议使用 **Python 3.10 ~ 3.12**（Windows 64 位）：

```powershell
# 1. 进入项目目录
cd d:\语音转文字软件

# 2. 创建并激活虚拟环境
python -m venv .venv
.\.venv\Scripts\Activate.ps1

# 3. 安装依赖（sounddevice 轮子已自带 PortAudio，无需额外安装驱动）
pip install -r requirements.txt
```

> 若 PowerShell 提示禁止执行脚本，可先在当前会话执行：
> `Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass`

---

## 2. 各平台 API Key 配置说明

程序支持两种方式读取密钥（优先级：`config.yaml` 中直接填写 > `.env` 文件 > 系统环境变量），**推荐将密钥写在 `.env` 中**以免误提交：

1. 复制 `.env.example` 为 `.env`，以及复制 `config.example.yaml` 为 `config.yaml`（直接运行 `python main.py` 也会自动生成 `config.yaml`）。
2. 按需填入你准备使用的平台 API Key（无需全部填写）：

| 后端 `provider` | 环境变量名 | 默认模型 | 获取地址 |
| :--- | :--- | :--- | :--- |
| `bailian`（默认） | `DASHSCOPE_API_KEY` | `qwen-audio-3.1-asr-flash` | [阿里云百炼控制台](https://bailian.console.aliyun.com/) |
| `gemini` | `GEMINI_API_KEY` | `gemini-helium`（替代已弃用 `gemini-2.5-flash`） | [Google AI Studio](https://aistudio.google.com/apikey) |
| `deepseek` | `DEEPSEEK_API_KEY` | `/v1/tools/asr` + `deepseek-chat` | [DeepSeek 开放平台](https://platform.deepseek.com/api_keys) |

`.env` 示例：

```dotenv
DASHSCOPE_API_KEY=sk-xxxxxxxxxxxxxxxx
GEMINI_API_KEY=AIzaSyxxxxxxxxxxxxxxxx
DEEPSEEK_API_KEY=sk-xxxxxxxxxxxxxxxx
```

### 常用个性化配置（`config.yaml`）

- **修改快捷键**：将 `hotkey: alt_r` 改为 `f2`、`f8`、`ctrl_r`、`caps_lock` 或组合键 `ctrl+alt`。单键模式下建议保持 `suppress_hotkey: true`，可防止右 Alt 误激活应用菜单栏或 F2 触发文件重命名。
- **增补个人词库**：在 `custom_vocabulary` 列表中直接添加你的项目名、技术术语、人名等。
- **自定义润色风格**：直接编辑 `system_prompt` 字段；修改保存后在托盘右键点击 **“重新加载配置”** 即可即时生效，无需重启。
- **关闭轻提示音**：将 `sound_feedback.enabled` 设为 `false`。

---

## 3. 启动运行

```powershell
python main.py
```

启动后软件会最小化常驻在 Windows 右下角系统托盘：
- **按住快捷键**（默认右 `Alt`）开始说话，屏幕底部浮现极简深色胶囊 `正在聆听…`；
- **松开快捷键**后胶囊变为 `正在转写…`，转写润色完毕自动无感粘贴到当前光标位置，并在 0.3 秒后恢复原剪贴板；
- **右键点击托盘图标**：可随时切换模型后端、切换“智能润色 / 忠实逐字”模式、重试上次转写、打开/重载配置或退出程序。

---

## 4. 使用 PyInstaller 打包为无黑框 `.exe`

安装打包工具：

```powershell
pip install pyinstaller
```

在项目根目录执行打包命令（PowerShell）：

```powershell
pyinstaller --noconsole --onefile --name VoiceType `
  --icon "assets/voicetype.ico" `
  --add-data "config.example.yaml;." `
  --hidden-import "pystray._win32" `
  --hidden-import "pynput.keyboard._win32" `
  --hidden-import "pynput.mouse._win32" `
  --hidden-import "PIL._tkinter_finder" `
  --hidden-import "comtypes.stream" `
  --collect-all "sounddevice" `
  --collect-all "_sounddevice_data" `
  --collect-data "certifi" `
  main.py
```

打包完成后会生成 `dist\VoiceType.exe`：
1. 将 `dist\VoiceType.exe` 放到你想长期存放的独立文件夹（例如 `D:\Tools\VoiceType\`）。
2. 将你的 `.env` 和 `config.yaml` 放在与 `VoiceType.exe` **同一目录**下（首次直接双击运行也会自动在该目录生成 `config.yaml` 与 `temp/`）。

> **小贴士**：若你经常在“以管理员身份运行”的软件（如管理员终端、任务管理器）中使用语音输入，可右键 `VoiceType.exe` -> 属性 -> 兼容性 -> 勾选“以管理员身份运行此程序”（Windows UIPI 机制不允许普通权限进程向管理员权限窗口发送 `SendInput` 按键）。

---

## 5. 设置 Windows 开机自启（`shell:startup`）

1. 右键 `VoiceType.exe` -> **创建快捷方式**（Windows 11 可先点“显示更多选项”）。
2. 右键该快捷方式 -> **属性** -> 确认 **起始位置（Start in）** 指向 `VoiceType.exe` 所在文件夹（例如 `D:\Tools\VoiceType`），点击确定。
3. 按 `Win + R` 打开“运行”对话框，输入：
   ```text
   shell:startup
   ```
   回车打开当前用户的启动文件夹。
4. 将刚创建的 `VoiceType.exe` 快捷方式拖入该文件夹，下次开机登录 Windows 即自动静默驻留托盘。

---

## 6. Android 原生版（`android/`，深度适配 VIVO OriginOS）

项目内同时包含原生 Kotlin + Jetpack Compose 编写的 Android 客户端（详见 [android/README.md](android/README.md)）：

- **点进任意输入框自动弹出悬浮语音球**：采用极简通透半透明大图标悬浮球，录音态提供声波动画与超大「■ 结束」按钮；收起键盘或返回桌面自动隐藏，长按 0.5 秒可临时收起。
- **直接写入光标所在输入框**：多级焦点定位（兼容微信、QQ、备忘录、浏览器等），优先通过 `ACTION_SET_TEXT` 光标位置无损拼接与 `ACTION_PASTE` 直接上屏，并支持屏幕上下文同音词纠偏。
- **独立悬浮窗架构与 VIVO 防墓碑冻结保活**：悬浮窗与核心录音引擎归软件自身独立控制（`TYPE_APPLICATION_OVERLAY`），内置 `isAccessibilityTool` 辅助工具身份认证、`1×1` 全透明穿透保活锚点、多任务隐藏防一键清理、通知监听双通道协同保活、首页与设置页直白可控的「全局语音输入总开关」与「无障碍被关闭后自动马上续上」独立开关。
- **本地构建 APK**：
  ```powershell
  cd android
  .\gradlew.bat assembleDebug
  ```
- **可选 ADB 永久自愈激活**：连接 USB 调试后可运行根目录的 `一键开启VIVO无障碍永久自愈.bat` 授予 `WRITE_SECURE_SETTINGS`，实现系统偷关无障碍后 0.1 秒自动恢复（随时可在软件设置中一键开关）。
