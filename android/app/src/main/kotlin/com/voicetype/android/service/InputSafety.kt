package com.voicetype.android.service

import android.text.InputType
import android.view.accessibility.AccessibilityNodeInfo

/** 写入结果要能区分“未粘贴”和“用户已有更新的剪贴板内容”。 */
internal enum class InsertResult { INSERTED, WRONG_APP, TARGET_CHANGED, NEEDS_COPY, COPIED, CLIP_CHANGED }

/** 只保存窗口与节点标识，避免让重试缓存持有页面或输入框文字。 */
data class InputIdentity(val window: Int, val node: Int)

internal fun AccessibilityNodeInfo.identity() = InputIdentity(windowId, hashCode())

// 部分控件会更换 TransformationMethod，isPassword 为 false 仍可能是密码输入框。
internal fun isPasswordInput(type: Int): Boolean {
    val variation = type and InputType.TYPE_MASK_VARIATION
    return when (type and InputType.TYPE_MASK_CLASS) {
        InputType.TYPE_CLASS_TEXT -> variation == InputType.TYPE_TEXT_VARIATION_PASSWORD ||
            variation == InputType.TYPE_TEXT_VARIATION_VISIBLE_PASSWORD ||
            variation == InputType.TYPE_TEXT_VARIATION_WEB_PASSWORD
        InputType.TYPE_CLASS_NUMBER -> variation == InputType.TYPE_NUMBER_VARIATION_PASSWORD
        else -> false
    }
}

internal val AccessibilityNodeInfo.protectedField: Boolean
    get() = try { isPassword || isPasswordInput(inputType) } catch (_: Exception) { true }

internal fun sameInputApp(expected: String, actual: String): Boolean =
    expected.isNotBlank() && expected.equals(actual, ignoreCase = true)

/** 框架无法给出 FOCUS_INPUT 时，只信任有明确焦点的普通框。保护字段永远不能作为粘贴目标。 */
internal fun <T : Any> inferInput(ordinary: T?, sensitive: T?, focused: (T) -> Boolean): T? =
    when {
        sensitive == null -> ordinary
        ordinary == null || focused(sensitive) || !focused(ordinary) -> sensitive
        else -> ordinary
    }

/** 只在单一光标处粘贴。反向选区、短文本全选也可能是控件自动产生的选区。 */
internal fun selectionEndToCollapse(start: Int, end: Int): Int? =
    if (start >= 0 && end >= 0 && start != end) maxOf(start, end) else null
