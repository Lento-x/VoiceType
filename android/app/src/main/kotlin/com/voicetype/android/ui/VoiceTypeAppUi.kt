package com.voicetype.android.ui

import android.Manifest
import android.content.ClipData
import android.content.ClipboardManager
import android.content.Context
import android.content.pm.PackageManager
import android.os.Build
import androidx.activity.compose.BackHandler
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.selection.selectable
import androidx.compose.foundation.selection.selectableGroup
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.saveable.rememberSaveableStateHolder
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.platform.LocalFocusManager
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.core.content.ContextCompat
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleEventObserver
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.voicetype.android.data.SettingsRepository
import com.voicetype.android.data.TranscriptionHistory
import com.voicetype.android.service.VoiceRecordingService
import com.voicetype.android.service.VoiceTypeAccessibilityService
import com.voicetype.android.service.VoiceTypeEngine
import com.voicetype.android.service.VoiceTypeNotificationKeepAliveService
import com.voicetype.android.ui.theme.*
import com.voicetype.android.util.AccessibilityAutoHealer
import com.voicetype.android.util.AppDiagnostics
import com.voicetype.android.util.PermissionHelper
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch

internal enum class Tab(val title: String, val icon: Glyph) {
    HOME("首页", Glyph.Mic), SYSTEM("权限", Glyph.Shield), MODEL("模型", Glyph.Layers), OPTIONS("设置", Glyph.Sliders),
}

internal enum class SystemAction {
    MIC, ACCESSIBILITY, DETAILS, OVERLAY, NOTIFICATIONS, BATTERY, LISTENER, POWER, STARTUP, REFRESH,
}

