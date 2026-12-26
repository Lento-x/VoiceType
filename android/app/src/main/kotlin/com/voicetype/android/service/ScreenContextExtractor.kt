package com.voicetype.android.service

import android.os.SystemClock
import android.view.accessibility.AccessibilityNodeInfo
import java.util.ArrayDeque

data class ScreenContextSnapshot(
    val packageName: String = "",
    val draftText: String = "",
    val dialogText: String = "",
    val recentHistory: List<String> = emptyList(),
    val blockedByPrivacy: Boolean = false,
    val inputIdentity: InputIdentity? = null,
) {
    fun formatForPrompt(maxChars: Int = 600): String {
        if (blockedByPrivacy) return ""
        val parts = mutableListOf<String>()
        if (dialogText.isNotBlank()) parts.add("屏幕近期对话内容：\n$dialogText")
        if (draftText.isNotBlank()) parts.add("输入框已有草稿：\n$draftText")
        if (recentHistory.isNotEmpty()) {
            parts.add("刚才说过的历史记录：\n" + recentHistory.joinToString("\n") { "- $it" })
        }
        if (parts.isEmpty()) return ""
        val combined = parts.joinToString("\n\n").trim()
        return if (maxChars > 0 && combined.length > maxChars) {
            "…" + combined.takeLast(maxChars - 1)
        } else {
            combined
        }
    }
}

/** 纯内存 5 分钟短期滚动记忆（按 App 包名隔离，永不落盘）。 */
class SessionContextMemory(
    private val maxItems: Int = 6,
    private val ttlMs: Long = 300_000L,
) {
    private val lock = Any()
    private val buckets = LinkedHashMap<String, ArrayDeque<Pair<Long, String>>>()

    fun record(packageName: String, text: String) {
        val cleaned = text.trim()
        if (cleaned.isEmpty() || packageName.isBlank()) return
        val now = SystemClock.elapsedRealtime()
        val key = packageName.lowercase()
        synchronized(lock) {
            val deque = buckets.getOrPut(key) { ArrayDeque() }
            prune(deque, now)
            if (deque.isEmpty() || deque.peekLast()?.second != cleaned) {
                if (deque.size >= maxItems) deque.pollFirst()
                deque.addLast(now to cleaned)
            }
            if (buckets.size > 20) {
                val iter = buckets.entries.iterator()
                while (iter.hasNext()) {
                    val entry = iter.next()
                    prune(entry.value, now)
                    if (entry.value.isEmpty()) iter.remove()
                }
            }
        }
    }

    fun getRecent(packageName: String): List<String> {
        val now = SystemClock.elapsedRealtime()
        val key = packageName.lowercase()
        synchronized(lock) {
            val deque = buckets[key] ?: return emptyList()
            prune(deque, now)
            return deque.map { it.second }
        }
    }

    fun clear() = synchronized(lock) { buckets.clear() }

    private fun prune(deque: ArrayDeque<Pair<Long, String>>, now: Long) {
        while (deque.isNotEmpty() && now - deque.peekFirst()!!.first > ttlMs) {
            deque.pollFirst()
        }
    }
}

object ScreenContextExtractor {
    private val NOISE_REGEX = Regex("^[\\d\\s:：/\\-.,·•]+$")
    private val SPACE_REGEX = Regex("[ \\t\\r\\f]+")

    fun isPrivacyBlocked(packageName: String, sampleText: String, blacklist: List<String>): Boolean {
        val hay = "$packageName $sampleText".lowercase()
        return blacklist.any { token ->
            val kw = token.trim().lowercase()
            kw.isNotEmpty() && hay.contains(kw)
        }
    }

    fun readNodeDraftText(node: AccessibilityNodeInfo?): String {
        if (node == null) return ""
        if (node.protectedField || node.isShowingHintText) return ""
        val raw = node.text?.toString()?.trim().orEmpty()
        if (raw.isEmpty()) return ""
        val hint = node.hintText?.toString()?.trim().orEmpty()
        if (hint.isNotEmpty() && raw == hint) return ""
        return raw.takeLast(240)
    }

