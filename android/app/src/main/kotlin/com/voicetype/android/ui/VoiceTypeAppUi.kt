package com.voicetype.android.ui

import android.Manifest
import android.os.Build
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ColumnScope
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.NavigationBar
import androidx.compose.material3.NavigationBarItem
import androidx.compose.material3.NavigationBarItemDefaults
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.OutlinedTextFieldDefaults
import androidx.compose.material3.Scaffold
import androidx.compose.material3.SnackbarHost
import androidx.compose.material3.SnackbarHostState
import androidx.compose.material3.Surface
import androidx.compose.material3.Switch
import androidx.compose.material3.SwitchDefaults
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.text.input.VisualTransformation
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleEventObserver
import androidx.lifecycle.compose.LocalLifecycleOwner
import com.voicetype.android.data.DefaultPrompts
import com.voicetype.android.data.ProviderType
import com.voicetype.android.data.SettingsRepository
import com.voicetype.android.data.TranscribeMode
import com.voicetype.android.data.TranscriptRecord
import com.voicetype.android.data.TranscriptionHistory
import com.voicetype.android.data.VoiceTypeConfig
import com.voicetype.android.service.VoiceRecordingService
import com.voicetype.android.service.VoiceTypeAccessibilityService
import com.voicetype.android.service.VoiceTypeEngine
import com.voicetype.android.ui.theme.CanvasBg
import com.voicetype.android.ui.theme.CardSurface
import com.voicetype.android.ui.theme.HairlineBorder
import com.voicetype.android.ui.theme.InputBorder
import com.voicetype.android.ui.theme.Obsidian
import com.voicetype.android.ui.theme.ReadyGreenBg
import com.voicetype.android.ui.theme.ReadyGreenFg
import com.voicetype.android.ui.theme.SoftSurface
import com.voicetype.android.ui.theme.TextMuted
import com.voicetype.android.ui.theme.TextPrimary
import com.voicetype.android.ui.theme.TextSecondary
import com.voicetype.android.ui.theme.WarnAmberBg
import com.voicetype.android.ui.theme.WarnAmberBorder
import com.voicetype.android.ui.theme.WarnAmberFg
import com.voicetype.android.util.AppDiagnostics
import com.voicetype.android.util.PermissionHelper
import com.voicetype.android.util.PermissionSnapshot
import kotlinx.coroutines.launch

private fun mainHandlerRefreshAfterSwitch(onRefresh: () -> Unit) {
    onRefresh()
    android.os.Handler(android.os.Looper.getMainLooper()).postDelayed({ onRefresh() }, 400L)
}

