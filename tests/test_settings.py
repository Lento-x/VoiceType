"""Windows settings tests use only the disposable desktop from run_isolated.py."""
from __future__ import annotations

import copy
import os
from pathlib import Path
import tempfile
import threading
import time
import tkinter as tk
import unittest
from unittest.mock import Mock, patch
from types import SimpleNamespace

from config import APP_VERSION, ConfigManager
from hotkey import HoldHotkeyListener, WM_KEYDOWN, WM_KEYUP, WM_XBUTTONDOWN, WM_XBUTTONUP
from hotkey_keys import MOUSE_LABELS
from provider_catalog import AUDIO_MODES, Catalog, CatalogError
from settings_ui import SettingsWindow, _valid_base_url
from ui import StatusCapsule, TrayManager


class EndpointTest(unittest.TestCase):
    def test_valid_endpoint_and_invalid_drafts(self):
        for value in ("", "https://api.example/v1", "http://127.0.0.1:1234/compatible-mode/v1"):
            self.assertTrue(_valid_base_url(value))
        for value in ("missing.scheme", "https://", "https://host:bad", "ftp://host",
                      "https://bad host", "https://key@host", "https://host/?key=123"):
            self.assertFalse(_valid_base_url(value))


@unittest.skipUnless(os.getenv("VT_TEST_DESKTOP") == "private", "Use tests/run_isolated.py")
class SettingsTest(unittest.TestCase):
    def setUp(self):
        base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, DEEPSEEK_API_KEY="env-unit-test"))
        (base / ".env").touch()
        self.cm = ConfigManager(base / "config.yaml", base / ".env")
        self.cm.data["provider"] = "deepseek"
        self.cm.data["providers"]["deepseek"]["api_key"] = ""
        self.cm.data["audio"]["device"] = 118
        self.cm.save()
        self.enterContext(patch("settings_ui.is_autostart_enabled", return_value=False))
        self.startup = self.enterContext(patch("settings_ui.set_autostart", return_value=(True, "")))
        self.enterContext(patch("settings_ui._list_input_devices", return_value=[("系统默认", None), ("USB 测试", 3)]))
        self.dialog = self.enterContext(patch("settings_ui.messagebox"))
        self.saved = Mock()
        self.root = tk.Tk()
        self.root.withdraw()
        self.addCleanup(self.root.destroy)
        self.view = SettingsWindow(self.root, self.cm, self.saved, catalog_loader=None)
        self.addCleanup(self.view.close)
        self.view.open()
        self.root.update()
        self.assertFalse(self.view._dirty)

    def test_secret_stays_masked_and_is_not_copied_from_env(self):
        view = self.view
        self.assertIn(APP_VERSION, view._win.title())
        entry, reveal = view._keys["deepseek"]
        self.assertEqual("", entry.get())
        self.assertEqual("已读取环境变量", view._providers["deepseek"].subtitle)
        view._deepseek_key_var.set("fake-secret")
        self.assertTrue(entry.cget("show"))
        reveal.invoke()
        self.assertFalse(entry.cget("show"))
        view._pick_provider("gemini")
        self.assertTrue(entry.cget("show"))
        view._pick_provider("deepseek")
        reveal.invoke()
        view._select_page("input")
        self.assertTrue(entry.cget("show"))
        self.assertEqual("fake-secret", entry.get())
        view.close()
        self.assertEqual("", view._deepseek_key_var.get())
        self.assertFalse(view._traces)
        view.open()
        self.root.update()
        self.assertEqual("", view._deepseek_key_var.get())
        self.assertFalse(view._dirty)
        self.assertNotIn("env-unit-test", self.cm.config_path.read_text(encoding="utf-8"))

    def test_record_confirm_undo_save_and_restart(self):
        view = self.view
        listener = view._hotkey_listener = HoldHotkeyListener("f8", Mock(), Mock())
        view._select_page("input")
        self.root.update()
        with patch("settings_hotkeys.messagebox") as alerts:
            view._record_shortcut()
            self.root.update()
            dialog = view._shortcut_dialog
            self.assertIsNotNone(dialog, (alerts.mock_calls, self.dialog.mock_calls))
            for msg in (WM_KEYDOWN, WM_KEYUP):
                listener._win32_event_filter(msg, SimpleNamespace(vkCode=0x77, flags=16))
            dialog._poll()
            self.assertEqual(dialog.preview.cget("text"), "F8")
            dialog.retry_button.invoke()
            for msg in (WM_KEYDOWN, WM_KEYUP):
                for v in (0xA3, 0xA0, 0x78):
                    listener._win32_event_filter(msg, SimpleNamespace(vkCode=v, flags=0))
            dialog._poll()
            self.assertEqual(dialog.preview.cget("text"), "Ctrl + Shift + F9")
            dialog.sided.set(True)
            dialog.confirm_button.invoke()
            self.assertEqual(view._hotkey_var.get(), "右 Ctrl + 左 Shift + F9")
            view._record_shortcut(True)
            self.root.update()
            for msg in (WM_XBUTTONDOWN, WM_XBUTTONUP):
                listener._mouse_filter(msg, SimpleNamespace(mouseData=2 << 16, flags=0))
            view._shortcut_dialog._poll()
            view._shortcut_dialog.confirm()
            self.assertEqual(view._mouse_hotkey_var.get(), MOUSE_LABELS["xbutton2"])
            self.assertTrue(listener._event_queue.empty())
            self.assertTrue(view._dirty)
            self.assertEqual(self.cm.data["mouse_hotkey"], "")
            view._suppress_mouse_var.set(False)
            view._allow_injected_var.set(False)
            view._save_and_apply()
            self.saved.assert_called_once()
            self.assertFalse(alerts.mock_calls)
        data = ConfigManager(self.cm.config_path, self.cm.env_path).data
        self.assertEqual(data["hotkey"], "ctrl_r+shift_l+f9")
        self.assertEqual(data["mouse_hotkey"], "xbutton2")
        self.assertFalse(data["suppress_mouse_hotkey"])
        self.assertFalse(data["allow_injected_hotkey"])
        self.startup.assert_not_called()

    def test_shortcut_capture_restores_on_cancel_timeout_failure_and_destroy(self):
        view = self.view
        listener = view._hotkey_listener = HoldHotkeyListener("f8", Mock(), Mock())
        for mode in ("escape", "destroy", "timeout", "failed", "close"):
            with self.subTest(mode=mode), patch("settings_hotkeys.messagebox") as alerts:
                view._select_page("input")
                self.root.update()
                view._record_shortcut()
                dialog = view._shortcut_dialog
                self.assertIsNotNone(dialog)
                if mode == "escape":
                    for msg in (WM_KEYDOWN, WM_KEYUP):
                        listener._win32_event_filter(msg, SimpleNamespace(vkCode=27, flags=0))
                    dialog._poll()
                elif mode == "timeout":
                    dialog.deadline = 0
                    dialog._poll()
                elif mode == "destroy":
                    dialog.win.destroy()
                elif mode == "failed":
                    with patch.object(listener, "capture_preview", side_effect=OSError("test")):
                        dialog._poll()
                    alerts.showerror.assert_called_once()
                else:
                    view.close()
                self.assertIsNone(view._shortcut_dialog)
                self.assertIsNone(listener._capture)
                self.assertFalse(view._dirty)
                for msg in (WM_KEYDOWN, WM_KEYUP):
                    listener._win32_event_filter(msg, SimpleNamespace(vkCode=0x77, flags=0))
                self.assertEqual(listener._event_queue.get_nowait(), "press")
                self.assertEqual(listener._event_queue.get_nowait(), "release")
                view.close()
                view.open()
                self.root.update()

    def test_page_switch_and_save_preserve_unplugged_device_and_tray_changes(self):
        view = self.view
        self.assertEqual(118, view._resolve_selected_device())
        view._nav_buttons["context"].invoke()
        view._vocab_text.delete("1.0", "end")
        view._vocab_text.insert("1.0", "  见在\n\n 违在 ")
        self.root.update()
        self.assertTrue(view._dirty)
        view._select_page("appearance")
        view._opacity_var.set(.63)
        view._show_waveform_var.set(False)
        self.assertEqual(.63, view.draft_appearance()["opacity"])
        self.assertFalse(view.draft_appearance()["show_waveform"])
        self.cm.data["provider"] = "gemini"
        self.cm.data["mode"] = "verbatim"
        self.cm.data["context"]["enabled"] = not self.cm.context_config["enabled"]
        enabled = self.cm.context_config["enabled"]
        self.cm.save()
        view._save_and_apply()
        self.saved.assert_called_once_with()
        self.startup.assert_not_called()
        self.dialog.showerror.assert_not_called()
        self.assertIsNone(view._win)
        data = self.cm.load()
        self.assertEqual(data["audio"]["device"], 118)
        self.assertEqual(data["provider"], "gemini")
        self.assertEqual(data["mode"], "verbatim")
        self.assertEqual(data["ui"]["opacity"], .63)
        self.assertEqual(data["context"]["enabled"], enabled)
        self.assertEqual(data["custom_vocabulary"], ["见在", "违在"])

    def test_multiline_privacy_list_survives_tab_switch_and_save(self):
        view = self.view
        view._select_page("context")
        view._blacklist_text.replace("1.0", "end-1c", "keepass, 应用甲，应用乙 \n\n 资料 ")
        self.root.update()
        self.assertTrue(view._dirty)
        view._select_page("input")
        view._save_and_apply()
        self.saved.assert_called_once_with()
        self.assertEqual(["keepass", "应用甲", "应用乙", "资料"], self.cm.load()["context"]["privacy_blacklist"])
        view.open()
        view._reset_blacklist()
        self.root.update()
        self.assertTrue(view._dirty)
        self.assertIn("1password", view._blacklist_text.get("1.0", "end-1c"))
        view.close()
        self.assertEqual(["keepass", "应用甲", "应用乙", "资料"], self.cm.load()["context"]["privacy_blacklist"])

    def test_invalid_values_keep_draft_visible_and_disk_untouched(self):
        view = self.view
        old = self.cm.config_path.read_bytes()
        for name, value, page in [
            ("_min_dur_var", "NaN", "input"),
            ("_restore_delay_var", "-3", "input"),
            ("_hotkey_var", "ctrl++x", "input"),
            ("_hotkey_var", "Ctrl + Alt + Delete", "input"),
            ("_hotkey_var", "Win+L", "input"),
            ("_ctx_max_chars_var", "0", "context"),
            ("_deepseek_min_chars_var", "wrong", "models"),
            ("_bailian_base_url_var", "wrong", "models"),
        ]:
            var = getattr(view, name)
            initial = var.get()
            var.set(value)
            view._save_and_apply()
            self.root.update()
            self.assertEqual(page, view._active_page)
            self.assertEqual(value, var.get())
            self.assertTrue(view._fields[str(var)].winfo_ismapped(), name)
            self.assertEqual(old, self.cm.config_path.read_bytes())
            self.saved.assert_not_called()
            self.dialog.showerror.assert_called_once()
            self.dialog.reset_mock()
            var.set(initial)

    def test_reload_conflict_and_failed_write_leave_runtime_intact(self):
        view = self.view
        view._hotkey_var.set("f8")
        self.cm.data["ui"]["opacity"] = .44
        view._save_and_apply()
        self.assertEqual("配置已更新", self.dialog.showerror.call_args.args[0])
        self.cm.data = copy.deepcopy(view._initial)
        runtime = self.cm.data
        with patch.object(self.cm, "save", side_effect=OSError("read only")):
            view._save_and_apply()
        self.assertEqual("保存失败", self.dialog.showerror.call_args.args[0])
        self.assertIs(runtime, self.cm.data)
        self.assertEqual("f8", view._hotkey_var.get())
        self.saved.assert_not_called()
        self.assertTrue(view._win.winfo_exists())

    def test_cancelled_close_keeps_drafts_or_discards_as_requested(self):
        view = self.view
        view._pick_mode("verbatim")
        view._device_var.set("USB 测试")
        self.assertEqual(view._resolve_selected_device(), 3)
        self.dialog.askyesnocancel.return_value = None
        view._confirm_close()
        self.assertTrue(view._win.winfo_exists())
        self.dialog.askyesnocancel.return_value = False
        view._confirm_close()
        self.assertIsNone(view._win)
        self.saved.assert_not_called()

    def test_minimum_opacity_survives_reopen_and_slider_is_bounded(self):
        view = self.view
        view.close()
        self.cm.data["ui"]["opacity"] = .36
        view.open()
        view._select_page("appearance")
        self.root.update()
        self.assertEqual(.36, view.draft_appearance()["opacity"])
        view._opacity_scale._set(0)
        self.assertEqual(.35, view.draft_appearance()["opacity"])
        view._opacity_scale._set(120)
        self.assertEqual("100%", view._opacity_label_var.get())
        view._opacity_scale._set(36)
        self.assertFalse(view._dirty)

    def test_voice_cue_volume_is_local_to_application_and_preview_is_explicit(self):
        view = self.view
        view.close()
        preview = view._on_preview_sound = Mock()
        view.open()
        view._select_page("appearance")
        self.root.update()
        view._volume_scale._set(0)
        self.assertEqual(0, view._volume_var.get())
        view._volume_scale._set(12)
        preview.assert_not_called()
        def descendants(parent):
            for child in parent.winfo_children():
                yield child
                yield from descendants(child)
        button = next(w for w in descendants(view._pages["appearance"])
                      if getattr(w, "title", "") == "试听起止音")
        button.invoke()
        preview.assert_called_once_with(.12)
        self.assertEqual(.2, self.cm.data["sound_feedback"]["volume"])
        self.assertTrue(view._fast_start_var.get())
        view._fast_start_var.set(False)
        view._save_and_apply()
        self.cm.load()
        self.assertEqual(.12, self.cm.data["sound_feedback"]["volume"])
        self.assertFalse(self.cm.data["audio"]["fast_start"])

    def test_history_opt_in_and_opt_out_survive_save_and_reload(self):
        view = self.view
        for exclude in (False, True):
            view._select_page("input")
            self.root.update()
            self.assertEqual(view._exclude_history_var.get(), not exclude)
            view._exclude_history_var.set(exclude)
            view._save_and_apply()
            self.dialog.showerror.assert_not_called()
            self.assertIs(self.cm.load()["exclude_from_clipboard_history"], exclude)
            view.open()
            self.root.update()
            self.assertEqual(view._exclude_history_var.get(), exclude)

    def test_models_only_save_preserves_unopened_text_pages(self):
        view = self.view
        view.close()
        self.cm.data["system_prompt"] = "  保留提示词开头和末尾  \n"
        self.cm.data["custom_vocabulary"] = ["后验检验", "一行, 两词"]
        self.cm.data["context"]["privacy_blacklist"] = ["程序, 标题", "密码框"]
        expected = copy.deepcopy(self.cm.data)
        view.open()
        self.root.update()
        self.assertEqual({"models"}, set(view._pages))
        self.assertFalse(view._text_before)
        view._pick_provider("gemini")
        view._save_and_apply()
        self.saved.assert_called_once_with()
        for name in ("system_prompt", "verbatim_prompt", "custom_vocabulary", "context"):
            self.assertEqual(expected[name], self.cm.data[name])

    def test_late_prompt_page_tracks_edits_and_preserves_unsaved_text(self):
        view = self.view
        view._select_page("prompts")
        self.root.update()
        self.assertFalse(view._dirty)
        prompt = view._sys_prompt_text
        prompt.insert("end-1c", "追加说明")
        self.root.update()
        self.assertTrue(view._dirty)
        view._select_page("models")
        view._select_page("prompts")
        self.assertIs(prompt, view._sys_prompt_text)
        self.assertTrue(prompt.get("1.0", "end-1c").endswith("追加说明"))
        prompt.edit_undo()
        self.root.update()
        self.assertFalse(view._dirty)
        view.close()
        self.assertFalse(view._text_before)

    def test_first_map_and_refresh_keep_form_geometry_and_caret_stable(self):
        view = self.view
        view.close()
        widths = []
        def record(event):
            if view._forms.get("deepseek") is event.widget:
                widths.append(event.width)
        self.root.bind_all("<Configure>", record, add="+")
        self.addCleanup(self.root.unbind_all, "<Configure>")
        view.open()
        self.root.update()
        self.assertTrue(widths)
        self.assertEqual(1.0, view._win.attributes("-alpha"))
        self.assertEqual({view._forms["deepseek"].winfo_width()}, set(widths))
        manager = view._provider_forms
        combo = manager.dropdowns["deepseek"][0][0]
        combo.icursor(3)
        def geometry():
            active = view._provider_var.get()
            return [(w.winfo_rootx(), w.winfo_rooty(), w.winfo_width(), w.winfo_height())
                    for w in (view._scroll_canvas, view._forms[active], manager.dropdowns[active][0][0],
                              view._modes["smart"], manager.status[active])]
        for provider in ("gemini", "deepseek", "bailian"):
            view._pick_provider(provider)
            self.root.update()
            initial = geometry()
            for text in ("正在获取可用模型，仍可手动填写。", "已获取 3000 个模型 · 同类优先，可展开或搜索",
                         "无法连接模型服务，请检查网络和接口地址，沿用上次列表。"):
                manager._note(provider, text)
                self.root.update()
                self.assertEqual(initial, geometry(), provider)
        view._pick_provider("deepseek")
        self.root.update()
        old = geometry()
        manager.loader = lambda *_: Catalog(("one", "two"), (), ("two",))
        manager.load("deepseek", manual=True)
        self.wait_for_models()
        self.root.update()
        self.assertEqual(old, geometry())
        self.assertEqual(3, combo.index("insert"))
        self.assertFalse(view._dirty)

    def test_draft_keeps_advanced_models_and_applies_hotkey(self):
        view = self.view
        view._pick_provider("bailian")
        view._bailian_key_var.set("test-b")
        view._bailian_model_var.set("qwen3-asr-flash")
        view._bailian_polish_model_var.set("test-model")
        view._pick_provider("gemini")
        view._gemini_key_var.set("test-g")
        view._hotkey_var.set(" F8 ")
        view._autostart_var.set(True)
        view._save_and_apply()
        self.saved.assert_called_once()
        self.startup.assert_called_once_with(True)
        data = self.cm.load()
        self.assertEqual("gemini", self.cm.provider)
        self.assertEqual("test-b", self.cm.get_api_key("bailian"))
        self.assertEqual("test-g", self.cm.get_api_key("gemini"))
        self.assertEqual("test-model", data["providers"]["bailian"]["polish_model"])
        self.assertEqual("f8", data["hotkey"])

    def test_custom_providers_save_reload_rename_filter_and_remove(self):
        view = self.view
        manager = view._provider_forms
        ids = []
        for name, key, address in (("供应甲", "key-1", "https://one.test/v1/audio/transcriptions"),
                                   ("供应乙", "key-2", "https://two.test/chat/completions")):
            manager.add()
            provider = view._provider_var.get()
            ids.append(provider)
            fields = manager.custom[provider]
            fields["name"].set(name)
            fields["api_key"].set(key)
            fields["base_url"].set(address)
            fields["model"].set("voice-" + key)
            fields["polish_model"].set("text-" + key)
            self.assertTrue(view._keys[provider][0].cget("show"))
        self.assertEqual(AUDIO_MODES["chat"], fields["audio_mode"].get())
        self.assertNotEqual(ids[0], ids[1])
        self.assertTrue(view._dirty)
        view._save_and_apply()
        self.saved.assert_called_once()
        data = self.cm.load()
        self.assertEqual(ids[1], self.cm.provider)
        self.assertEqual("https://two.test/", self.cm.get_provider_config()["base_url"])
        self.assertEqual("chat", self.cm.get_provider_config()["audio_mode"])
        self.assertEqual("key-1", self.cm.get_api_key(ids[0]))
        self.assertEqual("key-2", self.cm.get_api_key(ids[1]))
        self.assertEqual("text-key-2", data["providers"][ids[1]]["polish_model"])
        view.open()
        self.root.update()
        self.assertFalse(view._dirty)
        manager = view._provider_forms
        manager.picker.current(0)
        manager._choose(None)
        self.assertEqual(ids[0], view._provider_var.get())
        manager.custom[ids[0]]["name"].set("甲改名")
        self.assertIn("甲改名", manager.picker.get())
        view._pick_provider(ids[1])
        old_key = view._key_vars[ids[1]]
        old_form = view._forms[ids[1]]
        with patch("settings_providers.messagebox.askyesno", side_effect=[False, True]):
            manager.delete()
            self.assertIn(ids[1], manager.custom)
            manager.delete()
        self.assertNotIn(ids[1], manager.custom)
        self.assertEqual("", old_key.get())
        self.assertFalse(old_key.trace_info())
        self.assertFalse(old_form.winfo_exists())
        self.assertNotIn(ids[1], view._key_vars)
        self.assertIn(ids[1], self.cm.provider_labels())
        view._save_and_apply()
        self.cm.load()
        self.assertNotIn(ids[1], self.cm.provider_labels())
        self.assertEqual("甲改名", self.cm.provider_labels()[ids[0]])
        self.assertEqual(ids[0], self.cm.provider)

    def test_repeated_profile_removal_releases_traces_and_pending_result(self):
        view = self.view
        manager = view._provider_forms
        trace_count, field_count = len(view._traces), len(view._fields)
        with patch("settings_providers.messagebox.askyesno", return_value=True):
            for i in range(4):
                manager.add()
                key = view._provider_var.get()
                fields = manager.custom[key]
                fields["api_key"].set("fixture")
                stop = manager.requests[key] = threading.Event()
                manager.results.put((key, stop, Catalog(("old",), ("old",), ())))
                manager.delete()
                self.assertTrue(stop.is_set())
                manager._poll()
                self.root.update()
                self.assertNotIn(key, manager.fetched)
                self.assertNotIn(key, view._forms)
                self.assertNotIn(key, manager.status)
                self.assertEqual(trace_count, len(view._traces))
                self.assertEqual(field_count, len(view._fields))
                self.assertFalse(view._dirty)

    def test_invalid_custom_draft_never_writes_and_cancel_discards(self):
        view = self.view
        before = self.cm.config_path.read_bytes()
        manager = view._provider_forms
        manager.add()
        fields = manager.custom[view._provider_var.get()]
        for name, bad, good in (("name", "DeEpSeeK", "有效名称"),
                                ("base_url", "https://bad.host/?key=secret", "https://my.test/v1"),
                                ("model", "", "chosen-model")):
            fields[name].set(bad)
            view._pick_provider("gemini")
            view._save_and_apply()
            self.assertIn(view._provider_var.get(), manager.custom)
            self.dialog.showerror.assert_called_once()
            self.dialog.reset_mock()
            self.saved.assert_not_called()
            fields[name].set(good)
        view.close()
        self.assertEqual(before, self.cm.config_path.read_bytes())

    def wait_for_models(self):
        until = time.monotonic() + 4
        manager = self.view._provider_forms
        while manager.requests and time.monotonic() < until:
            self.root.update()
            time.sleep(.01)
        self.assertFalse(manager.requests)

    def test_catalog_auto_load_filter_and_retry_without_changing_selection(self):
        view = self.view
        view.close()
        sample = Catalog(("chat-other", "chat-test"), (), ("chat-test",))
        loader = view._catalog_loader = Mock(side_effect=[sample, CatalogError("连接中断")])
        view.open()
        self.wait_for_models()
        manager = view._provider_forms
        self.assertEqual(1, loader.call_count)
        self.assertEqual(("deepseek", "https://api.deepseek.com", "env-unit-test"), loader.call_args.args[:3])
        self.assertFalse(view._dirty)
        combo = view._fields[str(view._deepseek_chat_model_var)]
        self.assertEqual("chat-test", combo.cget("values")[0])
        view._deepseek_chat_model_var.set("other")
        manager._suggest("deepseek", *manager.dropdowns["deepseek"][0])
        self.assertEqual(("chat-other",), combo.cget("values"))
        manager.refresh["deepseek"].invoke()
        self.wait_for_models()
        self.assertEqual(sample, manager.fetched["deepseek"])
        self.assertIn("沿用", manager.status["deepseek"].cget("text"))
        self.assertEqual("other", view._deepseek_chat_model_var.get())
        view._deepseek_key_var.set("draft-secret")
        self.assertNotIn("deepseek", manager.fetched)
        view._pick_provider("deepseek")
        self.assertEqual(2, loader.call_count)

    def test_search_and_cancel_do_not_replace_current_model(self):
        view = self.view
        manager = view._provider_forms
        manager.fetched["deepseek"] = Catalog(("chat-A", "chat-b", "audio-3"), (), ("chat-A", "chat-b"))
        combo, draft, *_ = manager.dropdowns["deepseek"][0]
        before = draft.get()
        button = combo.master.grid_slaves(row=0, column=2)[0]
        button.invoke()
        self.root.update()
        picker = manager.chooser
        self.assertEqual("●", view._keys["deepseek"][0].cget("show"))
        self.assertEqual(4, len(picker.rows))
        picker.query.set("  NOTHING  ")
        self.root.update()
        self.assertFalse(picker.list.get_children())
        picker.choose()
        self.assertIsNotNone(manager.chooser)
        picker.query.set("CHAT-")
        self.root.update()
        self.assertEqual(2, len(picker.list.get_children()))
        picker.move(1)
        self.root.update()
        self.assertEqual("chat-b", picker.detail.get())
        self.assertEqual(before, draft.get())
        self.assertFalse(view._dirty)
        picker.close()
        self.assertIsNone(manager.chooser)
        self.assertIsNone(view._win.grab_current())
        self.assertEqual(before, draft.get())
        button.invoke()
        manager.chooser.query.set("CHAT-a")
        manager.chooser.choose()
        self.assertEqual("chat-A", draft.get())
        self.assertTrue(view._dirty)
        self.assertIsNone(manager.chooser)

    def test_search_refreshes_in_place_and_closes_on_key_change(self):
        view = self.view
        manager = view._provider_forms
        combo, draft, *_ = manager.dropdowns["deepseek"][0]
        before = draft.get()
        combo.master.grid_slaves(row=0, column=2)[0].invoke()
        picker = manager.chooser
        picker.query.set("provider")
        manager.loader = lambda *_: Catalog(("provider-1", "test"), (), ("provider-1",))
        manager.load("deepseek", manual=True)
        self.wait_for_models()
        self.root.update()
        self.assertEqual("provider-1", picker.detail.get())
        self.assertEqual(before, draft.get())
        self.assertFalse(view._dirty)
        view._deepseek_key_var.set("new-draft-key")
        self.assertIsNone(manager.chooser)
        self.assertIsNone(view._win.grab_current())

    def test_ignore_late_models_when_address_changes_and_window_closes(self):
        view = self.view
        started, finish, done = threading.Event(), threading.Event(), threading.Event()
        def delayed(provider, base, key, cancelled):
            started.set()
            finish.wait(5)
            if cancelled():
                done.set()
            return Catalog(("old",), ("old",), ())
        manager = view._provider_forms
        manager.loader = delayed
        manager.load("deepseek")
        self.assertTrue(started.wait(2))
        view._deepseek_base_url_var.set("https://second.test/v1")
        view._pick_provider("deepseek")
        self.assertFalse(manager.requests)
        finish.set()
        self.assertTrue(done.wait(2))
        self.root.update()
        self.assertFalse(manager.fetched)
        view.close()
        self.assertIsNone(manager.timer)

    def test_tray_reads_dynamic_profiles_and_targets_the_chosen_id(self):
        change = Mock()
        with patch("ui.pystray.Icon"):
            tray = TrayManager(lambda: self.cm.provider, lambda: "smart", lambda: "f8",
                               Mock(), Mock(), change, Mock(), Mock(), Mock(), Mock(), Mock(),
                               get_provider_labels=self.cm.provider_labels)
        menu = tray._build_menu().items[4].submenu
        self.assertEqual(3, len(menu.items))
        self.cm.data["providers"]["custom_mock"] = {"type": "openai", "name": "试用"}
        self.cm.data["provider"] = "custom_mock"
        self.assertIn("试用", tray._build_tooltip())
        self.assertIn(APP_VERSION, tray._build_tooltip())
        self.assertEqual(4, len(menu.items))
        self.assertTrue(menu.items[3].checked)
        menu.items[3](None)
        change.assert_called_once_with("custom_mock")
        self.cm.data["providers"].pop("custom_mock")
        self.assertEqual(3, len(menu.items))


