package com.carriez.flutter_hbb

import android.accessibilityservice.AccessibilityService
import android.accessibilityservice.GestureDescription
import android.accessibilityservice.GestureDescription.StrokeDescription
import android.graphics.Path
import android.view.ViewConfiguration

@android.annotation.TargetApi(26)
internal fun AccessibilityService.timedSwipe(
    x1: Int, y1: Int, x2: Int, y2: Int, durationMs: Long, hold: Boolean,
) {
    val path = Path().apply {
        moveTo(x1.toFloat(), y1.toFloat())
        lineTo(x2.toFloat(), y2.toFloat())
    }
    fun gesture(stroke: StrokeDescription) = GestureDescription.Builder().addStroke(stroke).build()
    if (!hold) {
        dispatchGesture(gesture(StrokeDescription(path, 0, durationMs)), null, null)
        return
    }

    // Keep the same finger down while the launcher picks up the shortcut.
    val start = Path().apply { moveTo(x1.toFloat(), y1.toFloat()) }
    val timeout = ViewConfiguration.getLongPressTimeout().toLong() + ViewConfiguration.getTapTimeout()
    val press = StrokeDescription(start, 0, timeout, true)
    dispatchGesture(gesture(press), object : AccessibilityService.GestureResultCallback() {
        override fun onCompleted(gestureDescription: GestureDescription) {
            val move = press.continueStroke(path, 0, durationMs, false)
            dispatchGesture(gesture(move), null, null)
        }
    }, null)
}
