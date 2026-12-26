package com.voicetype.android.ui.theme

import androidx.compose.foundation.isSystemInDarkTheme
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.darkColorScheme
import androidx.compose.material3.lightColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.ui.graphics.Color

private val Light = lightColorScheme(
    primary = Jade, onPrimary = Color.White,
    primaryContainer = Color(0xFFDBF4EB), onPrimaryContainer = Color(0xFF005440),
    secondary = Color(0xFF40575A), onSecondary = Color.White,
    secondaryContainer = Color(0xFFE5EFEC), onSecondaryContainer = Ink,
    tertiary = Color(0xFF8C4B00), tertiaryContainer = Color(0xFFFFF3DA),
    onTertiaryContainer = Color(0xFF744000),
    background = Color(0xFFF3F5F6), onBackground = Ink,
    surface = Color.White, onSurface = Ink,
    surfaceContainer = Color.White, surfaceContainerHigh = Color.White,
    surfaceVariant = Color(0xFFF1F4F5), onSurfaceVariant = Color(0xFF556267),
    surfaceTint = Color.Transparent, outline = Color(0xFF98A6AC), outlineVariant = Color(0xFFDEE5E7),
    inverseSurface = Charcoal, inverseOnSurface = Color.White, inversePrimary = Mint,
    error = Color(0xFFB73221),
)

private val Dark = darkColorScheme(
    primary = Mint, onPrimary = Ink,
    primaryContainer = Color(0xFF103E34), onPrimaryContainer = Mint,
    secondary = Silver, onSecondary = Ink,
    secondaryContainer = Color(0xFF304344), onSecondaryContainer = Color.White,
    tertiary = Amber, tertiaryContainer = Color(0xFF412F15), onTertiaryContainer = Amber,
    background = Color(0xFF0E1214), onBackground = Color(0xFFF2F6F7),
    surface = Color(0xFF1B2225), onSurface = Color(0xFFF2F6F7),
    surfaceContainer = Charcoal, surfaceContainerHigh = Charcoal,
    surfaceVariant = Color(0xFF252F32), onSurfaceVariant = Silver,
    surfaceTint = Color.Transparent, outline = Color(0xFF829293), outlineVariant = Color(0xFF344043),
    inverseSurface = Color(0xFFEAF4F1), inverseOnSurface = Ink, inversePrimary = Jade,
    error = Color(0xFFFFB4A5),
)

@Composable
fun VoiceTypeTheme(dark: Boolean = isSystemInDarkTheme(), content: @Composable () -> Unit) {
    MaterialTheme(colorScheme = if (dark) Dark else Light, typography = Typography, content = content)
}