@unittest.skipUnless(os.getenv("VT_TEST_DESKTOP") == "private", "Use tests/run_isolated.py")
class CapsulePriorityTest(unittest.TestCase):
    def test_real_capture_preempts_preview_and_rejects_new_preview(self):
        capsule = StatusCapsule(position="bottom_center", opacity=.92, show_waveform=True)
        states = []

        def remember():
            states.append((capsule._state, capsule._sub_text, capsule.position,
                           capsule.opacity, capsule.show_waveform))

        capsule.preview_demo("top_right", .55, False)
        capsule.run_on_main_thread(remember)
        capsule.show_listening("录音", "测试")
        capsule.run_on_main_thread(remember)
        capsule.preview_demo("top_right", .65, False)
        capsule.run_on_main_thread(remember)
        capsule.stop()
        capsule.run()
        self.assertEqual(states[0], ("listening", "预览", "top_right", .55, False))
        self.assertEqual(states[1], ("listening", "测试", "bottom_center", .92, True))
        self.assertEqual(states[1], states[2])


@unittest.skipUnless(os.getenv("VT_TEST_DESKTOP") == "private", "Use tests/run_isolated.py")
class NativeInputTest(unittest.TestCase):
    def test_live_uia_distinguishes_two_edit_controls_and_password(self):
        """Query our own hidden windows by handle, without ever changing keyboard focus."""
        from concurrent.futures import ThreadPoolExecutor
        import time
        import comtypes.client
        from clipboard_paste import user32
        from context_reader import _runtime_id

        root = tk.Tk()
        self.addCleanup(root.destroy)
        root.withdraw()
        root.update()
        # Three sibling Win32 EDIT windows under one owner. ES_PASSWORD = 0x20.
        fields = [user32.CreateWindowExW(0, "EDIT", "", 0x40000000 | style,
                                         0, n * 40, 180, 35, root.winfo_id(), None, None, None)
                  for n, style in enumerate((0, 0, 0x20))]
        self.assertTrue(all(fields))

        def read_fields():
            comtypes.CoInitialize()
            try:
                comtypes.client.gen_dir = None
                mod = comtypes.client.GetModule("UIAutomationCore.dll")
                uia = comtypes.client.CreateObject("{ff48dba4-60ef-4201-aa87-54103eef594e}",
                                                  interface=mod.IUIAutomation)
                result = []
                for handle in [*fields, fields[0]]:
                    element = uia.ElementFromHandle(handle)
                    result.append((_runtime_id(element), bool(element.CurrentIsPassword)))
                del element, uia
                return result
            finally:
                comtypes.CoUninitialize()

        # The thread owning each EDIT pumps its messages during COM calls.
        with ThreadPoolExecutor(max_workers=1) as worker:
            job = worker.submit(read_fields)
            deadline = time.monotonic() + 20
            while not job.done() and time.monotonic() < deadline:
                root.update()
                time.sleep(.006)
            values = job.result(timeout=1)
        self.assertEqual(values[0], values[3])
        self.assertTrue(all(identifier for identifier, _ in values))
        self.assertEqual(len({identifier for identifier, _ in values}), 3)
        self.assertEqual([pw for _, pw in values], [False, False, True, False])