@Composable
fun VoiceTypeRootScreen(repo: SettingsRepository) {
    val context = LocalContext.current
    val lifecycleOwner = LocalLifecycleOwner.current
    val snackbarHostState = remember { SnackbarHostState() }
    val scope = rememberCoroutineScope()

    val config by repo.config.collectAsState()
    val serviceConnected by VoiceTypeAccessibilityService.isConnected.collectAsState()
    val lastStatusNote by VoiceTypeEngine.lastStatusNote.collectAsState()
    val diagLogs by AppDiagnostics.logs.collectAsState()
    val historyRecords by TranscriptionHistory.records.collectAsState()
    var permStatus by remember { mutableStateOf(PermissionHelper.inspect(context)) }
    var activeTab by remember { mutableIntStateOf(0) }
    var detectedFreezeRecovery by remember { mutableStateOf(false) }
    var sawDisconnectedInForeground by remember { mutableStateOf(false) }

    fun refreshPermissions(allowStartKeepAlive: Boolean = false) {
        val snap = PermissionHelper.inspect(context)
        if (snap.isWakingFromFreeze) {
            detectedFreezeRecovery = true
        }
        if (!snap.accessibilityServiceBound && lifecycleOwner.lifecycle.currentState.isAtLeast(Lifecycle.State.RESUMED)) {
            sawDisconnectedInForeground = true
        } else if (snap.accessibilityServiceBound && sawDisconnectedInForeground) {
            detectedFreezeRecovery = true
            sawDisconnectedInForeground = false
        }
        permStatus = snap
        // 仅在总开关开启时拉起后台常驻服务
        if (allowStartKeepAlive && repo.current.masterEnabled) {
            VoiceRecordingService.startKeepAliveFromForeground(context)
        }
    }

    // 每次从系统设置返回 App 自动重新体检全部权限，并在前台拉起静默常驻保活服务
    DisposableEffect(lifecycleOwner, serviceConnected) {
        val isResumed = lifecycleOwner.lifecycle.currentState.isAtLeast(Lifecycle.State.RESUMED)
        refreshPermissions(allowStartKeepAlive = isResumed)
        val observer = LifecycleEventObserver { _, event ->
            if (event == Lifecycle.Event.ON_PAUSE) {
                sawDisconnectedInForeground = false
            } else if (event == Lifecycle.Event.ON_RESUME) {
                refreshPermissions(allowStartKeepAlive = true)
            }
        }
        lifecycleOwner.lifecycle.addObserver(observer)
        onDispose { lifecycleOwner.lifecycle.removeObserver(observer) }
    }

    val micLauncher = rememberLauncherForActivityResult(
        ActivityResultContracts.RequestPermission()
    ) { granted ->
        refreshPermissions(allowStartKeepAlive = true)
        if (!granted) {
            scope.launch { snackbarHostState.showSnackbar("未授予录音权限，如已被永久拒绝请点“应用详情”手动开启") }
        }
    }

    val notifLauncher = rememberLauncherForActivityResult(
        ActivityResultContracts.RequestPermission()
    ) {
        refreshPermissions(allowStartKeepAlive = true)
    }

    Scaffold(
        containerColor = CanvasBg,
        snackbarHost = { SnackbarHost(snackbarHostState) },
        bottomBar = {
            Column {
                HorizontalDivider(color = HairlineBorder, thickness = 1.dp)
                NavigationBar(containerColor = CardSurface, tonalElevation = 0.dp) {
                    val tabs = listOf(
                        "权限与试说",
                        "接口与密钥",
                        "上下文与高级",
                    )
                    tabs.forEachIndexed { index, label ->
                        NavigationBarItem(
                            selected = activeTab == index,
                            onClick = { activeTab = index },
                            icon = {
                                val badge = when (index) {
                                    0 -> if (permStatus.coreRequiredGranted) "✓" else "!"
                                    1 -> if (config.hasApiKey()) "✓" else "•"
                                    else -> "≡"
                                }
                                Box(
                                    modifier = Modifier
                                        .size(24.dp)
                                        .clip(CircleShape)
                                        .background(if (activeTab == index) Obsidian else SoftSurface),
                                    contentAlignment = Alignment.Center,
                                ) {
                                    Text(
                                        text = badge,
                                        color = if (activeTab == index) Color.White else TextSecondary,
                                        fontSize = 12.sp,
                                        fontWeight = FontWeight.Bold,
                                    )
                                }
                            },
                            label = {
                                Text(
                                    text = label,
                                    fontSize = 12.sp,
                                    fontWeight = if (activeTab == index) FontWeight.SemiBold else FontWeight.Normal,
                                )
                            },
                            colors = NavigationBarItemDefaults.colors(
                                selectedIconColor = Obsidian,
                                selectedTextColor = TextPrimary,
                                unselectedIconColor = TextMuted,
                                unselectedTextColor = TextMuted,
                                indicatorColor = Color.Transparent,
                            ),
                        )
                    }
                }
            }
        },
    ) { innerPadding ->
        // 平板大屏横竖屏适配：居中最大宽度 720dp，手机端保持全宽，平板横屏不拉伸变形
        Box(
            modifier = Modifier
                .fillMaxSize()
                .padding(innerPadding),
            contentAlignment = Alignment.TopCenter,
        ) {
            Box(
                modifier = Modifier
                    .widthIn(max = 720.dp)
                    .fillMaxSize()
            ) {
            when (activeTab) {
                0 -> PermissionsAndSandboxTab(
                    permStatus = permStatus,
                    config = config,
                    lastStatusNote = lastStatusNote,
                    diagLogs = diagLogs,
                    historyRecords = historyRecords,
                    onCopyHistory = { text ->
                        try {
                            val cm = context.getSystemService(android.content.Context.CLIPBOARD_SERVICE) as android.content.ClipboardManager
                            cm.setPrimaryClip(android.content.ClipData.newPlainText("VoiceType", text))
                            scope.launch { snackbarHostState.showSnackbar("已复制到剪贴板，可直接粘贴") }
                        } catch (_: Throwable) {
                        }
                    },
                    detectedFreezeRecovery = detectedFreezeRecovery,
                    onToggleMasterService = { enabled ->
                        VoiceTypeEngine.setMasterEnabled(context, enabled)
                        mainHandlerRefreshAfterSwitch(
                            onRefresh = { refreshPermissions(allowStartKeepAlive = enabled) },
                        )
                        scope.launch {
                            snackbarHostState.showSnackbar(
                                if (enabled) {
                                    "已开启全局语音输入：后台保活与防关闭自动恢复已生效"
                                } else {
                                    "已彻底关闭语音输入与后台常驻（不会再自动重开无障碍）"
                                }
                            )
                        }
                    },
                    onRequestMic = { micLauncher.launch(Manifest.permission.RECORD_AUDIO) },
                    onOpenA11y = { PermissionHelper.openAccessibilitySettings(context) },
                    onOpenAppDetails = { PermissionHelper.openAppDetailsSettings(context) },
                    onOpenOverlay = { PermissionHelper.openOverlaySettings(context) },
                    onRequestNotif = {
                        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
                            notifLauncher.launch(Manifest.permission.POST_NOTIFICATIONS)
                        } else {
                            PermissionHelper.openNotificationSettings(context)
                        }
                    },
                    onRequestBattery = { PermissionHelper.requestIgnoreBatteryOptimizations(context) },
                    onOpenNotifListener = { PermissionHelper.openNotificationListenerSettings(context) },
                    onToggleHideRecents = { hide ->
                        repo.update { it.copy(hideFromRecents = hide) }
                        PermissionHelper.applyExcludeFromRecents(context, hide)
                        scope.launch {
                            snackbarHostState.showSnackbar(
                                if (hide) "已开启隐藏多任务卡片（一键清理不会误杀本软件）" else "已恢复在最近任务列表中显示卡片"
                            )
                        }
                    },
                    onToggleAutoReconnect = { autoOn ->
                        repo.update { it.copy(autoReconnectAccessibility = autoOn) }
                        if (autoOn && repo.current.masterEnabled) {
                            com.voicetype.android.util.AccessibilityAutoHealer.ensureAccessibilityEnabledIfPermitted(
                                context,
                                forceNow = true,
                            )
                            mainHandlerRefreshAfterSwitch { refreshPermissions(allowStartKeepAlive = true) }
                        }
                        scope.launch {
                            snackbarHostState.showSnackbar(
                                if (autoOn) {
                                    "已开启「无障碍自动马上续上」：被系统关掉也会在 0.1 秒内自动重开"
                                } else {
                                    "已关闭「无障碍自动马上续上」：现在去系统关无障碍不会再自动重开了"
                                }
                            )
                        }
                    },
                    onOpenVivoHighPower = { PermissionHelper.openVivoHighPowerSettings(context) },
                    onOpenVivoBg = { PermissionHelper.openVivoBackgroundSettings(context) },
                    onUpdateVivoChecklist = { hp, auto, lock ->
                        repo.update {
                            it.copy(
                                vivoHighPowerConfirmed = hp,
                                vivoAutoStartConfirmed = auto,
                                vivoTaskLockedConfirmed = lock,
                            )
                        }
                    },
                    onGoApiTab = { activeTab = 1 },
                    onToggleKeepAlways = { checked ->
                        repo.update { it.copy(keepFloatingAlwaysVisible = checked) }
                        scope.launch {
                            snackbarHostState.showSnackbar(
                                if (checked) "悬浮条已设为常驻显示（不再自动收起）" else "悬浮条已恢复为点进输入框时自动弹出"
                            )
                        }
                    },
                    onSummonNow = {
                        if (!VoiceTypeEngine.summonManually()) {
                            scope.launch { snackbarHostState.showSnackbar("请先开启悬浮窗权限或无障碍服务") }
                        }
                    },
                )
                1 -> ProviderAndKeysTab(
                    config = config,
                    onSave = { updated ->
                        repo.update { updated }
                        scope.launch { snackbarHostState.showSnackbar("接口与密钥已保存并即时生效") }
                    },
                )
                else -> ContextAndAdvancedTab(
                    config = config,
                    autoHealAuthorized = permStatus.autoHealAuthorized,
                    onToggleMasterImmediate = { enabled ->
                        VoiceTypeEngine.setMasterEnabled(context, enabled)
                        mainHandlerRefreshAfterSwitch { refreshPermissions(allowStartKeepAlive = enabled) }
                        scope.launch {
                            snackbarHostState.showSnackbar(
                                if (enabled) "已开启全局语音输入常驻服务" else "已彻底停用语音输入与无障碍服务"
                            )
                        }
                    },
                    onToggleAutoReconnectImmediate = { autoOn ->
                        repo.update { it.copy(autoReconnectAccessibility = autoOn) }
                        if (autoOn && repo.current.masterEnabled) {
                            com.voicetype.android.util.AccessibilityAutoHealer.ensureAccessibilityEnabledIfPermitted(
                                context,
                                forceNow = true,
                            )
                            mainHandlerRefreshAfterSwitch { refreshPermissions(allowStartKeepAlive = true) }
                        }
                        scope.launch {
                            snackbarHostState.showSnackbar(
                                if (autoOn) "已开启：无障碍被关后会自动马上续上" else "已关闭：不再自动续上无障碍"
                            )
                        }
                    },
                    onSave = { updated ->
                        repo.update { updated }
                        scope.launch { snackbarHostState.showSnackbar("上下文与高级设置已保存并生效") }
                    },
                )
            }
            }
        }
    }
}

// ============================================================================
// Tab 1: 权限实时体检、VIVO 逐步指引 & 内置沙盒试说框
// ============================================================================

