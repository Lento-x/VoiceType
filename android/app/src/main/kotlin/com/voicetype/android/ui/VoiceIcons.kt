package com.voicetype.android.ui

import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.LocalContentColor
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.CornerRadius
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.StrokeJoin
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.graphics.drawscope.scale
import androidx.compose.ui.unit.dp
import com.voicetype.android.ui.theme.Ink
import com.voicetype.android.ui.theme.Mint

internal enum class Glyph { Wave, Mic, Shield, Layers, Sliders, History, Notes, Arrow, Up, Down,
    Check, Alert, Copy, Refresh, Eye, EyeOff, Book, Chat, Spark, Lock, Close }

/** 单色线性图标。语义交给整行按钮，避免读屏重复朗读。 */
@Composable
internal fun Mark(glyph: Glyph, modifier: Modifier = Modifier, color: Color = LocalContentColor.current) {
    Canvas(modifier.size(22.dp)) {
        val weight = 1.85f
        val stroke = Stroke(weight, cap = StrokeCap.Round, join = StrokeJoin.Round)
        fun line(x: Int, y: Int, x2: Int, y2: Int, width: Float = weight) =
            drawLine(color, Offset(x.toFloat(), y.toFloat()), Offset(x2.toFloat(), y2.toFloat()), width, StrokeCap.Round)
        fun box(x: Float, y: Float, w: Float, h: Float, r: Float) =
            drawRoundRect(color, Offset(x, y), Size(w, h), CornerRadius(r), style = stroke)
        fun dot(x: Float, y: Float, r: Float = 1.2f) = drawCircle(color, r, Offset(x, y))
        fun arc(x: Float, y: Float, w: Float, h: Float, start: Float, sweep: Float) =
            drawArc(color, start, sweep, false, Offset(x, y), Size(w, h), style = stroke)
        scale(size.minDimension / 24f, pivot = Offset.Zero) {
            when (glyph) {
                Glyph.Wave -> listOf(3, 7, 10, 6, 3).forEachIndexed { i, h ->
                    line(4 + i * 4, 12 - h, 4 + i * 4, 12 + h, 2.5f)
                }
                Glyph.Mic -> {
                    box(8.5f, 2.5f, 7f, 12f, 3.5f)
                    arc(5f, 4f, 14f, 14f, 0f, 180f)
                    line(12, 18, 12, 22)
                }
                Glyph.Shield -> drawPath(Path().apply {
                    moveTo(12f, 2f)
                    lineTo(20f, 5f)
                    lineTo(20f, 11f)
                    quadraticTo(20f, 18f, 12f, 22f)
                    quadraticTo(4f, 18f, 4f, 11f)
                    lineTo(4f, 5f)
                    close()
                    moveTo(8.5f, 11.5f)
                    lineTo(11f, 14f)
                    lineTo(15.7f, 9f)
                }, color, style = stroke)
                Glyph.Layers -> {
                    line(3, 7, 12, 2)
                    line(12, 2, 21, 7)
                    for (y in listOf(7, 12, 17)) {
                        line(3, y, 12, y + 5)
                        line(12, y + 5, 21, y)
                    }
                }
                Glyph.Sliders -> {
                    for ((i, x) in listOf(8, 16, 9).withIndex()) {
                        val y = 5 + i * 7
                        line(3, y, x - 2, y)
                        line(x + 2, y, 21, y)
                        drawCircle(color, 2.15f, Offset(x.toFloat(), y.toFloat()), style = stroke)
                    }
                }
                Glyph.History -> {
                    arc(3f, 3f, 18f, 18f, -155f, 306f)
                    line(3, 4, 3, 9)
                    line(3, 9, 8, 9)
                    line(12, 7, 12, 12)
                    line(12, 12, 15, 14)
                }
                Glyph.Notes -> {
                    box(4f, 2.5f, 16f, 19f, 3f)
                    line(8, 8, 16, 8)
                    line(8, 12, 16, 12)
                    line(8, 16, 12, 16)
                }
                Glyph.Arrow -> {
                    line(9, 6, 15, 12)
                    line(15, 12, 9, 18)
                }
                Glyph.Up, Glyph.Down -> {
                    val y = if (glyph == Glyph.Up) 15 else 9
                    line(6, y, 12, 24 - y)
                    line(12, 24 - y, 18, y)
                }
                Glyph.Check -> {
                    line(5, 12, 10, 17, 2.4f)
                    line(10, 17, 19, 7, 2.4f)
                }
                Glyph.Alert -> {
                    drawCircle(color, 9f, Offset(12f, 12f), style = stroke)
                    line(12, 7, 12, 13)
                    dot(12f, 16.6f)
                }
                Glyph.Copy -> {
                    box(8f, 8f, 13f, 13f, 2f)
                    drawPath(Path().apply {
                        moveTo(5f, 16f)
                        quadraticTo(3f, 16f, 3f, 14f)
                        lineTo(3f, 5f)
                        quadraticTo(3f, 3f, 5f, 3f)
                        lineTo(14f, 3f)
                        quadraticTo(16f, 3f, 16f, 5f)
                    }, color, style = stroke)
                }
                Glyph.Refresh -> {
                    arc(3f, 3f, 18f, 18f, 20f, 315f)
                    line(21, 3, 21, 9)
                    line(21, 9, 15, 9)
                }
                Glyph.Eye, Glyph.EyeOff -> {
                    drawPath(Path().apply {
                        moveTo(2f, 12f)
                        quadraticTo(12f, -2f, 22f, 12f)
                        quadraticTo(12f, 26f, 2f, 12f)
                    }, color, style = stroke)
                    drawCircle(color, 3f, Offset(12f, 12f), style = stroke)
                    if (glyph == Glyph.EyeOff) line(4, 3, 20, 21)
                }
                Glyph.Book -> {
                    box(4f, 3f, 16f, 18f, 2f)
                    line(4, 17, 20, 17)
                    line(8, 8, 15, 8)
                }
                Glyph.Chat -> drawPath(Path().apply {
                    moveTo(6f, 4f)
                    lineTo(18f, 4f)
                    quadraticTo(21f, 4f, 21f, 7f)
                    lineTo(21f, 14f)
                    quadraticTo(21f, 17f, 18f, 17f)
                    lineTo(11f, 17f)
                    lineTo(5f, 21f)
                    lineTo(5f, 17f)
                    quadraticTo(3f, 17f, 3f, 14f)
                    lineTo(3f, 7f)
                    quadraticTo(3f, 4f, 6f, 4f)
                    moveTo(8f, 10f)
                    lineTo(16f, 10f)
                }, color, style = stroke)
                Glyph.Spark -> {
                    drawPath(Path().apply {
                        moveTo(10f, 4f)
                        quadraticTo(11f, 12f, 18f, 13f)
                        quadraticTo(11f, 14f, 10f, 21f)
                        quadraticTo(9f, 14f, 2f, 13f)
                        quadraticTo(9f, 12f, 10f, 4f)
                    }, color, style = stroke)
                    line(18, 2, 18, 8)
                    line(15, 5, 21, 5)
                }
                Glyph.Lock -> {
                    box(5f, 10f, 14f, 11f, 2f)
                    arc(8f, 3f, 8f, 10f, 180f, 180f)
                    line(8, 8, 8, 10)
                    line(16, 8, 16, 10)
                    line(12, 14, 12, 17)
                }
                Glyph.Close -> {
                    line(6, 6, 18, 18)
                    line(6, 18, 18, 6)
                }
            }
        }
    }
}

@Composable
internal fun BrandIcon(inverse: Boolean = false) {
    Box(
        Modifier.size(34.dp).background(if (inverse) Mint else Ink, RoundedCornerShape(11.dp)),
        contentAlignment = Alignment.Center,
    ) {
        Mark(Glyph.Wave, Modifier.size(21.dp), color = if (inverse) Ink else Mint)
    }
}
