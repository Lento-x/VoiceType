# VoiceType 2.0.4

在 Windows、Android 手机和平板上用语音输入文字。录音结束后，VoiceType 将音频发给你选定的服务，收到结果后尝试粘贴到原输入框。语音识别需要网络和你自己的 API 密钥。

> **Windows 快捷键升级**　可录制键盘组合或直接绑定鼠标侧键。已用 XMBC 映射 F8 时，保留键盘 F8，鼠标侧键选“未设置”。[查看两种设置方式](docs/Windows快捷键.md)

**[下载 Windows x64](https://github.com/Lento-x/VoiceType/releases/download/v2.0.4/VoiceType.exe)** · **[下载安卓手机和平板通用 APK](https://github.com/Lento-x/VoiceType/releases/download/v2.0.4/VoiceType-Android.apk)** · [离线界面预览](https://github.com/Lento-x/VoiceType/releases/download/v2.0.4/VoiceType-Preview.html) · [v2.0.4 发行说明与校验文件](https://github.com/Lento-x/VoiceType/releases/tag/v2.0.4)

支持自动填入三家内置供应商的接口、获取和搜索模型，也可以新增兼容供应商。Android 还可在首页试说、核对无障碍连接和重新转写历史录音。

## 2.0.4 的录音历史与长录音

超过两分钟的录音会自动分段转写。遇到网络中断、余额不足等问题，可以从录音历史找回原音，处理好问题后再试。

- **找录音**　Windows 双击托盘图标，在设置左侧选择“录音历史”，也可从托盘右键菜单直接打开。安卓手机和平板进入“首页 → 本地记录 → 录音历史”。可按日期、时长和结果找录音，或勾选“只看未完成”。
- **重新转写**　核对当前供应商，选择一条录音点“转写”。这次只发送所选原音和已保存的转写设置，不附带原输入框文字。成功后文字直接复制到剪贴板，无需切回原窗口。删除确认默认保留，失败或剪贴板写入出错时保留原音。日常快捷键和悬浮球听写仍然自动输入，无额外确认。
- **连续说话**　默认一次最长 10 分钟，Windows 可在“快捷键与录音”调整。旧版默认 120 秒随升级改为 600 秒，其他自定义值保留。录音结束后先保存完整 WAV，按停顿拆成每段不超过 110 秒的音频。全部识别完成后合并输入，DeepSeek 智能模式对合并的文字统一润色。中途失败不会粘贴半篇稿子，手动重试会重新识别整条录音，可能再次计费。
- **保存与清理**　最近 50 条成功录音自动轮换，失败、空结果和未完成录音不参与轮换。默认每分钟约 1.92 MB，两分钟约 3.84 MB。50 条两分钟的录音共约 192 MB，未完成的录音另计。可在历史中试听、导出 WAV 或单独删除。建议及时导出重要录音，定期清理不需要的原音。安卓另保留最近 50 条文字备份。

## 转写与录音设置

- **Windows 按住说话** 在“快捷键与录音”中选择、输入或录制键盘快捷键，可另选一个鼠标侧键。默认允许第三方软件模拟匹配的快捷键启动麦克风，可在此关闭。VoiceType 自己发送的 Ctrl+V 始终不会启动录音。

- **Windows 找回转写** 先按 **Win + V** 开启系统剪贴板历史，再进入“快捷键与录音 → 自动粘贴”，取消勾选“排除剪贴板历史记录”并保存。每次转写成功后，即使切换了窗口，程序也会请求 Windows 将文字加入本机历史。
- **Windows 快速开麦** 默认开启。在“快捷键与录音”里可关闭。支持的共享设备会预先打开停止状态的输入流，按下快捷键才开始采样。设备不可用时会尝试按需打开。若切换耳机后异常，可关闭快速开麦再试。
- **Windows 提示音** 进入“悬浮条与声音”调整“起止音量”，默认 20%。点击“试听起止音”可以先听效果，不开麦、不改变系统音量。失败提示音仍由“播放提示音”总开关控制。
- **Android 悬浮球** 按下时准备音频设备，松手确认轻触后开始采集。拖动、长按或取消会释放准备好的设备。保留触觉反馈设置，关闭悬浮球及录音按钮的额外点击声。
- **模型设置** 刷新提示预留固定位置，网络返回时保持输入框位置与已选模型。Windows 先打开模型页，首次切换到其他页面时再加载相应控件。

<p align="center">
  <img src="assets/preview/windows.png" alt="Windows 模型与密钥设置" width="68%">
  <img src="assets/preview/phone.png" alt="Android 手机录音与悬浮条" width="21%">
</p>

## 先用起来

从上方链接下载对应的程序。自行构建时，按下方步骤可以把两个程序放入 `release/`。Windows 版运行后会在程序同目录保存个人配置、录音和转写文字。分享时请单独发送程序文件或使用 GitHub Release 附件，避免泄露密钥和录音。

| 平台 | 第一次配置 | 日常输入 | 未自动输入时 |
| --- | --- | --- | --- |
| Windows 10 / 11 | 运行 `VoiceType.exe`，双击托盘图标，进入“模型与密钥” | 在输入框按住右 Alt 说话，松开后等候转写 | 从“录音历史”复制文字或重试，已启用系统历史时也可按 Win + V |
| Android 8.0 及以上 | 安装统一的 `VoiceType-Android.apk`，打开“权限”和“模型”页 | 点进输入框，点悬浮球开始，再点“结束” | 点“重试”，或从“首页 → 本地记录 → 转写备份”复制 |

下载 `VoiceType-Preview.html` 后用浏览器打开，可离线查看 49 个视图。每个平台的第一张图展示录音历史。升级步骤、测试条件和已知限制见[使用与验收](验收记录.md)。

- **Windows 更新** 建议先从托盘退出旧版，保留旧程序的副本，再将新版 EXE 放到原来的程序目录。原来的 `config.yaml`、`.env`、`temp/` 和 `recordings/` 留在原处。直接在空目录运行会使用该目录自己的配置。
- **Android 更新** v2.0.4 的版本代码为 6，沿用 v2.0.3 签名。请覆盖安装，升级后打开一次 VoiceType，查看无障碍是否已连接。请勿为降级而卸载或清除存储，以免丢失私有设置与转写记录。签名、后台运行、vivo / iQOO 和可选的电脑授权见 [Android 使用说明](android/README.md)。

<details>
<summary>查看 Android 平板的双栏布局</summary>

![Android 平板的语音输入、试说与本地记录](assets/preview/tablet.png)

</details>

## 从哪里调整体验

Windows 设置窗口支持 `Ctrl+1` 至 `Ctrl+5` 切换页面、`Ctrl+S` 保存和 `Esc` 关闭。修改后直接切换页面会保留草稿。

| 设置页 | 可以修改的内容 |
| --- | --- |
| 模型与密钥 | 选择服务和模式、填写或暂时显示密钥、调整模型和高级接口参数 |
| 快捷键与录音 | 键盘与鼠标快捷键、按键拦截、模拟输入、录音设备、快速开麦、时长限制、剪贴板选项和开机自启 |
| 上下文与词库 | 屏幕文字、近期转写、字数上限、隐私黑名单及个人词库 |
| 润色提示词 | 分别调整智能润色和忠实逐字的提示，支持恢复默认 |
| 悬浮条与声音 | 位置、不透明度、音量波形、提示音开关、起止音量与试听、悬浮条预览 |

默认按住不足 0.4 秒会丢弃。Windows 也可以在托盘右键菜单中切换服务、模式、上下文和启动设置窗口。你可以在窗口里选用 `f2`、`f8`、`ctrl_r` 等单键或 `ctrl+alt` 等组合。使用单键时可启用拦截，以减少快捷键同时触发前台应用菜单的情况。

### Windows 用 Win + V 找回转写

默认排除剪贴板历史。若想在切换窗口、输入框变化或自动粘贴失败时找回文字，按以下步骤开启。

1. 在 Windows 按 **Win + V**，如果提示未开启，先开启剪贴板历史记录。
2. 打开 VoiceType 的“快捷键与录音 → 自动粘贴”，取消勾选“排除剪贴板历史记录”，点“保存并生效”。
3. 转写完成后，在要输入的位置按 **Win + V** 选择文字。正常上屏、切换窗口、输入框变化或重试后没有原目标时，程序都会请求保存成功转写的文字。失去原目标时不会向新窗口发出粘贴按键。

手动从录音历史发起转写时，文字会留在当前剪贴板，可直接按 **Ctrl + V**。日常听写的自动粘贴仍会尝试恢复原剪贴板，并保留这期间你新复制的内容。用 **Ctrl + V** 不一定能粘贴刚才的转写。VoiceType 会要求 Windows 将转写保留在本机并禁止跨设备同步。勾回“排除剪贴板历史记录”后，后续转写将再次排除，已有历史不会被删除。

如果 Windows 关闭了历史记录、剪贴板一直被占用或原内容无法安全备份，历史里可能没有本次转写。未自动粘贴的文字可从右下角托盘右键菜单选择“复制未上屏的转写”。若识别失败，则用“重试上次转写”。

## 选用转写服务

| 服务 | Windows 密钥变量 | 本项目预设及处理方式 |
| --- | --- | --- |
| [阿里云百炼](https://bailian.console.aliyun.com/) | `DASHSCOPE_API_KEY` 或 `BAILIAN_API_KEY` | Windows 默认选用百炼。按模型选择 Qwen Audio 原生接口或 ASR 兼容接口，支持配置二段润色 |
| [DeepSeek](https://platform.deepseek.com/api_keys) | `DEEPSEEK_API_KEY` | Android 默认选用 DeepSeek。先取得逐字稿，智能模式可用对话模型润色。默认无上下文时超过 15 字才润色 |
| [Google Gemini](https://aistudio.google.com/apikey) | `GEMINI_API_KEY` 或 `GOOGLE_API_KEY` | 可选择多模态或专用听写模型，例如项目内预设的 `gemini-helium` 和 `gemini-transcribe-1` |

只需配置实际使用的服务。表中为程序预设，账号能否调用相应模型和接口取决于服务端。智能润色可去除口头禅、纠正中途改口并整理标点。需要保留原话时选择忠实逐字。若单独的二段润色失败，程序会尽量保留已经得到的逐字稿。

### 获取、搜索和切换模型

1. 在 Windows 的“模型与密钥”或 Android 的“模型”页选择供应商。三家内置服务各自预填名称、接口和候选模型。展开“接口与高级参数”可以查看地址或恢复官方接口。密钥由你提供。
2. 选中已保存密钥的供应商时，应用会在后台获取模型列表。新填或修改密钥、地址后点“刷新模型”。刷新只查询目录，不上传录音。结果缓存在本次设置会话中。换了密钥或地址，旧列表就不能继续用于新配置。
3. Windows 可展开模型框，或点“搜索”，也可在模型框中按 `Ctrl+F`。上下方向键移动，回车选用，`Esc` 取消。Android 点模型框右侧箭头搜索或选择。列表中“优先匹配”按服务端能力和名称估计用途，“其他模型”保留不易判断的条目。“内置候选”来自软件预设。刷新不会替你改选模型。
4. 如果服务不提供模型列表、网络暂时不可用或目录没有列全，直接输入供应商提供的模型 ID。点“保存并生效”后使用。模型出现在目录里并不能保证账号已获授权、接口匹配或有剩余额度。

| 供应商 | 默认地址 | 可选内容 |
| --- | --- | --- |
| DeepSeek | `https://api.deepseek.com` | [听写接口](https://api-docs.deepseek.com/zh-cn/guides/asr/)固定。智能模式从[模型目录](https://api-docs.deepseek.com/zh-cn/api/list-models/)选择润色模型 |
| 阿里云百炼 | `https://dashscope.aliyuncs.com/compatible-mode/v1` | [查询模型](https://help.aliyun.com/zh/model-studio/list-models)时按同地域地址读取。语音与可选的二段润色分别选择 |
| Google Gemini | `https://generativelanguage.googleapis.com` | 从[模型列表](https://aistudio.google.com/api-reference/models/list-models)选择支持音频输入与文字输出的模型 |

### 新增兼容供应商

点“＋ 新增供应商”，填写便于识别的名称、可信的 HTTPS 接口、独立密钥和语音模型。可保存多家，支持改名、切换和确认后移除。Windows 托盘菜单也会列出这些服务。移除后需要保存才会更新本机配置，服务端的 API 密钥仍然存在。

- 填写服务方给出的基础地址，例如 `https://speech.example.com/v1`。也可粘贴完整的转写或对话地址，程序会选中对应音频接口。只填写 `https://speech.example.com` 时自动补 `/v1`。若服务不使用版本前缀，填写 `https://speech.example.com/` 或完整接口。保留网关原有的路径前缀。不要在地址里附带账号、密钥或查询参数。
- 使用 Bearer 密钥和兼容的 [模型列表](https://platform.openai.com/docs/api-reference/models/list)。[文件转写](https://platform.openai.com/docs/api-reference/audio/createTranscription)向 `/audio/transcriptions` 提交 WAV 文件和模型 ID，读取 JSON 中的 `text`。如果服务直接支持音频消息，选择[多模态对话](https://developers.openai.com/api/reference/resources/chat/subresources/completions/methods/create)，通过 `/chat/completions` 发送 `input_audio`。只有文本对话能力的服务不能直接听写。
- 可选的二段润色使用同一地址和密钥调用文本对话模型。需要原样保留逐字稿时选择“忠实逐字”。录音或等待过程中如更改接收录音的服务，请核对目标后再手动重试。

Windows 会先读取 `config.yaml` 的密钥字段。留空时优先读取同目录的 `.env`，再尝试系统环境变量。也可以填写形如 `${MY_API_KEY}` 的占位符。可按 `.env.example` 新建 `.env`，只填需要的密钥。手动修改文件后，从托盘选择“重新加载配置”。程序不会把环境变量里的密钥自动抄到配置文件中。

## 数据如何处理

- 在设置里手动填写的 Windows 密钥会以明文保存在本地配置，Android 密钥在应用私有设置中。请勿分享真实配置、录音、备份或带密钥的截图。自定义接口地址只使用自己信任的服务。
- 开启上下文纠错后，会在开始录音时尝试读取相关可访问文字，并结合近期转写作为纠错参考。根据模式、模型和设置，音频、文本、提示词或个人词库会发给所选服务。敏感内容建议先关闭上下文，并核对黑名单。自绘输入框有时无法提供可靠的密码标记。
- Windows 将每条原音和对应的转写结果保存在配置旁的 `recordings/` 目录中，不加密。旧版 `temp/last_recording.wav` 仍可从历史中打开。请不要分享整个目录。粘贴前核对目标窗口和可识别的原生控件。开启 UI Automation 读取并取得控件标识时，还会复查该标识和密码属性。标识变化或复查超时、原剪贴板无法安全备份时，可以从托盘手动复制转写。粘贴时若检测到新的复制操作，会保留新内容。系统权限差异、远程桌面和部分编辑器可能限制粘贴。
- Android 的转写备份最多 50 条，可以逐条复制或确认后全部清空。原音历史存放在应用私有的 `noBackupFilesDir/recordings/`，与文字备份分开管理，卸载或清除应用数据会删除两者。详见 [Android 说明](android/README.md)。

## 本地开发与测试

Windows 推荐使用 64 位 Python 3.11 及以上版本。此版本使用 Python 3.14 构建。以下命令在项目根目录的 PowerShell 运行，无需更改脚本执行策略。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe tests\run_isolated.py
.\.venv\Scripts\python.exe main.py
```

`run_isolated.py` 在单独的非交互桌面运行测试。无法隔离系统剪贴板时会跳过该项实测，保留模拟竞争场景。最后一条命令用于正式启动应用，会注册全局快捷键。只做离线依赖检查时改用 `main.py --self-test`。

### 构建 Windows 单文件版

先从托盘退出正在使用的 VoiceType。下列命令将程序写入 `release/VoiceType.exe`，构建中间文件留在 `build/`。源码运行和单文件版各自读取同目录下的配置。

```powershell
.\.venv\Scripts\python.exe -m pip install pyinstaller
.\.venv\Scripts\python.exe -m PyInstaller --noconsole --onefile --name VoiceType `
  --distpath "release" --specpath "build" `
  --icon "$PWD\assets\voicetype.ico" --version-file "$PWD\assets\windows-version.txt" `
  --add-data "$PWD\config.example.yaml;." --hidden-import "pystray._win32" `
  --hidden-import "pynput.keyboard._win32" --hidden-import "pynput.mouse._win32" `
  --hidden-import "PIL._tkinter_finder" --hidden-import "comtypes.stream" `
  --collect-submodules "comtypes" --collect-all "sounddevice" `
  --collect-all "_sounddevice_data" --collect-data "certifi" main.py
.\.venv\Scripts\python.exe tests\verify_windows.py
```

请用构建 EXE 的同一 Python 环境运行校验脚本。它会核对系统文件属性、程序版本与 Android 版本，逐一比对打包的项目字节码和配置模板，并单独运行 EXE 的离线自检。附加 `--archive-only` 可只检查归档。Android 构建、单测和打包核对见 [Android 本地构建](android/README.md#本地构建)。

### 主要源码

- `main.py` 协调录音、转写、目标检查和托盘。输入链路分别在 `hotkey.py`、`recorder.py`、`context_reader.py`、`clipboard_paste.py` 和 `transcriber/`。
- `config.py` 管理配置和密钥来源，`startup.py` 处理开机自启。Windows 设置和悬浮条分别在 `settings_ui.py`、`settings_widgets.py`、`ui.py`。`provider_catalog.py` 负责模型目录，`settings_providers.py` 和 `settings_model_picker.py` 管理供应商表单及搜索。
- `android/app/src/main/kotlin/com/voicetype/android/` 包含 Android 页面、服务、录音、存储和接口。无障碍服务与后台连接的维护要点见 [Android 说明](android/README.md#维护后台服务时)。