@Composable
private fun PermissionsAndSandboxTab(
    permStatus: PermissionSnapshot,
    config: VoiceTypeConfig,
    lastStatusNote: String,
    diagLogs: List<String>,
    historyRecords: List<TranscriptRecord>,
    onCopyHistory: (String) -> Unit,
    detectedFreezeRecovery: Boolean,
    onToggleMasterService: (Boolean) -> Unit,
    onRequestMic: () -> Unit,
    onOpenA11y: () -> Unit,
    onOpenAppDetails: () -> Unit,
    onOpenOverlay: () -> Unit,
    onRequestNotif: () -> Unit,
    onRequestBattery: () -> Unit,
    onOpenNotifListener: () -> Unit,
    onToggleHideRecents: (Boolean) -> Unit,
    onToggleAutoReconnect: (Boolean) -> Unit,
    onOpenVivoHighPower: () -> Unit,
    onOpenVivoBg: () -> Unit,
    onUpdateVivoChecklist: (Boolean, Boolean, Boolean) -> Unit,
    onGoApiTab: () -> Unit,
    onToggleKeepAlways: (Boolean) -> Unit,
    onSummonNow: () -> Unit,
) {
    var sandboxText by remember { mutableStateOf("") }
    var showRestrictedGuide by remember(permStatus.accessibilityEnabled) {
        mutableStateOf(!permStatus.accessibilityEnabled)
    }

    Column(
        modifier = Modifier
            .fillMaxSize()
            .verticalScroll(rememberScrollState())
            .padding(horizontal = 16.dp, vertical = 14.dp),
        verticalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        // 顶部品牌标题
        Row(
            modifier = Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.SpaceBetween,
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Column {
                Text("VoiceType", fontSize = 22.sp, fontWeight = FontWeight.Bold, color = TextPrimary)
                Text("Android 无障碍语音输入悬浮条", fontSize = 12.sp, color = TextMuted)
            }
            StatusPill(
                text = if (!config.masterEnabled) "已手动停用" else "${permStatus.grantedCount}/${permStatus.totalCount} 已就绪",
                ready = config.masterEnabled && permStatus.coreRequiredGranted && permStatus.batteryOptimizationIgnored,
            )
        }

        // 最显眼的第一卡片：全局语音输入与后台自愈总开关（一键开启 / 一键彻底关闭）
        Surface(
            color = if (config.masterEnabled) Obsidian else CardSurface,
            shape = RoundedCornerShape(16.dp),
            border = BorderStroke(1.5.dp, if (config.masterEnabled) Obsidian else InputBorder),
            modifier = Modifier.fillMaxWidth(),
        ) {
            Column(modifier = Modifier.padding(horizontal = 16.dp, vertical = 14.dp)) {
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.SpaceBetween,
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Column(modifier = Modifier.weight(1f).padding(end = 12.dp)) {
                        Row(verticalAlignment = Alignment.CenterVertically) {
                            Text(
                                text = "全局语音输入总开关",
                                fontSize = 17.sp,
                                fontWeight = FontWeight.Bold,
                                color = if (config.masterEnabled) Color.White else TextPrimary,
                            )
                            Spacer(Modifier.width(8.dp))
                            Surface(
                                color = if (config.masterEnabled) Color(0xFF10B981) else SoftSurface,
                                shape = RoundedCornerShape(999.dp),
                            ) {
                                Text(
                                    text = if (config.masterEnabled) "运行中" else "已关闭",
                                    fontSize = 11.sp,
                                    fontWeight = FontWeight.SemiBold,
                                    color = if (config.masterEnabled) Color.White else TextSecondary,
                                    modifier = Modifier.padding(horizontal = 8.dp, vertical = 2.dp),
                                )
                            }
                        }
                        Spacer(Modifier.height(6.dp))
                        Text(
                            text = if (config.masterEnabled) {
                                "已开启：点进任意软件输入框即弹出语音球；后台常驻与“无障碍被系统关闭后自动恢复”正在守护。不想用时直接关掉此开关即可。"
                            } else {
                                "已彻底停用：已收起语音球、撤下常驻通知并关闭无障碍服务，后台绝不会再自动恢复重开。打开此开关即可一键恢复运行。"
                            },
                            fontSize = 12.sp,
                            lineHeight = 18.sp,
                            color = if (config.masterEnabled) Color(0xFFD4D4D8) else TextSecondary,
                        )
                    }
                    Switch(
                        checked = config.masterEnabled,
                        onCheckedChange = onToggleMasterService,
                        colors = SwitchDefaults.colors(
                            checkedThumbColor = Obsidian,
                            checkedTrackColor = Color.White,
                            uncheckedThumbColor = Color.White,
                            uncheckedTrackColor = InputBorder,
                        ),
                    )
                }
            }
        }

        // 若检测到用户误开了系统的「无障碍快捷方式悬浮球」，立刻置顶高优提醒！
        if (permStatus.accessibilityShortcutEnabled) {
            Surface(
                color = WarnAmberBg,
                shape = RoundedCornerShape(14.dp),
                border = BorderStroke(1.5.dp, WarnAmberFg.copy(alpha = 0.55f)),
                modifier = Modifier.fillMaxWidth(),
            ) {
                Column(modifier = Modifier.padding(14.dp)) {
                    Text(
                        text = "⚠ 检测到误开了系统「无障碍快捷方式悬浮按钮」",
                        color = WarnAmberFg,
                        fontWeight = FontWeight.Bold,
                        fontSize = 14.sp,
                    )
                    Spacer(Modifier.height(5.dp))
                    Text(
                        text = "系统自带的“快捷方式”会在桌面一直挂一个半透明圆球，且点击/长按它会直接把无障碍总开关关掉！\n" +
                            "解决：点击下方按钮进入「VoiceType 输入框感知服务」，保持最上方【开启服务】打开，把下方的【快捷方式】关掉即可。",
                        color = TextPrimary,
                        fontSize = 12.sp,
                        lineHeight = 18.sp,
                    )
                    Spacer(Modifier.height(8.dp))
                    Button(
                        onClick = onOpenA11y,
                        shape = RoundedCornerShape(9.dp),
                        colors = ButtonDefaults.buttonColors(containerColor = Obsidian),
                    ) {
                        Text("去关闭「快捷方式」（保留总开关）", fontSize = 12.sp)
                    }
                }
            }
        }

        // 若检测到刚刚从 VIVO 墓碑冻结中唤醒重连（打开 App 一秒后无障碍自动从关变开），直接给出精准原因！
        val vivoAllConfirmed = config.vivoHighPowerConfirmed &&
            config.vivoAutoStartConfirmed &&
            config.vivoTaskLockedConfirmed
        if (config.masterEnabled && (detectedFreezeRecovery || permStatus.isWakingFromFreeze) && !vivoAllConfirmed) {
            Surface(
                color = WarnAmberBg,
                shape = RoundedCornerShape(14.dp),
                border = BorderStroke(1.5.dp, WarnAmberFg.copy(alpha = 0.55f)),
                modifier = Modifier.fillMaxWidth(),
            ) {
                Column(modifier = Modifier.padding(14.dp)) {
                    Text(
                        text = "已定位原因：VIVO 墓碑机制刚才冻结了后台进程",
                        color = WarnAmberFg,
                        fontWeight = FontWeight.Bold,
                        fontSize = 14.sp,
                    )
                    Spacer(Modifier.height(4.dp))
                    Text(
                        text = "你刚刚看到“无障碍显示关闭，点开软件滑两下又自己打开了”，是因为无障碍权限其实没丢，但退到后台后被 VIVO 自家的省电/墓碑机制冻住了进程，打开软件才解冻重连。\n" +
                            "只需按下方「VIVO 防墓碑冻结必做 3 步」放行一次，以后退到后台就永远不会再断连！",
                        color = TextPrimary,
                        fontSize = 12.sp,
                        lineHeight = 18.sp,
                    )
                }
            }
        }

        // 总览体检横幅
        val allReady = permStatus.coreRequiredGranted && config.hasApiKey()
        Surface(
            color = if (allReady) ReadyGreenBg else WarnAmberBg,
            shape = RoundedCornerShape(14.dp),
            border = BorderStroke(1.dp, if (allReady) ReadyGreenFg.copy(alpha = 0.25f) else WarnAmberBorder),
            modifier = Modifier.fillMaxWidth(),
        ) {
            Column(modifier = Modifier.padding(14.dp)) {
                Text(
                    text = if (allReady) {
                        "已准备就绪，点进任意输入框才会弹出语音球，离开即自动隐藏"
                    } else {
                        "还有必要配置未完成，请按下方清单逐项开启"
                    },
                    color = if (allReady) ReadyGreenFg else WarnAmberFg,
                    fontWeight = FontWeight.SemiBold,
                    fontSize = 14.sp,
                )
                Spacer(Modifier.height(4.dp))
                Text(
                    text = if (allReady) {
                        "当前接口：${config.provider.displayName} · ${config.mode.displayName}。悬浮窗已独立归属软件自身控制。"
                    } else {
                        "核心必需：1) 麦克风  2) 无障碍输入框感知（勿勾快捷方式）  3) 悬浮窗权限  4) API Key。"
                    },
                    color = TextSecondary,
                    fontSize = 12.sp,
                    lineHeight = 18.sp,
                )
                if (!config.hasApiKey()) {
                    Spacer(Modifier.height(8.dp))
                    OutlinedButton(
                        onClick = onGoApiTab,
                        shape = RoundedCornerShape(10.dp),
                        border = BorderStroke(1.dp, Obsidian),
                    ) {
                        Text("去填写 ${config.provider.displayName} API Key", color = TextPrimary, fontSize = 12.sp)
                    }
                }
            }
        }

        // 权限清单卡片
        SectionCard(
            title = "权限体检与一键开启",
            subtitle = "缺失的权限已标为黄色，点击按钮直达对应系统设置，返回后自动刷新状态",
        ) {
            PermissionRow(
                title = "1. 麦克风录音权限（必需）",
                desc = "用于录制 16kHz 语音并发送给大模型转写",
                granted = permStatus.recordAudio,
                actionLabel = "去授权",
                onAction = onRequestMic,
            )

            HorizontalDivider(color = HairlineBorder, modifier = Modifier.padding(vertical = 10.dp))

            PermissionRow(
                title = "2. 无障碍输入框感知（必需）",
                desc = if (permStatus.isWakingFromFreeze) {
                    "正在从后台冻结中自动唤醒重连（约 1 秒）…"
                } else {
                    "仅用于感知光标进入输入框并写入文字。注意：只开最上方总开关，勿开下方的“快捷方式/悬浮按钮”"
                },
                granted = permStatus.accessibilityEnabled,
                actionLabel = "前往开启",
                onAction = onOpenA11y,
            )

            // VIVO / Android 13+ 受限制设置专门指引
            Spacer(Modifier.height(8.dp))
            Surface(
                color = SoftSurface,
                shape = RoundedCornerShape(10.dp),
                modifier = Modifier.fillMaxWidth(),
            ) {
                Column(modifier = Modifier.padding(11.dp)) {
                    Row(
                        modifier = Modifier
                            .fillMaxWidth()
                            .clickable { showRestrictedGuide = !showRestrictedGuide },
                        horizontalArrangement = Arrangement.SpaceBetween,
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        Text(
                            text = "VIVO / Android 13+ 无障碍开关变灰无法点？",
                            fontSize = 12.sp,
                            fontWeight = FontWeight.SemiBold,
                            color = TextPrimary,
                        )
                        Text(
                            text = if (showRestrictedGuide) "收起" else "展开",
                            fontSize = 12.sp,
                            color = TextMuted,
                        )
                    }
                    if (showRestrictedGuide) {
                        Spacer(Modifier.height(6.dp))
                        Text(
                            text = "自打包 APK 首次开无障碍会被系统“受限制的设置”保护拦住，两步解锁：\n" +
                                "① 点击下方「打开应用详情」→ 点右上角 ⋮ → 选择「允许受限制的设置」并验证锁屏密码；\n" +
                                "② 再点「前往无障碍设置」→ 已下载应用 → 打开「VoiceType 输入框感知服务」（注意：只开最上方总开关，不要勾选下方的“快捷方式”）。",
                            fontSize = 12.sp,
                            color = TextSecondary,
                            lineHeight = 18.sp,
                        )
                        Spacer(Modifier.height(8.dp))
                        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                            OutlinedButton(
                                onClick = onOpenAppDetails,
                                shape = RoundedCornerShape(9.dp),
                                border = BorderStroke(1.dp, InputBorder),
                            ) {
                                Text("① 打开应用详情", fontSize = 12.sp, color = TextPrimary)
                            }
                            Button(
                                onClick = onOpenA11y,
                                shape = RoundedCornerShape(9.dp),
                                colors = ButtonDefaults.buttonColors(containerColor = Obsidian),
                            ) {
                                Text("② 前往无障碍设置", fontSize = 12.sp)
                            }
                        }
                    }
                }
            }

            HorizontalDivider(color = HairlineBorder, modifier = Modifier.padding(vertical = 10.dp))

            PermissionRow(
                title = "3. 独立悬浮窗权限（必需）",
                desc = "让悬浮语音球由软件自身独立控制显示与隐藏，与无障碍开关彻底解耦",
                granted = permStatus.overlayAllowed,
                actionLabel = "去开启",
                onAction = onOpenOverlay,
            )

            HorizontalDivider(color = HairlineBorder, modifier = Modifier.padding(vertical = 10.dp))

            PermissionRow(
                title = "4. 常驻通知权限（必需 · 防墓碑冻结）",
                desc = "必须开启！VIVO 系统只有看到通知栏有可见常驻通知，才不会把后台服务当闲置进程冻住",
                granted = permStatus.notificationsAllowed,
                actionLabel = "去授权",
                onAction = onRequestNotif,
            )

            HorizontalDivider(color = HairlineBorder, modifier = Modifier.padding(vertical = 10.dp))

            PermissionRow(
                title = "5. 安卓电池优化白名单（必需）",
                desc = "解除安卓基础省电休眠限制（VIVO 机型还需继续完成下方 VIVO 专属 3 步）",
                granted = permStatus.batteryOptimizationIgnored,
                actionLabel = "加入白名单",
                onAction = onRequestBattery,
            )
        }

        // 李跳跳「哆啦百宝袋」同款三重保活武器库
        SectionCard(
            title = "李跳跳同款「保活百宝袋」（防 VIVO 杀无障碍）",
            subtitle = "已内置 isAccessibilityTool 辅助认证与无障碍自身前台化；配合以下两项可彻底挡住清理与冻结",
        ) {
            SettingSwitchRow(
                label = "1. 多任务隐藏后台卡片（防一键清理 ✕ 误杀）",
                checked = config.hideFromRecents,
                onCheckedChange = onToggleHideRecents,
            )
            Text(
                text = "开启后退出软件不会留在多任务列表里被顺手划掉；想再进设置页只需点桌面图标或下拉通知栏常驻条。",
                fontSize = 11.sp,
                color = TextMuted,
                lineHeight = 16.sp,
            )

            HorizontalDivider(color = HairlineBorder, modifier = Modifier.padding(vertical = 10.dp))

            PermissionRow(
                title = "2. 双服务协同防冻结（通知使用权保活）",
                desc = "强烈推荐！绝不读取任何通知内容，仅向系统多建立一条常驻系统连接并支持自动重绑，让 VIVO 冻不住进程",
                granted = permStatus.notificationListenerEnabled,
                actionLabel = "去开启",
                onAction = onOpenNotifListener,
            )

            HorizontalDivider(color = HairlineBorder, modifier = Modifier.padding(vertical = 10.dp))

            Row(
                modifier = Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.SpaceBetween,
            ) {
                Column(modifier = Modifier.weight(1f).padding(end = 10.dp)) {
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        Text(
                            "3. 无障碍被关闭后自动马上续上",
                            fontSize = 13.sp,
                            fontWeight = FontWeight.SemiBold,
                            color = TextPrimary,
                        )
                        Spacer(Modifier.width(6.dp))
                        StatusPill(
                            text = when {
                                !permStatus.autoHealAuthorized -> "需电脑激活"
                                config.autoReconnectAccessibility -> "已开启自动续上"
                                else -> "已关闭自动续上"
                            },
                            ready = permStatus.autoHealAuthorized && config.autoReconnectAccessibility,
                        )
                    }
                    Spacer(Modifier.height(3.dp))
                    Text(
                        text = if (!permStatus.autoHealAuthorized) {
                            "手机连电脑运行一次「一键开启VIVO无障碍永久自愈.bat」即可解锁此自动续上能力。"
                        } else if (config.autoReconnectAccessibility) {
                            "当前开启：只要无障碍被 VIVO 系统（或手动）关掉，软件会在 0.1 秒内自动把无障碍重新续上。若你想去系统设置里手动关掉无障碍，先把此开关关掉即可！"
                        } else {
                            "当前已关闭：软件不会再自动把无障碍续上，你可以随时去系统设置里自由开关无障碍。"
                        },
                        fontSize = 11.sp,
                        color = TextMuted,
                        lineHeight = 16.sp,
                    )
                }
                Switch(
                    checked = config.autoReconnectAccessibility,
                    onCheckedChange = onToggleAutoReconnect,
                    enabled = permStatus.autoHealAuthorized,
                    colors = SwitchDefaults.colors(
                        checkedThumbColor = Color.White,
                        checkedTrackColor = Obsidian,
                        uncheckedThumbColor = Color.White,
                        uncheckedTrackColor = InputBorder,
                    ),
                )
            }
        }

        // VIVO / iQOO 手机和平板专属防墓碑冻结独立卡片（重点突出，不再折叠隐藏！）
        SectionCard(
            title = "VIVO / iQOO 手机和平板防冻结必做 3 步",
            subtitle = "安卓上面的“5/5”管不到 OriginOS 自家的墓碑冻结！下面 3 项只需设一次，无障碍就能永久常驻后台",
        ) {
            VivoStepRow(
                title = "① 允许后台高耗电（最关键！）",
                desc = "跳转后找到 VoiceType（若跳到应用详情则点「电量/电池 → 后台耗电管理」），改为「允许后台高耗电」",
                confirmed = config.vivoHighPowerConfirmed,
                jumpLabel = "去设高耗电",
                onJump = onOpenVivoHighPower,
                onToggleConfirm = {
                    onUpdateVivoChecklist(
                        !config.vivoHighPowerConfirmed,
                        config.vivoAutoStartConfirmed,
                        config.vivoTaskLockedConfirmed,
                    )
                },
            )

            HorizontalDivider(color = HairlineBorder, modifier = Modifier.padding(vertical = 10.dp))

            VivoStepRow(
                title = "② 开启「自启动」与「关联启动」",
                desc = "跳转后（或在应用详情 → 权限 → 所有权限），把 VoiceType 的「自启动」和「关联启动」都打开",
                confirmed = config.vivoAutoStartConfirmed,
                jumpLabel = "去开自启动",
                onJump = onOpenVivoBg,
                onToggleConfirm = {
                    onUpdateVivoChecklist(
                        config.vivoHighPowerConfirmed,
                        !config.vivoAutoStartConfirmed,
                        config.vivoTaskLockedConfirmed,
                    )
                },
            )

            HorizontalDivider(color = HairlineBorder, modifier = Modifier.padding(vertical = 10.dp))

            VivoStepRow(
                title = "③ 多任务卡片下拉「锁定（加小锁）」",
                desc = "屏幕底部上滑停住进入最近任务 → 找到 VoiceType 卡片往下拉（或点卡片右上角）→ 点「锁定」出现小锁图标",
                confirmed = config.vivoTaskLockedConfirmed,
                jumpLabel = null,
                onJump = {},
                onToggleConfirm = {
                    onUpdateVivoChecklist(
                        config.vivoHighPowerConfirmed,
                        config.vivoAutoStartConfirmed,
                        !config.vivoTaskLockedConfirmed,
                    )
                },
            )
        }

        // 内置即时试说验证框
        SectionCard(
            title = "内置试说框（点进去即可测试弹窗）",
            subtitle = "点进输入框后，键盘上方会浮现半透明黑色大麦克风圆球，点一下开始说，再点「■ 结束」直接写入输入框",
        ) {
            OutlinedTextField(
                value = sandboxText,
                onValueChange = { sandboxText = it },
                modifier = Modifier
                    .fillMaxWidth()
                    .height(110.dp),
                placeholder = {
                    Text(
                        "点这里激活文本框 → 点键盘上方半透明大麦克风开始说 → 点大号「■ 结束」直接写入…",
                        fontSize = 13.sp,
                        color = TextMuted,
                    )
                },
                colors = OutlinedTextFieldDefaults.colors(
                    focusedBorderColor = Obsidian,
                    unfocusedBorderColor = InputBorder,
                    focusedContainerColor = CardSurface,
                    unfocusedContainerColor = CardSurface,
                ),
                shape = RoundedCornerShape(10.dp),
            )
            Spacer(Modifier.height(8.dp))
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.SpaceBetween,
                verticalAlignment = Alignment.CenterVertically,
            ) {
                OutlinedButton(
                    onClick = onSummonNow,
                    shape = RoundedCornerShape(9.dp),
                    border = BorderStroke(1.dp, InputBorder),
                ) {
                    Text("手动呼出悬浮球", fontSize = 12.sp, color = TextPrimary)
                }
                if (sandboxText.isNotEmpty()) {
                    TextButton(onClick = { sandboxText = "" }) {
                        Text("清空内容", color = TextSecondary, fontSize = 12.sp)
                    }
                }
            }
            Spacer(Modifier.height(4.dp))
            SettingSwitchRow(
                label = "调试选项：无视输入框焦点、强制一直显示悬浮球（日常请关闭）",
                checked = config.keepFloatingAlwaysVisible,
                onCheckedChange = onToggleKeepAlways,
            )
            if (lastStatusNote.isNotBlank()) {
                Spacer(Modifier.height(6.dp))
                Text(
                    text = lastStatusNote,
                    fontSize = 11.sp,
                    color = TextMuted,
                )
            }
        }

        // 最近转写防丢失备份记录（每说一段都自动本地留档，一键复制随时找回）
        var showHistory by remember { mutableStateOf(false) }
        Surface(
            color = CardSurface,
            shape = RoundedCornerShape(14.dp),
            border = BorderStroke(1.dp, HairlineBorder),
            modifier = Modifier.fillMaxWidth(),
        ) {
            Column(modifier = Modifier.padding(horizontal = 14.dp, vertical = 12.dp)) {
                Row(
                    modifier = Modifier
                        .fillMaxWidth()
                        .clickable { showHistory = !showHistory },
                    horizontalArrangement = Arrangement.SpaceBetween,
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Text(
                        text = "最近转写备份（${historyRecords.size} 条 · 防丢失随时复制）",
                        fontSize = 13.sp,
                        fontWeight = FontWeight.SemiBold,
                        color = TextPrimary,
                    )
                    Text(
                        text = if (showHistory) "收起" else "展开",
                        fontSize = 12.sp,
                        color = TextMuted,
                    )
                }
                if (showHistory) {
                    Spacer(Modifier.height(8.dp))
                    if (historyRecords.isEmpty()) {
                        Text("还没有转写记录，每次语音转写完会自动备份在这里", fontSize = 11.sp, color = TextMuted)
                    } else {
                        Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                            historyRecords.take(15).forEach { rec ->
                                Surface(
                                    color = SoftSurface,
                                    shape = RoundedCornerShape(10.dp),
                                    modifier = Modifier.fillMaxWidth(),
                                ) {
                                    Column(modifier = Modifier.padding(10.dp)) {
                                        Row(
                                            modifier = Modifier.fillMaxWidth(),
                                            horizontalArrangement = Arrangement.SpaceBetween,
                                            verticalAlignment = Alignment.CenterVertically,
                                        ) {
                                            Text(rec.timeLabel, fontSize = 11.sp, color = TextMuted)
                                            TextButton(
                                                onClick = { onCopyHistory(rec.text) },
                                                contentPadding = androidx.compose.foundation.layout.PaddingValues(horizontal = 8.dp, vertical = 2.dp),
                                            ) {
                                                Text("复制这段", fontSize = 12.sp, color = TextPrimary, fontWeight = FontWeight.SemiBold)
                                            }
                                        }
                                        Text(
                                            text = rec.text,
                                            fontSize = 12.sp,
                                            color = TextSecondary,
                                            lineHeight = 18.sp,
                                        )
                                    }
                                }
                            }
                            Row(
                                modifier = Modifier.fillMaxWidth(),
                                horizontalArrangement = Arrangement.End,
                            ) {
                                TextButton(onClick = { TranscriptionHistory.clear() }) {
                                    Text("清空备份", fontSize = 11.sp, color = TextMuted)
                                }
                            }
                        }
                    }
                }
            }
        }

        // 运行状态与诊断日志（默认折叠，异常时方便排查）
        var showDiagLogs by remember { mutableStateOf(diagLogs.any { it.contains("⚠") || it.contains("异常") }) }
        Surface(
            color = CardSurface,
            shape = RoundedCornerShape(14.dp),
            border = BorderStroke(1.dp, HairlineBorder),
            modifier = Modifier.fillMaxWidth(),
        ) {
            Column(modifier = Modifier.padding(horizontal = 14.dp, vertical = 12.dp)) {
                Row(
                    modifier = Modifier
                        .fillMaxWidth()
                        .clickable { showDiagLogs = !showDiagLogs },
                    horizontalArrangement = Arrangement.SpaceBetween,
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Text(
                        text = "运行状态日志（${diagLogs.size} 条）",
                        fontSize = 13.sp,
                        fontWeight = FontWeight.SemiBold,
                        color = TextPrimary,
                    )
                    Text(
                        text = if (showDiagLogs) "收起" else "展开",
                        fontSize = 12.sp,
                        color = TextMuted,
                    )
                }
                if (showDiagLogs) {
                    Spacer(Modifier.height(8.dp))
                    if (diagLogs.isEmpty()) {
                        Text("暂无运行日志", fontSize = 11.sp, color = TextMuted)
                    } else {
                        Surface(
                            color = SoftSurface,
                            shape = RoundedCornerShape(8.dp),
                            modifier = Modifier.fillMaxWidth(),
                        ) {
                            Text(
                                text = diagLogs.takeLast(12).joinToString("\n"),
                                fontSize = 11.sp,
                                color = TextSecondary,
                                lineHeight = 16.sp,
                                modifier = Modifier.padding(10.dp),
                            )
                        }
                        Row(
                            modifier = Modifier.fillMaxWidth(),
                            horizontalArrangement = Arrangement.End,
                        ) {
                            TextButton(onClick = { AppDiagnostics.clear() }) {
                                Text("清空日志", fontSize = 11.sp, color = TextMuted)
                            }
                        }
                    }
                }
            }
        }

        Spacer(Modifier.height(8.dp))
    }
}