    /**
     * 逆序轻量遍历当前窗口节点（优先底部最新聊天内容），严格限节点数与字符数，耗时 < 15ms。
     */
    fun capture(
        root: AccessibilityNodeInfo?,
        focusedEdit: AccessibilityNodeInfo?,
        packageName: String,
        blacklist: List<String>,
        memory: SessionContextMemory,
        maxChars: Int = 600,
    ): ScreenContextSnapshot {
        if (focusedEdit?.protectedField == true) {
            return ScreenContextSnapshot(packageName = packageName, blockedByPrivacy = true)
        }
        if (isPrivacyBlocked(packageName, "", blacklist)) {
            return ScreenContextSnapshot(packageName = packageName, blockedByPrivacy = true)
        }

        val draft = readNodeDraftText(focusedEdit)
        val collectedRev = mutableListOf<String>()
        val seen = HashSet<String>().apply {
            if (draft.isNotBlank()) add(draft)
        }

        val dialogBudget = (maxChars * 0.72).toInt().coerceAtLeast(180)
        var totalChars = 0
        var visited = 0
        var hitPasswordField = false
        val maxNodes = 160

        fun walkReverse(node: AccessibilityNodeInfo?, depth: Int) {
            if (node == null || depth > 14 || visited >= maxNodes || totalChars >= dialogBudget || hitPasswordField) {
                return
            }
            visited++
            if (node.protectedField) {
                hitPasswordField = true
                return
            }
            val visible = try {
                node.isVisibleToUser
            } catch (_: Throwable) {
                false
            }
            if (!visible) return

            val childCount = try {
                node.childCount
            } catch (_: Throwable) {
                0
            }
            if (childCount > 0) {
                for (i in childCount - 1 downTo 0) {
                    if (visited >= maxNodes || totalChars >= dialogBudget || hitPasswordField) break
                    val child = try {
                        node.getChild(i)
                    } catch (_: Throwable) {
                        null
                    } ?: continue
                    try {
                        walkReverse(child, depth + 1)
                    } finally {
                        @Suppress("DEPRECATION")
                        try {
                            child.recycle()
                        } catch (_: Throwable) {
                        }
                    }
                }
                return
            }

            // 叶子节点提取有效文本（支持原子笔记/Markdown 等多段落 EditText 兄弟块，只跳过当前聚焦块自身以避免重复）
            val cls = try {
                node.className?.toString().orEmpty()
            } catch (_: Throwable) {
                ""
            }
            if (cls.contains("Button", ignoreCase = true) || cls.contains("Image", ignoreCase = true)) {
                return
            }
            val isFocusedSelf = try {
                focusedEdit != null && node == focusedEdit
            } catch (_: Throwable) {
                false
            }
            if (isFocusedSelf) return
            if (node.isShowingHintText) return

            val raw = try {
                node.text?.toString() ?: node.contentDescription?.toString()
            } catch (_: Throwable) {
                null
            } ?: return
            val cleaned = cleanSegment(raw)
            if (cleaned.isNotEmpty() && seen.add(cleaned)) {
                collectedRev.add(cleaned)
                totalChars += cleaned.length + 1
            }
        }

        if (root != null) {
            walkReverse(root, 0)
        }

        if (hitPasswordField) {
            return ScreenContextSnapshot(packageName = packageName, blockedByPrivacy = true)
        }

        collectedRev.reverse()
        val dialogJoined = collectedRev.joinToString("\n").let {
            if (it.length > dialogBudget) "…" + it.takeLast(dialogBudget) else it
        }

        if (isPrivacyBlocked(packageName, "$draft $dialogJoined", blacklist)) {
            return ScreenContextSnapshot(packageName = packageName, blockedByPrivacy = true)
        }

        return ScreenContextSnapshot(
            packageName = packageName,
            draftText = draft,
            dialogText = dialogJoined,
            recentHistory = memory.getRecent(packageName),
            blockedByPrivacy = false,
        )
    }

    private fun cleanSegment(raw: String): String {
        val cleaned = SPACE_REGEX.replace(raw.replace("\r\n", "\n").replace("\r", "\n"), " ").trim()
        if (cleaned.length < 2 || NOISE_REGEX.matches(cleaned)) return ""
        return cleaned
    }
}
