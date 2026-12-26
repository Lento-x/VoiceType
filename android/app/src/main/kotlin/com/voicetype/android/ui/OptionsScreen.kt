package com.voicetype.android.ui

import androidx.compose.foundation.layout.*
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import com.voicetype.android.data.DefaultPrompts
import com.voicetype.android.data.VoiceTypeConfig
import com.voicetype.android.util.PermissionSnapshot

@Composable
internal fun OptionsScreen(
    broad: Boolean,
    cfg: VoiceTypeConfig,
    status: PermissionSnapshot,
    draft: PreferenceDraft,
    master: (Boolean) -> Unit,
    reconnect: (Boolean) -> Unit,
    pin: (Boolean) -> Unit,
    edit: (PreferenceDraft) -> Unit,
) {
    Page("输入设置", broad, first = {
        Panel("服务开关", Glyph.Shield, action = { Hint("即时生效") }) {
            Toggle("全局语音输入", cfg.masterEnabled, "关闭后停用无障碍、悬浮球和后台常驻。", onChange = master)
            Rule()
            RecoveryToggle(cfg, status, reconnect)
            Rule()
            Toggle("始终显示悬浮球", cfg.keepFloatingAlwaysVisible, "开启后，离开输入框也会显示。", onChange = pin)
        }
        Panel("悬浮球", Glyph.Mic) {
            Toggle("进入输入框时自动显示", draft.autoShow,
                if (cfg.keepFloatingAlwaysVisible) "当前常显，取消常显后此项才生效。" else "") {
                edit(draft.copy(autoShow = it))
            }
            Toggle("显示右侧唤醒把手", draft.edge, "遇到无法识别的输入框时可手动呼出。") { edit(draft.copy(edge = it)) }
            Toggle("录音开始和结束时轻振", draft.haptic) { edit(draft.copy(haptic = it)) }
        }
        Panel("上下文纠错", Glyph.Chat) {
            Toggle("结合上下文纠正同音词", draft.contextEnabled,
                "录音开始时读取当前窗口的相关文字，结合 5 分钟内的转写，交给所选服务纠错。") {
                edit(draft.copy(contextEnabled = it))
            }
            Toggle("DeepSeek 短句纠错", draft.polishShort, "有上下文时，短句也进行润色。") {
                edit(draft.copy(polishShort = it))
            }
            Field("最多截取字数", draft.maxChars, number = true) { edit(draft.copy(maxChars = it)) }
            Hint("取值范围 100–3000，留空使用 600。")
            Field("隐私关键词", draft.blacklist, lines = 2) { edit(draft.copy(blacklist = it)) }
            Hint("用逗号或换行分隔。匹配关键词或遇到密码框时跳过上下文。")
            TextButton({ edit(draft.copy(blacklist = DefaultPrompts.DEFAULT_PRIVACY_BLACKLIST.joinToString(", "))) }) {
                Text("恢复默认关键词")
            }
        }
    }, second = {
        Panel("个人词库", Glyph.Book) {
            Hint("每行一个专有名词、人名或术语。")
            Field("词库", draft.vocabulary, lines = 4, placeholder = "见在\n违在\npresence\nabsence") {
                edit(draft.copy(vocabulary = it))
            }
        }
        Panel("润色提示词", Glyph.Spark) {
            Hint("调整去口头禅、改口修正和标点排版的规则。")
            Field("智能润色", draft.prompt, lines = 6) { edit(draft.copy(prompt = it)) }
            TextButton({ edit(draft.copy(prompt = DefaultPrompts.SYSTEM_PROMPT)) }) {
                Text("恢复默认润色提示词")
            }
            Rule()
            Field("忠实逐字", draft.verbatimPrompt, lines = 3) { edit(draft.copy(verbatimPrompt = it)) }
            TextButton({ edit(draft.copy(verbatimPrompt = DefaultPrompts.VERBATIM_PROMPT)) }) {
                Text("恢复默认逐字提示词")
            }
        }
    })
}