@Composable
private fun VivoStepRow(
    title: String,
    desc: String,
    confirmed: Boolean,
    jumpLabel: String?,
    onJump: () -> Unit,
    onToggleConfirm: () -> Unit,
) {
    Column(modifier = Modifier.fillMaxWidth()) {
        Row(
            modifier = Modifier.fillMaxWidth(),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.SpaceBetween,
        ) {
            Row(verticalAlignment = Alignment.CenterVertically, modifier = Modifier.weight(1f)) {
                Text(title, fontSize = 13.sp, fontWeight = FontWeight.SemiBold, color = TextPrimary)
                Spacer(Modifier.width(6.dp))
                StatusPill(text = if (confirmed) "已确认" else "待设置", ready = confirmed)
            }
        }
        Spacer(Modifier.height(4.dp))
        Text(desc, fontSize = 11.sp, color = TextSecondary, lineHeight = 16.sp)
        Spacer(Modifier.height(8.dp))
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            if (jumpLabel != null) {
                Button(
                    onClick = onJump,
                    shape = RoundedCornerShape(9.dp),
                    colors = ButtonDefaults.buttonColors(containerColor = Obsidian),
                    contentPadding = androidx.compose.foundation.layout.PaddingValues(horizontal = 12.dp, vertical = 6.dp),
                ) {
                    Text(jumpLabel, fontSize = 12.sp)
                }
            }
            OutlinedButton(
                onClick = onToggleConfirm,
                shape = RoundedCornerShape(9.dp),
                border = BorderStroke(1.dp, if (confirmed) ReadyGreenFg else InputBorder),
                contentPadding = androidx.compose.foundation.layout.PaddingValues(horizontal = 12.dp, vertical = 6.dp),
            ) {
                Text(
                    text = if (confirmed) "✓ 已设好" else "我已设好",
                    fontSize = 12.sp,
                    color = if (confirmed) ReadyGreenFg else TextPrimary,
                )
            }
        }
    }
}

