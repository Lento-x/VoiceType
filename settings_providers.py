"""Saved providers, draft-only editing and asynchronous model discovery for Tk."""
from __future__ import annotations

import copy
from queue import Empty, SimpleQueue
import threading
import tkinter as tk
from tkinter import messagebox, ttk
from uuid import uuid4

from provider_catalog import AUDIO_MODES, BUILTINS, Catalog, CatalogError, custom_profiles, normalized_base
from settings_model_picker import ModelPicker
from settings_widgets import CARD, JADE, SUB, Control, font


def _query(load, provider, base, key, stop, results):
    """Only plain values go to this worker. A closed window cannot receive late UI calls."""
    try:
        result = load(provider, base, key, stop.is_set)
    except CatalogError as exc:
        result = str(exc)
    except Exception:
        result = "暂时无法获取模型，可以手动填写。"
    if not stop.is_set():
        results.put((provider, stop, result))


class ProviderForms:
    def __init__(self, owner, panel, providers):
        self.owner, self.panel, self.builtins = owner, panel, providers
        self.win = owner._win
        self.loader = owner._catalog_loader
        self.custom = {}
        self.urls = {key: getattr(owner, f"_{key}_base_url_var") for key in providers}
        self.status = {}
        self.refresh = {}
        self.dropdowns = {}
        self.fetched: dict[str, Catalog] = {}
        self.requests: dict[str, threading.Event] = {}
        self.results = SimpleQueue()
        self.timer = None
        self.chooser: ModelPicker | None = None
        self.original = copy.deepcopy(custom_profiles(owner._initial["providers"]))
        self.selector = bar = tk.Frame(panel, bg=CARD)
        self.picker = ttk.Combobox(bar, state="readonly", font=font(), style="VT.TCombobox", width=1)
        self.picker.pack(side="left", fill="x", expand=True)
        self.picker.bind("<MouseWheel>", owner._on_mousewheel)
        self.picker.bind("<<ComboboxSelected>>", self._choose)
        self.remove = Control(bar, owner._dp, "移除", self.delete, "link", width=63, height=36)
        self.remove.pack(side="right", padx=(owner._dp(6), 0))
        for key, profile in self.original.items():
            self._create(key, profile)
        self.initial_data = self.data()
        self._update_picker()

    def _choose(self, event):
        i = self.picker.current()
        if i >= 0:
            self.owner._pick_provider(list(self.custom)[i])

    def _update_picker(self):
        if not self.custom:
            self.selector.pack_forget()
            return
        if not self.selector.winfo_manager():
            # pack before the active form even when adding the first custom profile.
            current = next((f for f in self.owner._forms.values() if f.winfo_manager()), None)
            self.selector.pack(fill="x", pady=(self.owner._dp(9), 0), **({"before": current} if current else {}))
        active = self.owner._provider_var.get()
        self.picker.configure(values=[
            f"{i}   {fields['name'].get().strip() or '未命名供应商'}"
            for i, fields in enumerate(self.custom.values(), 1)
        ])
        if active in self.custom:
            self.picker.current(list(self.custom).index(active))
            if not self.remove.winfo_manager():
                self.remove.pack(side="right", padx=(self.owner._dp(6), 0))
        else:
            self.picker.set(f"切换自定义供应商  ·  {len(self.custom)} 家")
            self.remove.pack_forget()

    def add(self):
        names = {fields["name"].get().strip() for fields in self.custom.values()}
        n = 1
        while f"自定义供应商 {n}" in names:
            n += 1
        provider = "custom_" + uuid4().hex
        self._create(provider, {"name": f"自定义供应商 {n}", "type": "openai"})
        self.owner._pick_provider(provider)
        entry = self.owner._fields[str(self.custom[provider]["name"])]
        entry.focus_set()
        entry.selection_range(0, "end")
        self.owner._mark_dirty()

    def delete(self):
        provider = self.owner._provider_var.get()
        if provider not in self.custom:
            return
        name = self.custom[provider]["name"].get()
        if not messagebox.askyesno("移除供应商", f"移除「{name}」及其本地密钥？保存后生效。", parent=self.win):
            return
        self.invalidate(provider)
        fields = self.custom.pop(provider)
        # A long editing session can add and remove many profiles. Release
        # obsolete fields, Tk traces and callbacks immediately on the UI thread.
        self.owner._unwatch(fields.values())
        fields["api_key"].set("")
        for var in fields.values():
            self.owner._fields.pop(str(var), None)
        for registry in (self.owner._keys, self.owner._key_vars, self.urls, self.dropdowns,
                         self.refresh, self.status):
            registry.pop(provider, None)
        self.owner._forms.pop(provider).destroy()
        self.owner._pick_provider(next(iter(self.custom), "deepseek"))
        self.owner._mark_dirty()

    def _create(self, provider, profile):
        o = self.owner
        form = o._forms[provider] = tk.Frame(self.panel, bg=CARD)
        fields = self.custom[provider] = {
            name: tk.StringVar(self.win, value=str(profile.get(name) or ""))
            for name in ("name", "base_url", "api_key", "model", "polish_model")
        }
        fields["audio_mode"] = tk.StringVar(self.win, value=AUDIO_MODES.get(
            str(profile.get("audio_mode", "")), AUDIO_MODES["transcriptions"]))
        o._key_vars[provider] = fields["api_key"]
        self.urls[provider] = fields["base_url"]
        o._field(form, "供应商名称", fields["name"])
        o._field(form, "接口地址", fields["base_url"],
                 hint="可粘贴完整接口或 https://api.example.com/v1。只填域名时自动补 /v1。")
        o._field(form, "API 密钥", fields["api_key"], secret=provider,
                 hint="密钥以明文保存到本机配置。也可填 ${变量名}，从 .env 读取。")
        o._field(form, "音频接口", fields["audio_mode"], choices=list(AUDIO_MODES.values()), readonly=True)
        self.catalog_row(provider, form)
        self.model_field(provider, form, "语音模型", fields["model"], "audio")
        self.model_field(provider, form, "二段润色模型", fields["polish_model"], "text")
        o._hint(form, "文件转写接口返回逐字稿。智能模式要额外润色时，请填写可对话的文本模型。")
        for variable in fields.values():
            o._watch(variable, lambda *_: o._mark_dirty())
        o._watch(fields["name"], lambda *_: self._update_picker())
        o._watch(fields["audio_mode"], lambda *_: self._update_lists(provider))
        def match_route(*_):
            address = fields["base_url"].get().strip().rstrip("/")
            if address.endswith("/chat/completions"):
                fields["audio_mode"].set(AUDIO_MODES["chat"])
            elif address.endswith("/audio/transcriptions"):
                fields["audio_mode"].set(AUDIO_MODES["transcriptions"])
        o._watch(fields["base_url"], match_route)

    def data(self):
        reverse = {v: k for k, v in AUDIO_MODES.items()}
        result = {}
        for provider, fields in self.custom.items():
            values = {k: v.get().strip() for k, v in fields.items()}
            values["audio_mode"] = reverse.get(values["audio_mode"], "transcriptions")
            result[provider] = {**self.original.get(provider, {}), **values, "type": "openai"}
        return result

    def validate(self):
        names = set(BUILTINS.values())
        profiles = self.data()
        for key, profile in profiles.items():
            field = "name"
            try:
                name = profile["name"]
                if not name or len(name) > 40 or not name.isprintable():
                    raise ValueError("请填写 1 至 40 个字符的供应商名称。")
                if name.casefold() in {s.casefold() for s in names}:
                    raise ValueError("名称已使用，请给这个供应商另取一个名称。")
                names.add(name)
                field = "base_url"
                profile[field] = normalized_base(key, profile[field])
                field = "model"
                if not profile[field]:
                    raise ValueError("请从列表选择或手动填写语音模型。")
            except ValueError as exc:
                self.owner._pick_provider(key)
                self.owner._invalid("models", self.custom[key][field], str(exc))
                return None
        return profiles

    def catalog_row(self, provider, form):
        o, dp = self.owner, self.owner._dp
        bar = tk.Frame(form, bg=CARD)
        bar.pack(fill="x", pady=(dp(2), dp(3)))
        self.refresh[provider] = button = Control(bar, dp, "刷新模型", lambda: self.load(provider, True),
                                                "link", width=91, height=34)
        button.pack(side="right")
        self.status[provider] = status = o._label(bar, "", size=9, fg=SUB, wrap=True)
        # Reserve two lines so loading, success and error text never move
        # the model input (or the insertion caret) under the user's pointer.
        status.configure(height=2)
        status.pack(side="left", expand=True, fill="x")
        self.dropdowns[provider] = []
        o._watch(o._key_vars[provider], lambda *_: self.invalidate(provider))
        o._watch(self.urls[provider], lambda *_: self.invalidate(provider))
        self.invalidate(provider)

    def model_field(self, provider, parent, label, var, role, defaults=()):
        combo = self.owner._field(parent, label, var, choices=defaults)
        combo.configure(height=10, postcommand=lambda: self._suggest(provider, combo, var, role, defaults))
        self.dropdowns[provider].append((combo, var, role, defaults))
        dp = self.owner._dp

        def search(_event=None):
            if self.chooser is None:
                if not (defaults or self.fetched.get(provider) or provider in self.requests):
                    self._note(provider, "请先刷新模型，或直接输入模型名。")
                    combo.focus_set()
                    return "break"
                self.chooser = ModelPicker(self, provider, label, combo, var, role, defaults)
            return "break"

        combo.bind("<Control-f>", search)
        Control(combo.master, dp, "搜索", search, "link", width=60, height=38).grid(
            row=0, column=2, padx=(dp(4), 0))

    def audio_mode(self, provider):
        if provider not in self.custom:
            return ""
        selected = self.custom[provider]["audio_mode"].get()
        return next((code for code, title in AUDIO_MODES.items() if title == selected), "")

    def _suggest(self, provider, combo, var, role, defaults, filter_query=True):
        catalog = self.fetched.get(provider)
        remote = catalog.choices(role, self.audio_mode(provider)) if catalog else ()
        values = tuple(dict.fromkeys((*remote, *defaults)))
        typed = var.get().strip()
        if filter_query and typed and typed not in values:
            matches = tuple(v for v in values if typed.casefold() in v.casefold())
            values = matches or values
        combo.configure(values=values)

    def _update_lists(self, provider):
        for args in self.dropdowns.get(provider, ()):
            self._suggest(provider, *args, filter_query=False)

    def _note(self, provider, text, ok=False):
        self.status[provider].configure(text=text, fg=JADE if ok else SUB)
        button = self.refresh[provider]
        button.title = "获取中…" if provider in self.requests else "刷新模型"
        button.redraw()

    def _key(self, provider):
        names = self.builtins[provider][1] if provider in self.builtins else ()
        return self.owner._config.resolve_api_key(self.owner._key_vars[provider].get(), names)

    def invalidate(self, provider):
        if self.chooser and self.chooser.provider == provider:
            self.chooser.close()
        pending = self.requests.pop(provider, None)
        if pending:
            pending.set()
        self.fetched.pop(provider, None)
        self._update_lists(provider)
        self._note(provider, "填写后可刷新模型，也能直接输入模型名。" if not self._key(provider)
                   else "可用当前密钥刷新模型，也能手动填写。")

    def selected(self, provider):
        if self.chooser and self.chooser.provider != provider:
            self.chooser.close()
        self._update_picker()
        self.load(provider, manual=False)

    def load(self, provider, manual=False):
        if self.loader is None or provider in self.requests or (not manual and provider in self.fetched):
            return
        key = self._key(provider)
        if not key:
            if manual:
                self._note(provider, "请先填写 API 密钥。")
            return
        address = self.urls[provider].get().strip()
        saved = self.owner._initial["providers"].get(provider, {})
        # Never stream partial keys or send an existing credential to a host being typed.
        if not manual and (key != self.owner._config.get_api_key(provider) or address != saved.get("base_url")):
            return
        try:
            base = normalized_base(provider, address)
        except ValueError as exc:
            self._note(provider, str(exc))
            return
        stop = self.requests[provider] = threading.Event()
        self._note(provider, "正在获取可用模型，仍可手动填写。")
        threading.Thread(target=_query, args=(self.loader, provider, base, key, stop, self.results),
                         daemon=True, name="VoiceType-Models").start()
        self._poll()

    def _poll(self):
        if self.timer is not None:
            return
        while True:
            try:
                provider, stop, result = self.results.get_nowait()
            except Empty:
                break
            if self.requests.get(provider) is not stop:
                continue
            self.requests.pop(provider)
            if isinstance(result, Catalog):
                self.fetched[provider] = result
                self._update_lists(provider)
                prefix = "部分结果" if result.partial else "已获取"
                self._note(provider, f"{prefix} {len(result.ids)} 个模型 · 同类优先，可展开或搜索", True)
            else:
                suffix = "，沿用上次列表。" if provider in self.fetched else ""
                self._note(provider, result.rstrip("。") + suffix)
            if self.chooser and self.chooser.provider == provider:
                self.chooser.reload()
        if self.requests:
            self.timer = self.win.after(90, self._resume)

    def _resume(self):
        self.timer = None
        self._poll()

    def close(self):
        if self.chooser:
            self.chooser.close()
        if self.timer is not None:
            self.win.after_cancel(self.timer)
            self.timer = None
        for stop in self.requests.values():
            stop.set()
        self.requests.clear()
        self.original.clear()
        self.initial_data.clear()
        self.custom.clear()
        self.fetched.clear()
        self.urls.clear()
        self.dropdowns.clear()
        self.refresh.clear()
        self.status.clear()
        self.owner = None
