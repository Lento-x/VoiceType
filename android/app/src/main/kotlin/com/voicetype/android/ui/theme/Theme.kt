package com.voicetype.android.ui.theme

import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.lightColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.ui.graphics.Color

private val VoiceTypeLightScheme = lightColorScheme(
    primary = Obsidian,
    onPrimary = Color.White,
    secondary = ObsidianHover,
    onSecondary = Color.White,
    background = CanvasBg,
    onBackground = TextPrimary,
    surface = CardSurface,
    onSurface = TextPrimary,
    surfaceVariant = SoftSurface,
    onSurfaceVariant = TextSecondary,
    outline = HairlineBorder,
)

@Composable
fun VoiceTypeTheme(content: @Composable () -> Unit) {
    MaterialTheme(
        colorScheme = VoiceTypeLightScheme,
        typography = Typography,
        content = content,
    )
}