@Composable
private fun PermissionRow(
    title: String,
    desc: String,
    granted: Boolean,
    actionLabel: String,
    onAction: () -> Unit,
) {
    Row(
        modifier = Modifier.fillMaxWidth(),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.SpaceBetween,
    ) {
        Column(modifier = Modifier.weight(1f).padding(end = 10.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Text(title, fontSize = 13.sp, fontWeight = FontWeight.SemiBold, color = TextPrimary)
                Spacer(Modifier.width(6.dp))
                StatusPill(text = if (granted) "已开启" else "未开启", ready = granted)
            }
            Spacer(Modifier.height(3.dp))
            Text(desc, fontSize = 11.sp, color = TextMuted, lineHeight = 16.sp)
        }

        if (!granted) {
            Button(
                onClick = onAction,
                shape = RoundedCornerShape(9.dp),
                colors = ButtonDefaults.buttonColors(containerColor = Obsidian),
                contentPadding = androidx.compose.foundation.layout.PaddingValues(horizontal = 12.dp, vertical = 6.dp),
            ) {
                Text(actionLabel, fontSize = 12.sp)
            }
        }
    }
}

// ============================================================================
// Tab 2: 模型接口与 API Key 设置
// ============================================================================

@Composable
private fun ProviderAndKeysTab(
    config: VoiceTypeConfig,
    onSave: (VoiceTypeConfig) -> Unit,
) {
    var provider by remember(config) { mutableStateOf(config.provider) }
    var mode by remember(config) { mutableStateOf(config.mode) }
    var deepseekKey by remember(config) { mutableStateOf(config.deepseekApiKey) }
    var deepseekMinChars by remember(config) { mutableStateOf(config.deepseekPolishMinChars.toString()) }
    var deepseekBaseUrl by remember(config) { mutableStateOf(config.deepseekBaseUrl) }

    var bailianKey by remember(config) { mutableStateOf(config.bailianApiKey) }
    var bailianModel by remember(config) { mutableStateOf(config.bailianModel) }
    var bailianBaseUrl by remember(config) { mutableStateOf(config.bailianBaseUrl) }
    var bailianPolishModel by remember(config) { mutableStateOf(config.bailianPolishModel) }

    var geminiKey by remember(config) { mutableStateOf(config.geminiApiKey) }
    var geminiModel by remember(config) { mutableStateOf(config.geminiModel) }

    var showSecret by remember { mutableStateOf(false) }

    Column(
        modifier = Modifier
            .fillMaxSize()
            .verticalScroll(rememberScrollState())
            .padding(horizontal = 16.dp, vertical = 14.dp),
        verticalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        Text("模型接口与密钥", fontSize = 20.sp, fontWeight = FontWeight.Bold, color = TextPrimary)

        // 1. 后端选择卡片
        SectionCard(title = "选择默认语音后端", subtitle = "点击切换当前使用的转写与润色平台") {
            Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                ProviderType.entries.forEach { p ->
                    val selected = provider == p
                    val hasKey = when (p) {
                        ProviderType.DEEPSEEK -> deepseekKey.isNotBlank()
                        ProviderType.BAILIAN -> bailianKey.isNotBlank()
                        ProviderType.GEMINI -> geminiKey.isNotBlank()
                    }
                    Row(
                        modifier = Modifier
                            .fillMaxWidth()
                            .clip(RoundedCornerShape(11.dp))
                            .background(if (selected) SoftSurface else CardSurface)
                            .border(
                                width = if (selected) 1.5.dp else 1.dp,
                                color = if (selected) Obsidian else HairlineBorder,
                                shape = RoundedCornerShape(11.dp),
                            )
                            .clickable { provider = p }
                            .padding(horizontal = 13.dp, vertical = 11.dp),
                        horizontalArrangement = Arrangement.SpaceBetween,
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        Column(modifier = Modifier.weight(1f)) {
                            Row(verticalAlignment = Alignment.CenterVertically) {
                                Text(p.displayName, fontWeight = FontWeight.SemiBold, fontSize = 14.sp, color = TextPrimary)
                                Spacer(Modifier.width(8.dp))
                                Text(p.tag, fontSize = 11.sp, color = TextMuted)
                            }
                            Text(p.subtitle, fontSize = 12.sp, color = TextSecondary)
                        }
                        StatusPill(text = if (hasKey) "已填密钥" else "待填密钥", ready = hasKey)
                    }
                }
            }
        }

        // 2. 转写模式切换
        SectionCard(title = "转写模式", subtitle = "决定是否自动去除口癖、修正中途改口与润色标点") {
            Row(modifier = Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                TranscribeMode.entries.forEach { m ->
                    val selected = mode == m
                    Box(
                        modifier = Modifier
                            .weight(1f)
                            .clip(RoundedCornerShape(10.dp))
                            .background(if (selected) Obsidian else SoftSurface)
                            .clickable { mode = m }
                            .padding(vertical = 10.dp),
                        contentAlignment = Alignment.Center,
                    ) {
                        Text(
                            text = m.displayName,
                            color = if (selected) Color.White else TextSecondary,
                            fontWeight = FontWeight.SemiBold,
                            fontSize = 13.sp,
                        )
                    }
                }
            }
        }

        // 3. 当前选中后端的密钥与模型配置
        SectionCard(
            title = "${provider.displayName} 密钥与参数",
            subtitle = "密钥仅保存在本机应用私有存储中，不会上传到第三方服务器",
        ) {
            when (provider) {
                ProviderType.DEEPSEEK -> {
                    SecretField(
                        label = "DeepSeek API Key",
                        value = deepseekKey,
                        onValueChange = { deepseekKey = it },
                        showSecret = showSecret,
                        onToggleShow = { showSecret = !showSecret },
                        placeholder = "sk-...",
                    )
                    Spacer(Modifier.height(10.dp))
                    OutlinedTextField(
                        value = deepseekMinChars,
                        onValueChange = { deepseekMinChars = it.filter { ch -> ch.isDigit() } },
                        label = { Text("无上下文时触发润色字数阈值（默认 15）") },
                        keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number),
                        singleLine = true,
                        modifier = Modifier.fillMaxWidth(),
                        shape = RoundedCornerShape(10.dp),
                    )
                    Spacer(Modifier.height(8.dp))
                    OutlinedTextField(
                        value = deepseekBaseUrl,
                        onValueChange = { deepseekBaseUrl = it },
                        label = { Text("API 地址（一般保持默认）") },
                        singleLine = true,
                        modifier = Modifier.fillMaxWidth(),
                        shape = RoundedCornerShape(10.dp),
                    )
                }
                ProviderType.BAILIAN -> {
                    SecretField(
                        label = "阿里云百炼 DashScope API Key",
                        value = bailianKey,
                        onValueChange = { bailianKey = it },
                        showSecret = showSecret,
                        onToggleShow = { showSecret = !showSecret },
                        placeholder = "sk-...",
                    )
                    Spacer(Modifier.height(10.dp))
                    OutlinedTextField(
                        value = bailianModel,
                        onValueChange = { bailianModel = it },
                        label = { Text("模型名（推荐 qwen3-asr-flash 或 qwen-audio-3.1-asr-flash）") },
                        singleLine = true,
                        modifier = Modifier.fillMaxWidth(),
                        shape = RoundedCornerShape(10.dp),
                    )
                    Spacer(Modifier.height(6.dp))
                    Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        listOf("qwen3-asr-flash", "qwen-audio-3.1-asr-flash").forEach { preset ->
                            PresetChip(text = preset, selected = bailianModel == preset) { bailianModel = preset }
                        }
                    }
                    Spacer(Modifier.height(8.dp))
                    OutlinedTextField(
                        value = bailianPolishModel,
                        onValueChange = { bailianPolishModel = it },
                        label = { Text("可选二段润色模型（如 qwen-turbo，留空则一步完成）") },
                        singleLine = true,
                        modifier = Modifier.fillMaxWidth(),
                        shape = RoundedCornerShape(10.dp),
                    )
                    Spacer(Modifier.height(8.dp))
                    OutlinedTextField(
                        value = bailianBaseUrl,
                        onValueChange = { bailianBaseUrl = it },
                        label = { Text("百炼 Base URL") },
                        singleLine = true,
                        modifier = Modifier.fillMaxWidth(),
                        shape = RoundedCornerShape(10.dp),
                    )
                }
                ProviderType.GEMINI -> {
                    SecretField(
                        label = "Google Gemini API Key",
                        value = geminiKey,
                        onValueChange = { geminiKey = it },
                        showSecret = showSecret,
                        onToggleShow = { showSecret = !showSecret },
                        placeholder = "AIza...",
                    )
                    Spacer(Modifier.height(10.dp))
                    OutlinedTextField(
                        value = geminiModel,
                        onValueChange = { geminiModel = it },
                        label = { Text("Gemini 模型名（推荐 gemini-helium）") },
                        singleLine = true,
                        modifier = Modifier.fillMaxWidth(),
                        shape = RoundedCornerShape(10.dp),
                    )
                    Spacer(Modifier.height(6.dp))
                    Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        listOf("gemini-helium", "gemini-transcribe-1").forEach { preset ->
                            PresetChip(text = preset, selected = geminiModel == preset) { geminiModel = preset }
                        }
                    }
                }
            }
        }

        Button(
            onClick = {
                onSave(
                    config.copy(
                        provider = provider,
                        mode = mode,
                        deepseekApiKey = deepseekKey.trim(),
                        deepseekPolishMinChars = deepseekMinChars.toIntOrNull()?.coerceAtLeast(0) ?: 15,
                        deepseekBaseUrl = deepseekBaseUrl.trim().ifBlank { "https://api.deepseek.com" },
                        bailianApiKey = bailianKey.trim(),
                        bailianModel = bailianModel.trim().ifBlank { "qwen3-asr-flash" },
                        bailianBaseUrl = bailianBaseUrl.trim().ifBlank { "https://dashscope.aliyuncs.com/compatible-mode/v1" },
                        bailianPolishModel = bailianPolishModel.trim(),
                        geminiApiKey = geminiKey.trim(),
                        geminiModel = geminiModel.trim().ifBlank { "gemini-helium" },
                    )
                )
            },
            modifier = Modifier
                .fillMaxWidth()
                .height(48.dp),
            shape = RoundedCornerShape(12.dp),
            colors = ButtonDefaults.buttonColors(containerColor = Obsidian),
        ) {
            Text("保存并生效", fontWeight = FontWeight.SemiBold, fontSize = 15.sp)
        }

        Spacer(Modifier.height(8.dp))
    }
}