/** 旋转屏幕保留草稿，密钥和试说文本不进入 Activity 的持久化状态。 */
internal class VoiceTypeDrafts : androidx.lifecycle.ViewModel() {
    val catalogs = CatalogCache()
    var model: ModelDraft? by mutableStateOf(null)
    var options: PreferenceDraft? by mutableStateOf(null)
    var sample by mutableStateOf("")
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
internal fun VoiceTypeRootScreen(repo: SettingsRepository, drafts: VoiceTypeDrafts) {
    val context = LocalContext.current
    val lifecycle = LocalLifecycleOwner.current.lifecycle
    val focus = LocalFocusManager.current
    val snackbars = remember { SnackbarHostState() }
    val scope = rememberCoroutineScope()
    val config by repo.config.collectAsStateWithLifecycle()
    val connected by VoiceTypeAccessibilityService.isConnected.collectAsStateWithLifecycle()
    val listener by VoiceTypeNotificationKeepAliveService.isConnected.collectAsStateWithLifecycle()
    val lastNote by VoiceTypeEngine.lastStatusNote.collectAsStateWithLifecycle()
    CompletedRecordingDialog()
    val logs by AppDiagnostics.logs.collectAsStateWithLifecycle()
    val records by TranscriptionHistory.records.collectAsStateWithLifecycle()
    var permissions by remember { mutableStateOf(PermissionHelper.inspect(context)) }
    var sawReconnect by remember { mutableStateOf(false) }
    var tab by rememberSaveable { mutableStateOf(Tab.HOME) }
    val pages = rememberSaveableStateHolder()
    val model = drafts.model ?: ModelDraft(config)
    val options = drafts.options ?: PreferenceDraft(config)
    var confirmDiscard by remember { mutableStateOf(false) }
    val modelDirty = model != ModelDraft(config)
    val optionsDirty = options != PreferenceDraft(config)

    fun notice(message: String) {
        scope.launch {
            snackbars.currentSnackbarData?.dismiss()
            snackbars.showSnackbar(message)
        }
    }
    fun navigate(target: Tab) {
        focus.clearFocus()
        tab = target
    }
    fun refresh(startIfVisible: Boolean = false) {
        val latest = PermissionHelper.inspect(context)
        if (permissions.isWakingFromFreeze && latest.accessibilityServiceBound && repo.current.masterEnabled) {
            sawReconnect = true
        }
        permissions = latest
        // 绝不在后台启动或升级麦克风前台服务，包括授权回调和延迟刷新。
        if (startIfVisible && repo.current.masterEnabled &&
            lifecycle.currentState.isAtLeast(Lifecycle.State.RESUMED)) {
            VoiceRecordingService.startKeepAliveFromForeground(context)
        }
    }
    fun afterSwitch() {
        refresh()
        scope.launch {
            delay(400)
            refresh()
        }
    }
    fun master(enabled: Boolean) {
        if (!lifecycle.currentState.isAtLeast(Lifecycle.State.RESUMED)) return
        VoiceTypeEngine.setMasterEnabled(context, enabled)
        sawReconnect = false
        afterSwitch()
        notice(if (enabled) "已打开语音输入，请查看连接状态" else "已停用语音输入和自动恢复")
    }
    fun reconnect(enabled: Boolean) {
        repo.update { it.copy(autoReconnectAccessibility = enabled) }
        if (enabled && repo.current.masterEnabled && permissions.autoHealAuthorized) {
            AccessibilityAutoHealer.ensureAccessibilityEnabledIfPermitted(context, forceNow = true)
        }
        afterSwitch()
        notice(when {
            !enabled -> "已关闭自动恢复"
            !permissions.autoHealAuthorized -> "已记住偏好，获得电脑授权后才能自动恢复"
            !repo.current.masterEnabled -> "已记住偏好，语音输入仍处于停用状态"
            else -> "已开启无障碍自动恢复"
        })
    }
    fun pin(enabled: Boolean) {
        repo.update { it.copy(keepFloatingAlwaysVisible = enabled) }
        notice(if (enabled) "已设置为常显悬浮球" else "已取消常显")
    }

    DisposableEffect(lifecycle) {
        val observer = LifecycleEventObserver { _, event ->
            if (event == Lifecycle.Event.ON_RESUME) refresh(startIfVisible = true)
        }
        lifecycle.addObserver(observer)
        onDispose { lifecycle.removeObserver(observer) }
    }
    LaunchedEffect(connected, listener) { refresh(startIfVisible = true) }

    val mic = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) { granted ->
        refresh(startIfVisible = true)
        if (!granted) notice("未获得麦克风权限，可在应用详情中手动开启")
    }
    val notification = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) { granted ->
        refresh(startIfVisible = true)
        if (!granted) notice("未获得通知权限，可在应用详情中手动开启")
    }
    fun perform(action: SystemAction) {
        when (action) {
            SystemAction.MIC -> if (permissions.recordAudio) PermissionHelper.openAppDetailsSettings(context)
                else mic.launch(Manifest.permission.RECORD_AUDIO)
            SystemAction.ACCESSIBILITY -> PermissionHelper.openAccessibilitySettings(context)
            SystemAction.DETAILS -> PermissionHelper.openAppDetailsSettings(context)
            SystemAction.OVERLAY -> PermissionHelper.openOverlaySettings(context)
            SystemAction.NOTIFICATIONS ->
                if (Build.VERSION.SDK_INT >= 33 &&
                    ContextCompat.checkSelfPermission(context, Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED
                ) notification.launch(Manifest.permission.POST_NOTIFICATIONS)
                else PermissionHelper.openNotificationSettings(context)
            SystemAction.BATTERY -> PermissionHelper.requestIgnoreBatteryOptimizations(context)
            SystemAction.LISTENER -> PermissionHelper.openNotificationListenerSettings(context)
            SystemAction.POWER -> PermissionHelper.openVivoHighPowerSettings(context)
            SystemAction.STARTUP -> PermissionHelper.openVivoBackgroundSettings(context)
            SystemAction.REFRESH -> {
                refresh(startIfVisible = true)
                notice("已更新权限和服务连接状态")
            }
        }
    }

    BackHandler(enabled = tab != Tab.HOME || modelDirty || optionsDirty) {
        if (tab != Tab.HOME) navigate(Tab.HOME) else confirmDiscard = true
    }
    if (confirmDiscard) {
        ConfirmDialog("放弃未保存的修改？", "模型或设置页还有草稿。已即时生效的开关会保留。", "放弃修改",
            dismiss = { confirmDiscard = false }) {
            drafts.catalogs.clear()
            drafts.model = null
            drafts.options = null
            notice("已放弃未保存的修改")
        }
    }

    val dirty = (tab == Tab.MODEL && modelDirty) || (tab == Tab.OPTIONS && optionsDirty)
    val keyboard = WindowInsets.isImeVisible
    val density = LocalDensity.current
    val scale = density.fontScale
    val hasTaskbarButtons = with(density) { WindowInsets.tappableElement.getBottom(this).toDp() >= 48.dp }
    BoxWithConstraints(Modifier.fillMaxSize().background(colors.background).safeDrawingPadding()) {
        val rail = maxWidth >= 600.dp
        val broad = maxWidth >= 856.dp && maxWidth.value / scale >= 745f
        val expandedRail = maxWidth >= 1180.dp && scale <= 1.3f
        // 横屏手机避免底栏占用大半内容区。软键盘弹出时仍保留四个页面的入口。
        val shortRail = maxHeight < 420.dp && !expandedRail
        val spaceForSave = !keyboard || maxHeight >= 176.dp
        // Some tablet taskbars draw their three keys above the reported bottom inset.
        val taskbarGap = if (rail && maxHeight >= 480.dp && hasTaskbarButtons && !keyboard) 34.dp else 0.dp
        Row(Modifier.fillMaxSize()) {
            val pending = setOfNotNull(Tab.MODEL.takeIf { modelDirty }, Tab.OPTIONS.takeIf { optionsDirty })
            if (rail) SideNavigation(tab, pending, expandedRail, shortRail, ::navigate)
            Scaffold(
                modifier = Modifier.weight(1f).padding(bottom = taskbarGap),
                contentWindowInsets = WindowInsets(0),
                containerColor = colors.background,
                snackbarHost = { SnackbarHost(snackbars) },
                bottomBar = {
                    Column(Modifier.fillMaxWidth()) {
                        if (dirty && spaceForSave) {
                            SaveStrip(
                                discard = {
                                    focus.clearFocus()
                                    if (tab == Tab.MODEL) {
                                        drafts.catalogs.clear()
                                        drafts.model = null
                                    } else drafts.options = null
                                },
                                save = {
                                    focus.clearFocus()
                                    val error = if (tab == Tab.MODEL) model.validationError(repo.current) else options.validationError()
                                    if (error != null) {
                                        notice(error)
                                    } else if (tab == Tab.MODEL) {
                                        val saved = repo.update(model::applyTo)
                                        drafts.model = null
                                        notice(if (saved.hasApiKey()) "已保存模型与密钥" else "已保存，当前服务尚未填写密钥")
                                    } else {
                                        repo.update(options::applyTo)
                                        drafts.options = null
                                        notice("已保存输入偏好")
                                    }
                                },
                            )
                        }
                        if (!rail && !keyboard) BottomNavigation(tab, pending, ::navigate)
                    }
                },
            ) { inset ->
                Box(Modifier.fillMaxSize().padding(inset)) {
                    pages.SaveableStateProvider(tab.name) {
                        when (tab) {
                            Tab.HOME -> HomeScreen(
                                broad, config, permissions, sawReconnect, records, logs, lastNote,
                                drafts.sample, { drafts.sample = it }, ::master, ::reconnect, ::pin, ::navigate, ::perform,
                                summon = {
                                    if (!VoiceTypeEngine.summonManually()) notice("请先开启悬浮窗或连接无障碍服务")
                                },
                                copy = { text ->
                                    try {
                                        val cm = context.getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager
                                        cm.setPrimaryClip(ClipData.newPlainText("VoiceType", text))
                                        notice("已复制到剪贴板")
                                    } catch (_: Exception) {
                                        notice("复制失败，转写仍在本地备份中")
                                    }
                                },
                            )
                            Tab.SYSTEM -> PermissionsScreen(
                                broad, config, permissions, ::perform, ::reconnect,
                                goHome = { navigate(Tab.HOME) },
                                hideRecents = { hide ->
                                    repo.update { it.copy(hideFromRecents = hide) }
                                    PermissionHelper.applyExcludeFromRecents(context, hide)
                                    notice(if (hide) "已隐藏最近任务卡片" else "已恢复最近任务卡片")
                                },
                                confirmStep = { step ->
                                    repo.update { current ->
                                        when (step) {
                                            1 -> current.copy(vivoHighPowerConfirmed = !current.vivoHighPowerConfirmed)
                                            2 -> current.copy(vivoAutoStartConfirmed = !current.vivoAutoStartConfirmed)
                                            else -> current.copy(vivoTaskLockedConfirmed = !current.vivoTaskLockedConfirmed)
                                        }
                                    }
                                },
                            )
                            Tab.MODEL -> ModelsScreen(broad, model, config, drafts.catalogs) { drafts.model = it }
                            Tab.OPTIONS -> OptionsScreen(broad, config, permissions, options, ::master, ::reconnect, ::pin) {
                                drafts.options = it
                            }
                        }
                    }
                }
            }
        }
    }
}

