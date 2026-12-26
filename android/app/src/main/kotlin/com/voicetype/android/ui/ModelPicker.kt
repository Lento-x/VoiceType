package com.voicetype.android.ui

import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.focus.onFocusChanged
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.platform.LocalConfiguration
import androidx.compose.ui.platform.LocalFocusManager
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.window.Dialog
import androidx.compose.ui.window.DialogProperties
import com.voicetype.android.data.VoiceTypeConfig
import com.voicetype.android.data.providerBase
import com.voicetype.android.transcriber.CatalogException
import com.voicetype.android.transcriber.ModelCatalog
import com.voicetype.android.transcriber.ModelDiscovery
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.withContext

/** Bound to the Activity's ViewModel only. No credentials or fetched catalogs go in saved state. */
internal class CatalogCache {
    val service by lazy { ModelDiscovery() }
    private class Entry(val address: String, val secret: String, val catalog: ModelCatalog)
    private val entries = mutableMapOf<String, Entry>()

    fun get(draft: ModelDraft): ModelCatalog? = entries[draft.selectedId]?.takeIf {
        (draft.address == it.address || providerBase(draft.provider, it.address) == draft.address) &&
            draft.keyFor(draft.provider).trim() == it.secret
    }?.catalog

    fun put(draft: ModelDraft, catalog: ModelCatalog) {
        entries[draft.selectedId] = Entry(draft.address, draft.keyFor(draft.provider).trim(), catalog)
    }

    fun forget(id: String) { entries.remove(id) }
    fun clear() { entries.clear() }
}

@Composable
internal fun CatalogRow(draft: ModelDraft, saved: VoiceTypeConfig, cache: CatalogCache): ModelCatalog? {
    val focus = LocalFocusManager.current
    val key = draft.keyFor(draft.provider)
    val id = draft.selectedId
    val address = draft.address
    val auto = draft.matchesSaved(saved) && key.isNotBlank()
    var refresh by remember(id, address, key) { mutableIntStateOf(0) }
    var catalog by remember(id, address, key) { mutableStateOf(cache.get(draft)) }
    var busy by remember(id, address, key) { mutableStateOf(auto && catalog == null) }
    var error by remember(id, address, key) { mutableStateOf("") }
    var showError by remember(id, address, key) { mutableStateOf(false) }
    LaunchedEffect(id, address, key, auto, refresh) {
        if (catalog == null) cache.forget(id)
        if (refresh == 0 && (!auto || catalog != null)) {
            busy = false
            return@LaunchedEffect
        }
        error = ""
        busy = true
        try {
            // OkHttp's first construction also belongs off the composition thread.
            val result = withContext(Dispatchers.IO) { cache.service.fetch(draft.provider, address, key) }
            currentCoroutineContext().ensureActive()
            cache.put(draft, result)
            catalog = result
        } catch (cancel: CancellationException) {
            throw cancel
        } catch (e: CatalogException) {
            error = e.message.orEmpty()
        } catch (_: Exception) {
            error = "暂时无法获取模型，可以手动填写。"
        } finally {
            busy = false
        }
    }
    val available = catalog
    val status = when {
        busy -> "获取中，可继续填写。"
        error.isNotBlank() -> error.trimEnd('。') + if (catalog != null) "。仍可选上次结果。" else "。"
        available != null -> (if (available.partial) "部分结果" else "已获取") +
            " ${available.ids.size} 个模型"
        key.isBlank() -> "填好密钥后可刷新。"
        else -> "可刷新模型列表。"
    }
    Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
        // Always reserve two lines and the same icon slot. Neither a delayed
        // response nor a long error should move the field under a typing user.
        val details = if (error.isNotBlank()) Modifier.clickable(onClickLabel = "查看完整原因") {
            showError = true
        } else Modifier
        // minLines alone is not stable for CJK fallback fonts at large font
        // scales. Give every status the same two-line slot for this density.
        val line = with(LocalDensity.current) { type.bodySmall.lineHeight.toDp() }
        Box(Modifier.weight(1f).height(maxOf(48.dp, line * 2 + 8.dp)).then(details),
            contentAlignment = Alignment.CenterStart) {
            Text(status, style = type.bodySmall, maxLines = 2, overflow = TextOverflow.Ellipsis,
                color = if (error.isNotEmpty()) colors.error else if (catalog != null) colors.primary else colors.onSurfaceVariant)
        }
        TextButton(
            onClick = { focus.clearFocus(); refresh++ },
            enabled = !busy && key.isNotBlank(),
            contentPadding = PaddingValues(horizontal = 6.dp, vertical = 6.dp),
        ) {
            if (busy) CircularProgressIndicator(Modifier.size(17.dp), strokeWidth = 2.dp)
            else Mark(Glyph.Refresh, Modifier.size(17.dp))
            Spacer(Modifier.width(5.dp))
            Text("刷新模型")
        }
    }
    if (showError && error.isNotBlank()) {
        AlertDialog(
            onDismissRequest = { showError = false },
            title = { Text("获取模型失败") },
            text = { GuardProviderEditor(); Text(status) },
            confirmButton = { TextButton({ showError = false }) { Text("知道了") } },
        )
    }
    return catalog
}