// ============================================================================
// Tab 3: 上下文感知、个人词库、Prompt 与悬浮条高级选项
// ============================================================================

@Composable
private fun ContextAndAdvancedTab(
    config: VoiceTypeConfig,
    autoHealAuthorized: Boolean,
    onToggleMasterImmediate: (Boolean) -> Unit,
    onToggleAutoReconnectImmediate: (Boolean) -> Unit,
    onSave: (VoiceTypeConfig) -> Unit,
) {
    var contextEnabled by remember(config) { mutableStateOf(config.contextEnabled) }
    var alwaysPolishWithContext by remember(config) { mutableStateOf(config.alwaysPolishWithContext) }
    var contextMaxChars by remember(config) { mutableStateOf(config.contextMaxChars.toString()) }
    var blacklistText by remember(config) { mutableStateOf(config.privacyBlacklist.joinToString(", ")) }
    var vocabText by remember(config) { mutableStateOf(config.customVocabulary.joinToString("\n")) }
    var systemPrompt by remember(config) { mutableStateOf(config.systemPrompt) }
    var autoShowOnEdit by remember(config) { mutableStateOf(config.autoShowOnEditText) }
    var keepAlwaysVisible by remember(config) { mutableStateOf(config.keepFloatingAlwaysVisible) }
    var showEdgeHandle by remember(config) { mutableStateOf(config.showEdgeHandle) }
    var hapticFeedback by remember(config) { mutableStateOf(config.hapticFeedback) }

    Column(
        modifier = Modifier
            .fillMaxSize()
            .verticalScroll(rememberScrollState())
            .padding(horizontal = 16.dp, vertical = 14.dp),
        verticalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        Text("上下文与高级设置", fontSize = 20.sp, fontWeight = FontWeight.Bold, color = TextPrimary)

        // 设置页最顶部：直白醒目的「无障碍自动续上」与「全局总开关」（拨动立即生效，无需点保存）
        SectionCard(
            title = "后台常驻与「无障碍自动续上」开关",
            subtitle = "以下两项拨动后立即生效，专门控制后台常驻与无障碍自动重开行为",
        ) {
            SettingSwitchRow(
                label = "无障碍被关闭后自动马上续上（0.1 秒自动重开）",
                checked = config.autoReconnectAccessibility,
                onCheckedChange = onToggleAutoReconnectImmediate,
            )
            Text(
                text = if (!autoHealAuthorized) {
                    "提示：当前尚未通过电脑授予系统安全设置写入权，此开关暂未激活。"
                } else if (config.autoReconnectAccessibility) {
                    "已开启：当 VIVO 系统在后台偷关无障碍时，软件会立刻自动把它重新续上。以后如果你不想让它自动续上，把上面这个开关关掉即可！"
                } else {
                    "已关闭：软件不会再自动续上无障碍，你可以去系统设置里自由关闭或开启无障碍。"
                },
                fontSize = 11.sp,
                color = TextMuted,
                lineHeight = 16.sp,
            )
            HorizontalDivider(color = HairlineBorder, modifier = Modifier.padding(vertical = 8.dp))
            SettingSwitchRow(
                label = "全局语音输入总开关（关闭即彻底停用全部服务与弹窗）",
                checked = config.masterEnabled,
                onCheckedChange = onToggleMasterImmediate,
            )
        }

        SectionCard(
            title = "屏幕上下文同音词纠偏",
            subtitle = "录音时自动读取当前对话框最近消息与 5 分钟语音记忆，纠正“见在 / 违在”等同音词",
        ) {
            SettingSwitchRow("开启上下文感知纠错", contextEnabled) { contextEnabled = it }
            SettingSwitchRow("有上下文时 DeepSeek 短句也润色纠偏", alwaysPolishWithContext) { alwaysPolishWithContext = it }
            Spacer(Modifier.height(6.dp))
            OutlinedTextField(
                value = contextMaxChars,
                onValueChange = { contextMaxChars = it.filter { ch -> ch.isDigit() } },
                label = { Text("上下文最大截取字数（默认 600）") },
                keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number),
                singleLine = true,
                modifier = Modifier.fillMaxWidth(),
                shape = RoundedCornerShape(10.dp),
            )
            Spacer(Modifier.height(8.dp))
            OutlinedTextField(
                value = blacklistText,
                onValueChange = { blacklistText = it },
                label = { Text("隐私跳过关键词（逗号分隔，密码框始终强制跳过）") },
                modifier = Modifier.fillMaxWidth(),
                shape = RoundedCornerShape(10.dp),
            )
        }

        SectionCard(
            title = "悬浮条交互偏好",
            subtitle = "控制悬浮按钮在文本框旁边的出现方式",
        ) {
            SettingSwitchRow("点进文本框/弹起键盘时自动弹出悬浮条", autoShowOnEdit) { autoShowOnEdit = it }
            SettingSwitchRow("悬浮条始终显示（不自动隐藏，可随时拖拽）", keepAlwaysVisible) { keepAlwaysVisible = it }
            SettingSwitchRow("屏幕右侧显示极细唤醒把手（兜底自绘 App）", showEdgeHandle) { showEdgeHandle = it }
            SettingSwitchRow("开始 / 结束录音轻震动反馈", hapticFeedback) { hapticFeedback = it }
        }

        SectionCard(
            title = "个人词库 / 专有名词热词",
            subtitle = "每行一个词（例如：见在、违在、presence、absence）",
        ) {
            OutlinedTextField(
                value = vocabText,
                onValueChange = { vocabText = it },
                modifier = Modifier
                    .fillMaxWidth()
                    .height(120.dp),
                placeholder = { Text("见在\n违在\npresence\nabsence", color = TextMuted) },
                shape = RoundedCornerShape(10.dp),
            )
        }

        SectionCard(
            title = "智能润色 System Prompt",
            subtitle = "自定义去口癖、改口修正与标点排版风格",
        ) {
            OutlinedTextField(
                value = systemPrompt,
                onValueChange = { systemPrompt = it },
                modifier = Modifier
                    .fillMaxWidth()
                    .height(150.dp),
                shape = RoundedCornerShape(10.dp),
            )
            Row(modifier = Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.End) {
                TextButton(onClick = { systemPrompt = DefaultPrompts.SYSTEM_PROMPT }) {
                    Text("恢复默认提示词", color = TextSecondary, fontSize = 12.sp)
                }
            }
        }

        Button(
            onClick = {
                onSave(
                    config.copy(
                        contextEnabled = contextEnabled,
                        alwaysPolishWithContext = alwaysPolishWithContext,
                        contextMaxChars = contextMaxChars.toIntOrNull()?.coerceIn(100, 3000) ?: 600,
                        privacyBlacklist = blacklistText.split(",", "，", "\n")
                            .map { it.trim() }
                            .filter { it.isNotEmpty() },
                        customVocabulary = vocabText.lines().map { it.trim() }.filter { it.isNotEmpty() },
                        systemPrompt = systemPrompt.trim().ifBlank { DefaultPrompts.SYSTEM_PROMPT },
                        autoShowOnEditText = autoShowOnEdit,
                        keepFloatingAlwaysVisible = keepAlwaysVisible,
                        showEdgeHandle = showEdgeHandle,
                        hapticFeedback = hapticFeedback,
                    )
                )
            },
            modifier = Modifier
                .fillMaxWidth()
                .height(48.dp),
            shape = RoundedCornerShape(12.dp),
            colors = ButtonDefaults.buttonColors(containerColor = Obsidian),
        ) {
            Text("保存设置", fontWeight = FontWeight.SemiBold, fontSize = 15.sp)
        }

        Spacer(Modifier.height(8.dp))
    }
}