@Composable
private fun SaveStrip(discard: () -> Unit, save: () -> Unit) {
    Surface(color = colors.surface) {
        Column {
            HorizontalDivider(color = colors.outlineVariant)
            BoxWithConstraints(Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 6.dp)) {
                val compact = maxWidth < 84.dp + with(LocalDensity.current) { type.labelLarge.fontSize.toDp() * 9 }
                val roomy = maxWidth.value / LocalDensity.current.fontScale >= 510f
                Row(
                    Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(10.dp),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    if (roomy) Hint("有未保存的修改", Modifier.weight(1f).padding(start = 8.dp))
                    TextButton(discard) { Text(if (compact) "撤销" else "撤销修改", color = colors.onSurfaceVariant) }
                    val primary = if (roomy) Modifier.widthIn(min = 166.dp) else Modifier.weight(1f)
                    Button(save, primary.heightIn(min = 48.dp), shape = controlShape) {
                        Text(if (compact) "保存" else "保存并生效")
                    }
                }
            }
        }
    }
}

@Composable
private fun NavIcon(item: Tab, dirty: Boolean, selected: Boolean, rail: Boolean) {
    Box {
        Mark(item.icon, Modifier.size(23.dp), when {
            selected && rail -> Mint
            rail -> Silver
            selected -> colors.primary
            else -> colors.onSurfaceVariant
        })
        if (dirty) {
            Box(Modifier.align(Alignment.TopEnd).offset(4.dp, (-2).dp).size(8.dp)
                .background(if (rail) Amber else colors.tertiary, RoundedCornerShape(4.dp))
                .semantics { contentDescription = "有未保存的修改" })
        }
    }
}