@Composable
internal fun ModelField(
    label: String,
    value: String,
    catalog: ModelCatalog?,
    audio: Boolean = true,
    presets: List<String> = emptyList(),
    onChange: (String) -> Unit,
) {
    var open by remember { mutableStateOf(false) }
    val focus = LocalFocusManager.current
    val names = remember(catalog, audio, presets) {
        (catalog?.ordered(audio).orEmpty() + presets).distinct()
    }
    OutlinedTextField(
        value, onChange, Modifier.fillMaxWidth().padding(vertical = 5.dp),
        label = { Text(label, style = type.bodySmall) }, textStyle = type.bodyMedium,
        placeholder = { Hint(if (names.isEmpty()) "手动输入模型名" else "选择或手动输入") },
        singleLine = true, shape = controlShape,
        keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Ascii),
        trailingIcon = {
            IconButton(
                onClick = { focus.clearFocus(); open = true }, enabled = names.isNotEmpty(),
                modifier = Modifier.semantics { contentDescription = "选择$label" },
            ) { Mark(Glyph.Down) }
        },
    )
    if (open) {
        val matches = if (audio) catalog?.audio else catalog?.text
        ModelDialog(label, value, names, catalog?.ids.orEmpty(), matches.orEmpty(), { open = false }) {
            onChange(it)
            open = false
        }
    }
}

@Composable
private fun ModelDialog(
    label: String, selected: String, names: List<String>, remote: List<String>, matches: List<String>,
    dismiss: () -> Unit, choose: (String) -> Unit,
) {
    var query by remember { mutableStateOf("") }
    val sections = remember(query, names, remote, matches) {
        val known = matches.toHashSet()
        val online = remote.toHashSet()
        val groups = listOf("优先匹配", "其他模型，请核对用途", "内置候选")
        names.filter { it.contains(query.trim(), ignoreCase = true) }.groupBy {
            groups[when (it) { in known -> 0; in online -> 1; else -> 2 }]
        }
    }
    val maxDialogHeight = LocalConfiguration.current.screenHeightDp.dp * .76f
    Dialog(onDismissRequest = dismiss, properties = DialogProperties(usePlatformDefaultWidth = false)) {
        GuardProviderEditor()
        val focus = LocalFocusManager.current
        var searching by remember { mutableStateOf(false) }
        BoxWithConstraints(
            Modifier.padding(horizontal = 12.dp, vertical = 8.dp).imePadding().heightIn(max = maxDialogHeight),
            contentAlignment = Alignment.Center,
        ) {
            val compact = maxHeight.value / LocalDensity.current.fontScale < 330
            val showInline = compact && searching && maxWidth >= 390.dp && query.isNotBlank()
            // Preserve both the search box and list height if the catalog arrives
            // while browsing presets, or while narrowing a search to one match.
            val rows = remember { names.size.coerceIn(2, 7) }
            val target = (118 + rows * 56).dp * LocalDensity.current.fontScale
            Surface(
                Modifier.widthIn(max = 530.dp).fillMaxWidth().height(minOf(maxHeight, target)),
                shape = panelShape, color = colors.surface,
            ) {
                Column(Modifier.padding(horizontal = 18.dp, vertical = if (compact) 4.dp else 14.dp)) {
                    Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                        OutlinedTextField(query, { query = it }, Modifier.weight(1f)
                            .onFocusChanged { searching = it.isFocused },
                            label = { Text("搜索" + label.substringBefore('（'), style = type.bodySmall) },
                            placeholder = { Hint("输入名称或关键词") }, singleLine = true,
                            keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Ascii, imeAction = ImeAction.Search),
                            keyboardActions = KeyboardActions(onSearch = { focus.clearFocus() }),
                            textStyle = type.bodyMedium, shape = controlShape)
                        if (showInline) {
                            val count = sections.values.sumOf { it.size }
                            val match = sections.values.singleOrNull()?.singleOrNull()
                            TextButton(
                                onClick = { if (match == null) focus.clearFocus() else choose(match) },
                                modifier = Modifier.weight(.8f),
                            ) {
                                Text(if (match != null) "选用 $match" else if (count > 0) "查看 $count 项" else "没有匹配项",
                                    maxLines = 1, overflow = TextOverflow.Ellipsis)
                            }
                        }
                        IconButton(onClick = dismiss, modifier = Modifier.semantics { contentDescription = "关闭选择" }) {
                            Mark(Glyph.Close)
                        }
                    }
                    LazyColumn(Modifier.weight(1f, fill = false).fillMaxWidth()) {
                        if (sections.isEmpty()) item {
                            Hint("没有匹配项。可以关闭列表，直接输入模型名。", Modifier.padding(vertical = 18.dp))
                        }
                        sections.forEach { (title, group) ->
                            if (!compact) item {
                                Text("$title  ·  ${group.size}", Modifier.padding(top = 12.dp, bottom = 5.dp),
                                    style = type.labelMedium, color = colors.onSurfaceVariant)
                            }
                            items(group, key = { it }) { name ->
                                val active = selected == name
                                Surface(color = if (active) colors.primaryContainer else colors.surface, shape = controlShape) {
                                    Row(Modifier.fillMaxWidth().clickable { choose(name) }.heightIn(min = 48.dp)
                                        .padding(horizontal = 10.dp, vertical = 8.dp), verticalAlignment = Alignment.CenterVertically) {
                                        Text(name, Modifier.weight(1f), style = type.bodyMedium,
                                            fontWeight = if (active) FontWeight.SemiBold else FontWeight.Normal)
                                        if (active) Mark(Glyph.Check, color = colors.primary)
                                    }
                                }
                            }
                        }
                    }
                }
            }
        }
    }
}