// ============================================================================
// 通用精简组件
// ============================================================================

@Composable
private fun SectionCard(
    title: String,
    subtitle: String = "",
    content: @Composable ColumnScope.() -> Unit,
) {
    Surface(
        color = CardSurface,
        shape = RoundedCornerShape(14.dp),
        border = BorderStroke(1.dp, HairlineBorder),
        modifier = Modifier.fillMaxWidth(),
    ) {
        Column(modifier = Modifier.padding(14.dp)) {
            Text(title, fontSize = 15.sp, fontWeight = FontWeight.SemiBold, color = TextPrimary)
            if (subtitle.isNotBlank()) {
                Spacer(Modifier.height(2.dp))
                Text(subtitle, fontSize = 12.sp, color = TextMuted, lineHeight = 17.sp)
            }
            Spacer(Modifier.height(10.dp))
            content()
        }
    }
}

@Composable
private fun StatusPill(text: String, ready: Boolean) {
    Box(
        modifier = Modifier
            .clip(RoundedCornerShape(20.dp))
            .background(if (ready) ReadyGreenBg else WarnAmberBg)
            .padding(horizontal = 8.dp, vertical = 2.dp),
    ) {
        Text(
            text = text,
            color = if (ready) ReadyGreenFg else WarnAmberFg,
            fontSize = 11.sp,
            fontWeight = FontWeight.SemiBold,
        )
    }
}

