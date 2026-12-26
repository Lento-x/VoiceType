package com.voicetype.android

import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.lifecycle.ViewModelProvider
import com.voicetype.android.data.SettingsRepository
import com.voicetype.android.service.VoiceTypeEngine
import com.voicetype.android.ui.VoiceTypeRootScreen
import com.voicetype.android.ui.VoiceTypeDrafts
import com.voicetype.android.ui.theme.VoiceTypeTheme
import com.voicetype.android.util.AccessibilityAutoHealer
import com.voicetype.android.util.AppDiagnostics
import com.voicetype.android.util.PermissionHelper

class MainActivity : ComponentActivity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        AppDiagnostics.init(applicationContext)
        VoiceTypeEngine.init(applicationContext)
        val repo = SettingsRepository.getInstance(applicationContext)
        PermissionHelper.applyExcludeFromRecents(this, repo.current.hideFromRecents)
        if (repo.current.masterEnabled) {
            AccessibilityAutoHealer.ensureAccessibilityEnabledIfPermitted(applicationContext, forceNow = true)
        }
        enableEdgeToEdge()
        val drafts = ViewModelProvider(this)[VoiceTypeDrafts::class.java]
        setContent {
            VoiceTypeTheme {
                VoiceTypeRootScreen(repo, drafts)
            }
        }
    }

    override fun onResume() {
        super.onResume()
        val repo = SettingsRepository.getInstance(applicationContext)
        PermissionHelper.applyExcludeFromRecents(this, repo.current.hideFromRecents)
        if (repo.current.masterEnabled) {
            AccessibilityAutoHealer.ensureAccessibilityEnabledIfPermitted(applicationContext, forceNow = true)
        }
    }

    override fun onStop() {
        val repo = SettingsRepository.getInstance(applicationContext)
        PermissionHelper.applyExcludeFromRecents(this, repo.current.hideFromRecents)
        super.onStop()
    }
}