@Composable
private fun BottomNavigation(tab: Tab, pending: Set<Tab>, select: (Tab) -> Unit) {
    HorizontalDivider(color = colors.outlineVariant)
    Row(Modifier.fillMaxWidth().background(colors.surface).selectableGroup()) {
        Tab.entries.forEach { item ->
            val active = item == tab
            Column(
                Modifier.weight(1f).selectable(active, role = Role.Tab, onClick = { select(item) })
                    .padding(vertical = 9.dp),
                horizontalAlignment = Alignment.CenterHorizontally,
                verticalArrangement = Arrangement.spacedBy(4.dp),
            ) {
                NavIcon(item, item in pending, active, false)
                Text(item.title, style = type.labelMedium, fontWeight = if (active) FontWeight.Bold else FontWeight.Normal,
                    color = if (active) colors.primary else colors.onSurfaceVariant)
            }
        }
    }
}

@Composable
private fun SideNavigation(tab: Tab, pending: Set<Tab>, expanded: Boolean, short: Boolean, select: (Tab) -> Unit) {
    val width = when {
        expanded -> 184.dp
        short -> 112.dp
        else -> 86.dp
    }
    Column(
        Modifier.fillMaxHeight().width(width).background(Ink).verticalScroll(rememberScrollState())
            .padding(if (short) 6.dp else 10.dp).selectableGroup(),
        horizontalAlignment = Alignment.CenterHorizontally,
        verticalArrangement = Arrangement.spacedBy(if (short) 4.dp else 8.dp),
    ) {
        if (!short) Row(Modifier.padding(vertical = 14.dp), verticalAlignment = Alignment.CenterVertically) {
            BrandIcon(inverse = true)
            if (expanded) Text("VoiceType", Modifier.padding(start = 8.dp), style = type.titleMedium, color = Color.White)
        }
        Tab.entries.forEach { item ->
            val active = item == tab
            val surface = if (active) Charcoal else Ink
            val modifier = Modifier.fillMaxWidth().clip(controlShape).background(surface)
                .selectable(active, role = Role.Tab, onClick = { select(item) })
                .heightIn(min = 48.dp).padding(vertical = if (short) 4.dp else 13.dp)
            val label: @Composable () -> Unit = {
                Text(item.title, color = if (active) Color.White else Silver,
                    style = if (expanded) type.titleSmall else type.labelMedium)
            }
            if (expanded || short) {
                Row(modifier.padding(horizontal = if (short) 6.dp else 18.dp),
                    horizontalArrangement = if (short) Arrangement.Center else Arrangement.Start,
                    verticalAlignment = Alignment.CenterVertically) {
                    NavIcon(item, item in pending, active, true)
                    Spacer(Modifier.width(if (short) 8.dp else 14.dp))
                    label()
                }
            } else {
                Column(modifier, horizontalAlignment = Alignment.CenterHorizontally) {
                    NavIcon(item, item in pending, active, true)
                    Spacer(Modifier.height(6.dp))
                    label()
                }
            }
        }
    }
}