@Composable
private fun SecretField(
    label: String,
    value: String,
    onValueChange: (String) -> Unit,
    showSecret: Boolean,
    onToggleShow: () -> Unit,
    placeholder: String,
) {
    OutlinedTextField(
        value = value,
        onValueChange = onValueChange,
        label = { Text(label) },
        placeholder = { Text(placeholder, color = TextMuted) },
        singleLine = true,
        visualTransformation = if (showSecret) VisualTransformation.None else PasswordVisualTransformation(),
        trailingIcon = {
            TextButton(onClick = onToggleShow) {
                Text(if (showSecret) "隐藏" else "显示", color = TextSecondary, fontSize = 12.sp)
            }
        },
        modifier = Modifier.fillMaxWidth(),
        shape = RoundedCornerShape(10.dp),
    )
}

@Composable
private fun PresetChip(text: String, selected: Boolean, onClick: () -> Unit) {
    Box(
        modifier = Modifier
            .clip(RoundedCornerShape(8.dp))
            .background(if (selected) Obsidian else SoftSurface)
            .clickable(onClick = onClick)
            .padding(horizontal = 10.dp, vertical = 5.dp),
    ) {
        Text(
            text = text,
            fontSize = 11.sp,
            color = if (selected) Color.White else TextSecondary,
            fontWeight = if (selected) FontWeight.SemiBold else FontWeight.Normal,
        )
    }
}

@Composable
private fun SettingSwitchRow(label: String, checked: Boolean, onCheckedChange: (Boolean) -> Unit) {
    Row(
        modifier = Modifier
            .fillMaxWidth()
            .padding(vertical = 2.dp),
        horizontalArrangement = Arrangement.SpaceBetween,
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Text(label, fontSize = 13.sp, color = TextPrimary, modifier = Modifier.weight(1f))
        Switch(
            checked = checked,
            onCheckedChange = onCheckedChange,
            colors = SwitchDefaults.colors(
                checkedThumbColor = Color.White,
                checkedTrackColor = Obsidian,
                uncheckedThumbColor = Color.White,
                uncheckedTrackColor = InputBorder,
            ),
        )
    }
}
