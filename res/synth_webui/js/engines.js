/**
 * engines.js — Manages the Engines section UI.
 *
 * Registered as window.SynthWebUI.initEnginesTab so the main
 * loadSection() helper invokes it automatically after the HTML is injected.
 */
(function () {
    'use strict';

    // -----------------------------------------------------------------------
    // State
    // -----------------------------------------------------------------------
    let _endpoints = [];
    let _presets = [];          // loaded once, cached for the session
    let _presetsLoaded = false;
    // Provider-specific form fields (from the selected preset's extra_fields)
    let _activeExtraFields = [];        // field specs rendered in step 2
    let _activeExtraConfigBase = {};    // preset extra_config defaults + provider_id
    let _editingExtraConfig = null;     // existing extra_config when editing
    // Cards whose "Details" are open: the list is redrawn after every action, and a card that
    // folds itself right after a click would be maddening.
    const _openCards = new Set();

    // -----------------------------------------------------------------------
    // API helpers
    // -----------------------------------------------------------------------

    async function apiFetch(path, options = {}) {
        const resp = await fetch(path, {
            headers: { 'Content-Type': 'application/json', ...options.headers },
            ...options,
        });
        if (!resp.ok) {
            let msg = `HTTP ${resp.status}`;
            try { const body = await resp.json(); msg = body.detail || msg; } catch (e) { /* ignore */ }
            throw new Error(msg);
        }
        return resp.json();
    }

    // -----------------------------------------------------------------------
    // DOM helpers
    // -----------------------------------------------------------------------

    function setStatus(msg, color) {
        const el = document.getElementById('ext-ep-status');
        if (el) { el.textContent = msg; el.style.color = color || ''; }
    }

    // Status shown inside the add/edit modal (visible even if the page status
    // bar is scrolled out of view).
    function setModalStatus(msg, color) {
        const el = document.getElementById('ext-ep-modal-status');
        if (el) { el.textContent = msg; el.style.color = color || 'var(--muted)'; }
    }

    function subsystemLabel(key) {
        return { cortex: 'Cortex', vox: 'Vox', auris: 'Auris', live: 'Live', vision: 'Vision' }[key] || key;
    }

    // Map lowercase ISO language codes → flag emoji (fixed lookup, no keyword parsing).
    const LANG_FLAG_MAP = {
        en: '🇬🇧', 'en-us': '🇺🇸', 'en-gb': '🇬🇧', it: '🇮🇹', es: '🇪🇸', fr: '🇫🇷',
        de: '🇩🇪', pt: '🇵🇹', 'pt-br': '🇧🇷', nl: '🇳🇱', ru: '🇷🇺', ja: '🇯🇵',
        ko: '🇰🇷', zh: '🇨🇳', 'zh-cn': '🇨🇳', 'zh-tw': '🇹🇼', ar: '🇸🇦', hi: '🇮🇳',
        tr: '🇹🇷', pl: '🇵🇱', sv: '🇸🇪', da: '🇩🇰', fi: '🇫🇮', no: '🇳🇴',
        cs: '🇨🇿', el: '🇬🇷', he: '🇮🇱', th: '🇹🇭', vi: '🇻🇳', uk: '🇺🇦', id: '🇮🇩',
    };
    const MAX_FLAGS = 6;

    function langCodeToFlag(code) {
        if (!code) return '';
        return LANG_FLAG_MAP[String(code).toLowerCase()] || '';
    }

    // Build a trailing " 🇬🇧🇮🇹…" suffix from a model's metadata languages list.
    function modelFlagSuffix(meta) {
        if (!meta || !Array.isArray(meta.languages)) return '';
        const flags = [];
        for (const code of meta.languages) {
            const flag = langCodeToFlag(code);
            if (flag && !flags.includes(flag)) flags.push(flag);
            if (flags.length >= MAX_FLAGS) break;
        }
        return flags.length ? ' ' + flags.join('') : '';
    }

    function protocolBadgeColor(proto) {
        return { openai: '#19a97b', gemini: '#4285f4', anthropic: '#d97706', fish: '#e8506e', custom: '#7b61ff' }[proto] || '#888';
    }

    // The provider's mark as <svg> markup (provider-icons.js); an unknown one gets the generic glyph.
    function providerIcon(icon, size) {
        const icons = window.SynthProviderIcons;
        return icons ? icons.html(icon, size) : '';
    }

    // -----------------------------------------------------------------------
    // Provider extra fields helpers (nested keys support, e.g. tts_extra_payload.temperature)
    // -----------------------------------------------------------------------

    function getPath(obj, path) {
        let cur = obj;
        for (const part of String(path || '').split('.')) {
            if (!cur || typeof cur !== 'object') return undefined;
            cur = cur[part];
        }
        return cur;
    }

    function setPath(obj, path, value) {
        const parts = String(path || '').split('.');
        if (!parts.length || !parts[0]) return;
        let cur = obj;
        for (let i = 0; i < parts.length - 1; i++) {
            const part = parts[i];
            if (!cur[part] || typeof cur[part] !== 'object' || Array.isArray(cur[part])) cur[part] = {};
            cur = cur[part];
        }
        cur[parts[parts.length - 1]] = value;
    }

    function deepMerge(base, extra) {
        const out = (base && typeof base === 'object' && !Array.isArray(base)) ? { ...base } : {};
        for (const [key, value] of Object.entries(extra || {})) {
            if (
                value && typeof value === 'object' && !Array.isArray(value) &&
                out[key] && typeof out[key] === 'object' && !Array.isArray(out[key])
            ) {
                out[key] = deepMerge(out[key], value);
            } else {
                out[key] = value;
            }
        }
        return out;
    }

    // -----------------------------------------------------------------------
    // Render list
    // -----------------------------------------------------------------------

    async function loadEndpoints() {
        try {
            setStatus('Loading…', '');
            await ensurePresets(); // the card icon comes from the provider's preset
            const data = await apiFetch('/api/external-endpoints');
            _endpoints = data.endpoints || [];
            renderList();
            setStatus('');
        } catch (e) {
            setStatus('Error: ' + e.message, 'var(--danger,#c0392b)');
        }
    }

    function renderList() {
        const container = document.getElementById('ext-ep-list');
        if (!container) return;
        if (_endpoints.length === 0) {
            container.innerHTML = '<div class="meta" style="color:var(--muted);">No external endpoints configured yet. Click <strong>+ Add Endpoint</strong> to get started.</div>';
            return;
        }
        container.innerHTML = '';
        for (const ep of _endpoints) {
            container.appendChild(buildCard(ep));
        }
    }

    function buildCard(ep) {
        const tpl = document.getElementById('ext-ep-card-tpl');
        if (!tpl) return document.createElement('div');
        const node = tpl.content.cloneNode(true);
        const card = node.querySelector('.ext-ep-card');
        card.dataset.id = ep.id;

        // Header
        card.querySelector('.ext-ep-label').textContent = ep.display_label || ep.name;
        const protoBadge = card.querySelector('.ext-ep-protocol');
        protoBadge.textContent = ep.protocol;
        protoBadge.style.background = protocolBadgeColor(ep.protocol);

        // Icon: the provider's, from its preset (the endpoint remembers which one made it).
        const iconEl = card.querySelector('.ext-ep-icon');
        if (iconEl) {
            const providerId = (ep.extra_config || {}).provider_id;
            const preset = _presets.find(p => p.provider_id && p.provider_id === providerId);
            iconEl.innerHTML = providerIcon(preset ? preset.icon : ep.protocol, 20);
        }

        // The state labels are the buttons: a click flips enabled/disabled or runs the probe.
        const enabledBadge = card.querySelector('.ext-ep-enabled-badge');
        enabledBadge.textContent = ep.enabled ? 'enabled' : 'disabled';
        enabledBadge.style.background = ep.enabled ? 'var(--success-bg,#155724)' : 'var(--danger-bg,#721c24)';
        enabledBadge.style.color = ep.enabled ? '#d4edda' : '#f8d7da';
        enabledBadge.title = ep.enabled ? 'Click to disable' : 'Click to enable';
        enabledBadge.addEventListener('click', () => handleToggle(ep.id, !ep.enabled));

        const probeBadge = card.querySelector('.ext-ep-probe-badge');
        const probeColors = { success: '#155724', failed: '#721c24', pending: '#856404', never: '' };
        probeBadge.textContent = 'probe: ' + ep.probe_status;
        probeBadge.style.background = (probeColors[ep.probe_status] !== undefined ? probeColors[ep.probe_status] : '') || 'var(--border,#444)';
        probeBadge.style.color = ep.probe_status === 'never' ? 'var(--muted)' : '#fff';
        probeBadge.title = 'Click to probe the endpoint';
        probeBadge.addEventListener('click', () => handleProbe(ep.id, card));

        // Everything but the header is folded away behind an arrow.
        const details = card.querySelector('.ext-ep-details');
        if (details) {
            details.open = _openCards.has(ep.id);
            details.addEventListener('toggle', () => {
                if (details.open) _openCards.add(ep.id); else _openCards.delete(ep.id);
            });
        }

        // URL
        card.querySelector('.ext-ep-url').textContent = ep.base_url;

        // Capabilities — auto-detected labels (green = supported, grey = not)
        const capEl = card.querySelector('.ext-ep-capabilities');
        if (capEl) {
            const capabilities = ep.capabilities || {};
            for (const key of ['cortex', 'vox', 'auris', 'vision', 'live']) {
                const val = !!capabilities[key];
                const badge = document.createElement('span');
                badge.style.cssText = [
                    'display:inline-flex', 'align-items:center', 'gap:4px',
                    'font-size:0.8rem', 'padding:2px 9px', 'border-radius:12px',
                    val ? 'background:var(--success-bg,#155724);color:#d4edda;' : 'background:var(--border,#444);color:var(--muted);',
                ].join(';');
                badge.textContent = subsystemLabel(key);
                capEl.appendChild(badge);
            }
        }

        // Overrides — manual checkboxes that FORCE a subsystem on even if it
        // was not auto-detected. Off by default: an override only makes sense as
        // an explicit "use it as X anyway" opt-in.
        const ovrEl = card.querySelector('.ext-ep-overrides');
        if (ovrEl) {
            const subsystemMap = ep.subsystem_map || {};
            for (const key of ['cortex', 'vox', 'auris', 'vision', 'live']) {
                const label = document.createElement('label');
                label.style.cssText = 'display:inline-flex;align-items:center;gap:6px;font-size:0.85rem;cursor:pointer;';
                const cb = document.createElement('input');
                cb.type = 'checkbox';
                // Only reflect an explicit override that was actually saved; a
                // subsystem that is merely auto-detected must NOT appear ticked.
                cb.checked = subsystemMap[key] === true;
                cb.dataset.key = key;
                cb.addEventListener('change', () => handleSubsystemToggle(ep.id, key, cb.checked, card));
                label.appendChild(cb);
                label.appendChild(document.createTextNode(subsystemLabel(key)));
                ovrEl.appendChild(label);
            }
        }

        // Model selector — dropdown (probed models) + custom text input fallback
        const modelDropdown = card.querySelector('.ext-ep-model-dropdown');
        const modelInput = card.querySelector('.ext-ep-model-select');
        const CUSTOM_VALUE = '__custom__';

        const models = Array.isArray(ep.available_models) ? ep.available_models : [];
        const current = ep.default_model || '';

        // Per-model metadata (languages, capabilities) keyed by model id, used to
        // append language-flag emoji to each option.
        const metaList = Array.isArray(ep.models_metadata)
            ? ep.models_metadata
            : (Array.isArray(ep.models_meta) ? ep.models_meta : []);
        const metaById = {};
        for (const meta of metaList) {
            if (meta && meta.id) metaById[meta.id] = meta;
        }

        // Populate the dropdown: a leading placeholder, all probed models, then a
        // "custom" entry that reveals the free-text input.
        modelDropdown.innerHTML = '';
        const placeholder = document.createElement('option');
        placeholder.value = '';
        placeholder.textContent = models.length === 0
            ? (ep.probe_status === 'never' ? '— probe first or enter custom —' : '— no models found, enter custom —')
            : '— select a model —';
        modelDropdown.appendChild(placeholder);

        for (const m of models) {
            const opt = document.createElement('option');
            opt.value = m;
            opt.textContent = m + modelFlagSuffix(metaById[m]);
            modelDropdown.appendChild(opt);
        }

        const customOpt = document.createElement('option');
        customOpt.value = CUSTOM_VALUE;
        customOpt.textContent = '✏️ Custom…';
        modelDropdown.appendChild(customOpt);

        // Helper to read the effective model value (dropdown or custom input).
        const readModel = () =>
            modelDropdown.value === CUSTOM_VALUE ? modelInput.value.trim() : modelDropdown.value;

        // Initial selection: match the saved default against the known models.
        if (current && models.includes(current)) {
            modelDropdown.value = current;
            modelInput.style.display = 'none';
        } else if (current) {
            // Saved model not in the probed list → treat as custom.
            modelDropdown.value = CUSTOM_VALUE;
            modelInput.value = current;
            modelInput.style.display = '';
        } else {
            modelDropdown.value = '';
            modelInput.style.display = 'none';
        }

        modelDropdown.addEventListener('change', () => {
            if (modelDropdown.value === CUSTOM_VALUE) {
                modelInput.style.display = '';
                modelInput.focus();
                return; // wait for the user to type + blur before saving
            }
            modelInput.style.display = 'none';
            handleSetModel(ep.id, modelDropdown.value, card);
        });

        modelInput.addEventListener('change', () => {
            handleSetModel(ep.id, readModel(), card);
        });

        // Probe time
        if (ep.last_probe_at) {
            const probeEl = card.querySelector('.ext-ep-probe-time');
            if (probeEl) probeEl.textContent = 'Last probed: ' + ep.last_probe_at;
        }

        // Buttons
        card.querySelector('.ext-ep-edit-btn').addEventListener('click', () => openModalEdit(ep));
        card.querySelector('.ext-ep-delete-btn').addEventListener('click', () => handleDelete(ep.id, ep.display_label || ep.name));
        card.querySelector('.ext-ep-model-test').addEventListener('click', () => {
            handleTestModel(ep.id, readModel(), card);
        });
        card.querySelector('.ext-ep-vision-test').addEventListener('click', () => {
            handleTestVision(ep.id, readModel(), card);
        });

        return card;
    }

    // -----------------------------------------------------------------------
    // Action handlers
    // -----------------------------------------------------------------------

    async function handleToggle(id, enable) {
        try {
            setStatus('Updating…', '');
            const action = enable ? 'enable' : 'disable';
            await apiFetch(`/api/external-endpoints/${id}/${action}`, { method: 'POST' });
            await loadEndpoints();
            window.SynthWebUI?.loadEnginesSummary?.();
        } catch (e) {
            setStatus('Error: ' + e.message, 'var(--danger,#c0392b)');
        }
    }

    async function handleProbe(id, card) {
        const echoEl = card ? card.querySelector('.ext-ep-probe-echo') : null;
        if (echoEl) { echoEl.textContent = 'Probing endpoint…'; echoEl.style.color = 'var(--muted)'; }
        try {
            const result = await apiFetch(`/api/external-endpoints/${id}/probe`, { method: 'POST' });
            const capStr = Object.entries(result.capabilities || {})
                .filter(([, v]) => v).map(([k]) => k).join(', ') || 'none';
            const msg = `Probe ${result.status}: capabilities=[${capStr}] models=${result.models?.length ?? 0}`;
            const color = result.status === 'success' ? 'var(--success,#27ae60)' : 'var(--danger,#c0392b)';
            await loadEndpoints();
            window.SynthWebUI?.loadEnginesSummary?.();
            // loadEndpoints() rebuilds all cards, so re-select the refreshed card by id.
            const newEcho = document.querySelector(`.ext-ep-card[data-id="${id}"] .ext-ep-probe-echo`);
            if (newEcho) {
                newEcho.textContent = msg;
                newEcho.style.color = color;
            }
        } catch (e) {
            if (echoEl) {
                echoEl.textContent = 'Probe error: ' + e.message;
                echoEl.style.color = 'var(--danger,#c0392b)';
            }
        }
    }

    async function handleDelete(id, name) {
        if (!confirm(`Delete external endpoint "${name}"?\n\nThis will also remove it from all subsystem registries.`)) return;
        try {
            setStatus('Deleting…', '');
            await apiFetch(`/api/external-endpoints/${id}`, { method: 'DELETE' });
            await loadEndpoints();
            window.SynthWebUI?.loadEnginesSummary?.();
            setStatus('');
        } catch (e) {
            setStatus('Error: ' + e.message, 'var(--danger,#c0392b)');
        }
    }

    async function handleSubsystemToggle(id, key, value, card) {
        try {
            const current = _endpoints.find(e => e.id === id);
            if (!current) return;
            setStatus('Saving…', '');
            // An override only ever FORCES a subsystem on. Unchecking does not
            // force it off — it drops the override so the endpoint falls back to
            // what it auto-announced. So set the key when checked, and remove it
            // entirely (rather than storing false) when unchecked.
            const overrides = { ...(current.subsystem_map || {}) };
            if (value) {
                overrides[key] = true;
            } else {
                delete overrides[key];
            }
            const resp = await apiFetch(`/api/external-endpoints/${id}/mapping`, {
                method: 'PUT',
                body: JSON.stringify(overrides),
            });
            // Prefer the server's authoritative endpoint payload so the UI
            // reflects exactly what was persisted (including any recomputed
            // effective_subsystem_map). Fall back to a local merge if absent.
            const saved = resp && resp.endpoint ? resp.endpoint : null;
            const idx = _endpoints.findIndex(e => e.id === id);
            if (saved && idx !== -1) {
                _endpoints[idx] = saved;
            } else {
                current.subsystem_map = overrides;
                current.effective_subsystem_map = { ...(current.capabilities || {}), ...overrides };
            }
            // Re-render so the change is visible without a page refresh.
            renderList();
            // A subsystem-mapping change alters which engines the Cortex/Vox/
            // Auris/Iris registries expose, so refresh the Engines summary too
            // (this repopulates the Scope Override selectors and model lists
            // without requiring a manual page reload).
            window.SynthWebUI?.loadEnginesSummary?.();
            setStatus('Saved ✓', 'var(--success,#27ae60)');
            setTimeout(() => setStatus(''), 1500);
        } catch (e) {
            setStatus('Error: ' + e.message, 'var(--danger,#c0392b)');
            await loadEndpoints(); // revert UI
        }
    }

    async function handleTestModel(id, model, card) {
        const echoEl = card ? card.querySelector('.ext-ep-model-test-echo') : null;
        if (echoEl) { echoEl.textContent = 'Testing…'; echoEl.style.color = 'var(--muted)'; }
        try {
            const result = await apiFetch(`/api/external-endpoints/${id}/ping`, {
                method: 'POST',
                body: JSON.stringify({ model: model || null }),
            });
            if (echoEl) {
                if (result.ok) {
                    echoEl.textContent = `✓ "${result.echo}"`;
                    echoEl.style.color = 'var(--success,#27ae60)';
                } else {
                    echoEl.textContent = `✗ ${result.echo}`;
                    echoEl.style.color = 'var(--danger,#c0392b)';
                }
            }
        } catch (e) {
            if (echoEl) {
                echoEl.textContent = `✗ ${e.message}`;
                echoEl.style.color = 'var(--danger,#c0392b)';
            }
        }
    }

    async function handleTestVision(id, model, card) {
        const echoEl = card ? card.querySelector('.ext-ep-vision-test-echo') : null;
        if (echoEl) { echoEl.textContent = 'Testing vision…'; echoEl.style.color = 'var(--muted)'; }
        try {
            const result = await apiFetch(`/api/external-endpoints/${id}/vision-test`, {
                method: 'POST',
                body: JSON.stringify({ model: model || null }),
            });
            if (echoEl) {
                const took = result.elapsed_ms != null
                    ? ` (${(result.elapsed_ms / 1000).toFixed(1)}s, ${Math.round((result.image_bytes || 0) / 1024)} KB photo)`
                    : '';
                if (result.ok && result.description) {
                    const slowNote = result.slow ? ' — slow: a chat photo is cut at 120s' : '';
                    echoEl.textContent = `${result.slow ? '⚠' : '✓'} "${String(result.description).slice(0, 100)}"${took}${slowNote}`;
                    echoEl.style.color = result.slow ? 'var(--warning,#d68910)' : 'var(--success,#27ae60)';
                } else {
                    echoEl.textContent = `✗ ${result.error || 'no description returned'}`;
                    echoEl.style.color = 'var(--danger,#c0392b)';
                }
            }
        } catch (e) {
            if (echoEl) {
                echoEl.textContent = `✗ ${e.message}`;
                echoEl.style.color = 'var(--danger,#c0392b)';
            }
        }
    }

    async function handleSetModel(id, model, card) {
        const echoEl = card ? card.querySelector('.ext-ep-model-test-echo') : null;
        if (echoEl) {
            echoEl.textContent = 'Saving…';
            echoEl.style.color = 'var(--muted)';
        }
        try {
            await apiFetch(`/api/external-endpoints/${id}/model`, {
                method: 'PUT',
                body: JSON.stringify({ model: model || null }),
            });
            const endpoint = _endpoints.find((e) => e.id === id);
            if (endpoint) {
                endpoint.default_model = model || null;
            }
            if (echoEl) {
                echoEl.textContent = model ? `✓ Saved "${model}"` : '✓ Saved';
                echoEl.style.color = 'var(--success,#27ae60)';
            }
            window.SynthWebUI?.loadEnginesSummary?.();
        } catch (e) {
            if (echoEl) {
                echoEl.textContent = `✗ ${e.message}`;
                echoEl.style.color = 'var(--danger,#c0392b)';
            }
            await loadEndpoints();
        }
    }

    // -----------------------------------------------------------------------
    // Add / Edit modal
    // -----------------------------------------------------------------------

    // -----------------------------------------------------------------------
    // Wizard — Step 1: provider picker
    // -----------------------------------------------------------------------

    async function ensurePresets() {
        if (_presetsLoaded) return;
        try {
            const data = await apiFetch('/api/external-endpoints/presets');
            _presets = data.presets || [];
            _presetsLoaded = true;
        } catch (e) {
            _presets = [];
            _presetsLoaded = true;
        }
    }

    // A provider that is just an OpenAI-compatible or an Anthropic (Claude) API.
    function isPlainApi(preset) {
        return (preset.category || 'llm') !== 'tts' && ['openai', 'anthropic'].includes(preset.protocol);
    }

    function familyOrder(presets) {
        return presets.slice().sort((a, b) => (a.sort_order || 0) - (b.sort_order || 0));
    }

    function buildFamilyCard(family, cardStyle) {
        const card = document.createElement('div');
        card.style.cssText = cardStyle;
        card.id = 'ext-ep-family-card';
        const names = familyOrder(family).map(p => p.display_name).join(', ');
        card.innerHTML = `
            <span style="line-height:1;">${providerIcon('custom', 28)}</span>
            <span style="font-weight:700; font-size:0.9rem;">OpenAI / Claude API</span>
            <span style="font-size:0.75rem; color:var(--muted); line-height:1.3;"></span>
        `;
        card.lastElementChild.textContent =
            'Any OpenAI-compatible or Claude API: ' + names + '.';
        card.addEventListener('mouseenter', () => {
            card.style.borderColor = 'var(--primary,#7b61ff)';
            card.style.background = 'var(--bg-card,#1a1a2e)';
        });
        card.addEventListener('mouseleave', () => {
            card.style.borderColor = 'var(--border,#444)';
            card.style.background = 'var(--background)';
        });
        card.addEventListener('click', () => selectPreset(familyOrder(family)[0]));
        return card;
    }

    // Step 2 of a plain API: the provider dropdown (OpenAI, xAI, OpenRouter, Claude...).
    function syncFamilySelect(preset) {
        const header = document.getElementById('ext-ep-form-provider-header');
        const name = document.getElementById('ext-ep-form-provider-name');
        let select = document.getElementById('ext-ep-family-select');
        const family = _presets.filter(isPlainApi);
        const inFamily = family.length > 1 && isPlainApi(preset);
        if (!inFamily) {
            if (select) select.style.display = 'none';
            if (name) name.style.display = '';
            return;
        }
        if (!select && header) {
            select = document.createElement('select');
            select.id = 'ext-ep-family-select';
            select.setAttribute('aria-label', 'Provider');
            select.style.cssText = 'min-width:200px; padding:6px 10px; background:var(--background); color:var(--text); border:1px solid var(--border,#444); border-radius:6px;';
            familyOrder(family).forEach((p) => {
                const option = document.createElement('option');
                option.value = p.provider_id;
                option.textContent = p.display_name;
                select.appendChild(option);
            });
            select.addEventListener('change', () => {
                const chosen = _presets.find(p => p.provider_id === select.value);
                if (chosen) selectPreset(chosen);
            });
            header.appendChild(select);
        }
        if (select) { select.style.display = ''; select.value = preset.provider_id; }
        if (name) { name.style.display = 'none'; }
    }

    function renderPresetGrid() {
        const grid = document.getElementById('ext-ep-preset-grid');
        const loading = document.getElementById('ext-ep-preset-loading');
        if (!grid) return;
        if (loading) loading.style.display = 'none';
        grid.innerHTML = '';

        const cardStyle = [
            'display:flex', 'flex-direction:column', 'align-items:center', 'justify-content:center',
            'gap:6px', 'padding:16px 10px 12px', 'border:1px solid var(--border,#444)',
            'border-radius:10px', 'cursor:pointer', 'text-align:center',
            'background:var(--background)', 'transition:border-color 0.15s,background 0.15s',
            'min-height:90px',
        ].join(';');

        function buildPresetCard(preset) {
            const card = document.createElement('div');
            card.style.cssText = cardStyle;
            card.innerHTML = `
                <span style="line-height:1;">${providerIcon(preset.icon, 28)}</span>
                <span style="font-weight:700; font-size:0.9rem;">${preset.display_name}</span>
                <span style="font-size:0.75rem; color:var(--muted); line-height:1.3;">${preset.description}</span>
            `;
            card.addEventListener('mouseenter', () => {
                card.style.borderColor = 'var(--primary,#7b61ff)';
                card.style.background = 'var(--bg-card,#1a1a2e)';
            });
            card.addEventListener('mouseleave', () => {
                card.style.borderColor = 'var(--border,#444)';
                card.style.background = 'var(--background)';
            });
            card.addEventListener('click', () => selectPreset(preset));
            return card;
        }

        const mainPresets = _presets.filter(p => (p.category || 'llm') !== 'tts');
        const ttsPresets = _presets.filter(p => (p.category || 'llm') === 'tts');

        // The providers that are only an OpenAI-compatible or a Claude API (they differ in
        // URL and the key hint, nothing else) are one button; a dropdown picks which.
        const family = mainPresets.filter(isPlainApi);
        let familyDrawn = false;
        for (const preset of mainPresets) {
            if (family.length > 1 && isPlainApi(preset)) {
                if (!familyDrawn) {
                    familyDrawn = true;
                    grid.appendChild(buildFamilyCard(family, cardStyle));
                }
                continue;
            }
            grid.appendChild(buildPresetCard(preset));
        }

        if (ttsPresets.length > 0) {
            const divider = document.createElement('div');
            divider.style.cssText = 'grid-column:1/-1; margin-top:8px; padding-top:12px; border-top:1px solid var(--border,#444);';
            divider.innerHTML = '<div style="font-size:0.8rem; font-weight:600; color:var(--muted); text-transform:uppercase; letter-spacing:0.06em;">TTS Endpoints</div>';
            grid.appendChild(divider);
            for (const preset of ttsPresets) grid.appendChild(buildPresetCard(preset));
        }

        if (_presets.length === 0) {
            grid.innerHTML = '<div style="color:var(--muted); font-size:0.9rem; grid-column:1/-1;">No providers found. You can still add a custom endpoint manually.</div>';
            selectPreset({
                provider_id: 'custom', display_name: 'Custom Endpoint', protocol: 'openai',
                base_url: 'http://localhost:8000', base_url_locked: false,
                requires_api_key: false, api_key_placeholder: '', api_key_hint: '',
                default_capabilities: { cortex: true, vox: false, auris: false, live: false },
                suggested_name: '', suggested_label: '',
            });
        }
    }

    function showStep(step) {
        const s1 = document.getElementById('ext-ep-step-template');
        const s2 = document.getElementById('ext-ep-step-form');
        if (s1) s1.style.display = step === 1 ? 'block' : 'none';
        if (s2) s2.style.display = step === 2 ? 'block' : 'none';
    }

    // Render provider-specific fields (preset.extra_fields) into step 2.
    // `values` overrides each field's default (used when editing an endpoint).
    // Supported types: "text", "select", "toggle" (a real boolean checkbox,
    // used by the Chutes E2E encryption capability).
    function renderExtraFields(fields, values) {
        const container = document.getElementById('ext-ep-extra-fields');
        if (!container) return;
        container.innerHTML = '';
        _activeExtraFields = Array.isArray(fields) ? fields : [];
        for (const spec of _activeExtraFields) {
            const isToggle = spec.type === 'toggle';
            const row = document.createElement('div');
            row.style.cssText = isToggle
                ? 'margin-bottom:14px; display:flex; align-items:center; gap:8px; flex-wrap:wrap;'
                : 'margin-bottom:14px;';

            const label = document.createElement('label');
            label.style.cssText = isToggle
                ? 'margin-bottom:0; font-weight:600; cursor:pointer;'
                : 'display:block; margin-bottom:4px; font-weight:600;';
            label.textContent = spec.label || spec.key;

            const currentValue = getPath(values, spec.key);
            const value = (currentValue !== undefined && currentValue !== null)
                ? currentValue
                : (spec.default ?? '');

            let input;
            if (spec.type === 'select') {
                input = document.createElement('select');
                for (const opt of (spec.options || [])) {
                    const o = document.createElement('option');
                    o.value = typeof opt === 'object' ? opt.value : String(opt);
                    o.textContent = typeof opt === 'object' ? (opt.label || opt.value) : String(opt);
                    input.appendChild(o);
                }
                if (String(value) !== '' && !Array.from(input.options).some(o => o.value === String(value))) {
                    const o = document.createElement('option');
                    o.value = String(value);
                    o.textContent = `${value} (current)`;
                    input.appendChild(o);
                }
                input.value = String(value);
            } else if (spec.type === 'number') {
                input = document.createElement('input');
                input.type = 'number';
                if (spec.min !== undefined) input.min = String(spec.min);
                if (spec.max !== undefined) input.max = String(spec.max);
                if (spec.step !== undefined) input.step = String(spec.step);
                input.placeholder = spec.placeholder || '';
                input.value = value === '' || value === undefined ? '' : String(value);
            } else if (isToggle) {
                input = document.createElement('input');
                input.type = 'checkbox';
                input.checked = value === true || String(value).toLowerCase() === 'true' || value === 1 || value === '1';
                input.style.cssText = 'width:auto; accent-color:var(--primary,#7b61ff);';
            } else {
                input = document.createElement('input');
                input.type = 'text';
                input.autocomplete = 'off';
                input.placeholder = spec.placeholder || '';
                input.value = String(value);
            }
            input.id = `ext-ep-extra-${spec.key}`;
            if (!isToggle) {
                input.style.cssText = 'width:100%; padding:9px 12px; background:var(--background); color:var(--text); border:1px solid var(--primary); border-radius:8px; box-sizing:border-box;';
            }
            if (isToggle) {
                label.setAttribute('for', input.id);
                row.appendChild(input);
                row.appendChild(label);
            } else {
                row.appendChild(label);
                row.appendChild(input);
            }

            if (spec.hint) {
                const hint = document.createElement('div');
                hint.style.cssText = isToggle
                    ? 'flex-basis:100%; margin-top:2px; font-size:0.8rem; color:var(--muted);'
                    : 'margin-top:5px; font-size:0.8rem; color:var(--muted);';
                hint.textContent = spec.hint;
                row.appendChild(hint);
            }
            container.appendChild(row);
        }
    }

    // Collect the current values of the rendered extra fields. Toggles are
    // booleans so the backend's e2ee_enabled() check sees a real bool; number
    // fields are real numbers; dotted keys build nested objects (e.g.
    // tts_extra_payload.temperature).
    function collectExtraFields() {
        const out = {};
        for (const spec of _activeExtraFields) {
            const el = document.getElementById(`ext-ep-extra-${spec.key}`);
            if (!el) continue;
            if (spec.type === 'toggle') {
                setPath(out, spec.key, !!el.checked);
            } else if (spec.type === 'number') {
                const raw = String(el.value ?? '').trim();
                if (raw === '') continue;
                const num = Number(raw);
                if (Number.isFinite(num)) setPath(out, spec.key, num);
            } else {
                setPath(out, spec.key, el.value);
            }
        }
        return out;
    }

    function selectPreset(preset) {
        setField('ext-ep-form-id', '');
        setField('ext-ep-form-name', preset.suggested_name || '');
        setField('ext-ep-form-label', preset.suggested_label || '');
        setField('ext-ep-form-protocol', preset.protocol || 'openai');
        setField('ext-ep-form-url', preset.base_url || '');
        setField('ext-ep-form-key', '');

        const urlInput = document.getElementById('ext-ep-form-url');
        const unlockBtn = document.getElementById('ext-ep-url-unlock-btn');
        if (urlInput && unlockBtn) {
            const locked = !!preset.base_url_locked;
            urlInput.readOnly = locked;
            urlInput.style.opacity = locked ? '0.7' : '1';
            unlockBtn.style.display = locked ? 'flex' : 'none';
        }

        const keyInput = document.getElementById('ext-ep-form-key');
        const keyHint = document.getElementById('ext-ep-form-key-hint');
        const keyBadge = document.getElementById('ext-ep-form-key-required-badge');
        if (keyInput) keyInput.placeholder = preset.api_key_placeholder || '';
        if (keyHint) {
            keyHint.innerHTML = preset.api_key_hint
                ? preset.api_key_hint.replace(/(https?:\/\/\S+)/g, '<a href="$1" target="_blank" rel="noopener" style="color:var(--primary);">$1</a>')
                : '';
        }
        if (keyBadge) keyBadge.textContent = preset.requires_api_key ? '(required)' : '';

        const caps = preset.default_capabilities || {};
        for (const k of ['cortex', 'vox', 'auris', 'vision', 'live']) {
            const cb = document.getElementById(`ext-ep-form-cap-${k}`);
            if (cb) cb.checked = !!caps[k];
        }

        // On add, capabilities are detected automatically by the probe — hide the manual override.
        const capsDetails = document.getElementById('ext-ep-capabilities-details');
        if (capsDetails) { capsDetails.style.display = 'none'; capsDetails.open = false; }

        const header = document.getElementById('ext-ep-form-provider-header');
        const provName = document.getElementById('ext-ep-form-provider-name');
        const backBtn = document.getElementById('ext-ep-back-btn');
        if (header) header.style.display = 'flex';
        if (provName) provName.textContent = preset.display_name || '';
        if (backBtn) backBtn.style.display = _presets.length > 0 ? 'inline-flex' : 'none';

        const nameInput = document.getElementById('ext-ep-form-name');
        if (nameInput) nameInput.disabled = false;

        const identityDetails = document.getElementById('ext-ep-identity-details');
        if (identityDetails) identityDetails.open = !preset.suggested_name;

        // Provider-specific fields (e.g. Fish Audio model / format / voice id)
        _editingExtraConfig = null;
        _activeExtraConfigBase = { ...(preset.extra_config || {}), provider_id: preset.provider_id };
        renderExtraFields(preset.extra_fields, null);

        document.getElementById('ext-ep-modal-title').textContent = 'Add External Endpoint';
        syncFamilySelect(preset);
        showStep(2);
    }

    // -----------------------------------------------------------------------
    // Wizard — Step 2: edit existing endpoint
    // -----------------------------------------------------------------------

    async function openModalEdit(ep) {
        setModalError('');
        setModalStatus('');
        document.getElementById('ext-ep-modal-title').textContent = 'Edit Endpoint';

        // Re-render the provider-specific fields (if this endpoint was created
        // from a preset that defines them), pre-filled from its extra_config.
        await ensurePresets();
        const epExtra = ep.extra_config || {};
        const srcPreset = _presets.find(p => p.provider_id && p.provider_id === epExtra.provider_id);
        _editingExtraConfig = epExtra;
        _activeExtraConfigBase = {};
        renderExtraFields(srcPreset ? srcPreset.extra_fields : [], epExtra);

        setField('ext-ep-form-id', ep.id);
        const nameInput = document.getElementById('ext-ep-form-name');
        if (nameInput) { nameInput.value = ep.name; nameInput.disabled = true; }
        setField('ext-ep-form-label', ep.display_label || '');
        setField('ext-ep-form-protocol', ep.protocol || 'openai');
        setField('ext-ep-form-url', ep.base_url || '');
        setField('ext-ep-form-key', '');

        const urlInput = document.getElementById('ext-ep-form-url');
        const unlockBtn = document.getElementById('ext-ep-url-unlock-btn');
        if (urlInput) { urlInput.readOnly = false; urlInput.style.opacity = '1'; }
        if (unlockBtn) unlockBtn.style.display = 'none';

        const keyInput = document.getElementById('ext-ep-form-key');
        if (keyInput) keyInput.placeholder = ep.has_api_key ? '(leave blank to keep existing)' : '(optional)';
        const keyHint = document.getElementById('ext-ep-form-key-hint');
        if (keyHint) keyHint.innerHTML = '';
        const keyBadge = document.getElementById('ext-ep-form-key-required-badge');
        if (keyBadge) keyBadge.textContent = '';

        const smap = ep.effective_subsystem_map || {};
        for (const k of ['cortex', 'vox', 'auris', 'vision', 'live']) {
            const cb = document.getElementById(`ext-ep-form-cap-${k}`);
            if (cb) cb.checked = !!smap[k];
        }

        // In edit mode the capabilities override is available.
        const capsDetails = document.getElementById('ext-ep-capabilities-details');
        if (capsDetails) capsDetails.style.display = '';

        const header = document.getElementById('ext-ep-form-provider-header');
        if (header) header.style.display = 'none';

        showStep(2);
        showModal();
    }

    // -----------------------------------------------------------------------
    // Modal open / close
    // -----------------------------------------------------------------------

    async function openModalAdd() {
        setModalError('');
        setModalStatus('');
        showStep(1);
        showModal();

        if (!_presetsLoaded) {
            const loading = document.getElementById('ext-ep-preset-loading');
            if (loading) loading.style.display = 'block';
            await ensurePresets();
        }
        renderPresetGrid();
    }

    function showModal() {
        const modal = document.getElementById('ext-ep-modal');
        if (modal) modal.style.display = 'flex';
    }

    function closeModal() {
        const modal = document.getElementById('ext-ep-modal');
        if (modal) modal.style.display = 'none';
    }

    function setModalError(msg) {
        const el = document.getElementById('ext-ep-modal-error');
        if (!el) return;
        if (msg) {
            el.textContent = msg;
            el.style.display = 'block';
        } else {
            el.textContent = '';
            el.style.display = 'none';
        }
    }

    function setField(id, value) {
        const el = document.getElementById(id);
        if (el) el.value = value;
    }

    async function handleFormSubmit(e) {
        e.preventDefault();
        setModalError('');
        const id = document.getElementById('ext-ep-form-id').value;
        const nameEl = document.getElementById('ext-ep-form-name');
        const name = (nameEl ? nameEl.value : '').trim();
        const base_url = (document.getElementById('ext-ep-form-url').value || '').trim();
        const display_label = (document.getElementById('ext-ep-form-label').value || '').trim();
        const protocol = document.getElementById('ext-ep-form-protocol').value || 'openai';
        const key = (document.getElementById('ext-ep-form-key').value || '');

        // Client-side validation
        if (!id && !name) { setModalError('Name is required.'); return; }
        if (!base_url) { setModalError('Base URL is required.'); return; }

        const payload = { display_label, protocol, base_url };
        if (!id) {
            // Add mode: capabilities are auto-detected by the probe — do not send subsystem_map.
            payload.name = name;
        } else {
            // Edit mode: honor the manual capability overrides.
            const subsystem_map = {};
            for (const k of ['cortex', 'vox', 'auris', 'vision', 'live']) {
                const cb = document.getElementById(`ext-ep-form-cap-${k}`);
                if (cb) subsystem_map[k] = cb.checked;
            }
            payload.subsystem_map = subsystem_map;
        }
        if (key) payload.api_key = key;

        // Provider-specific fields → extra_config. On edit, deep-merge over the
        // endpoint's existing extra_config so unrelated keys and sibling nested
        // values (e.g. other tts_extra_payload entries) are preserved.
        if (_activeExtraFields.length > 0) {
            payload.extra_config = deepMerge(
                _editingExtraConfig || _activeExtraConfigBase,
                collectExtraFields(),
            );
        }

        try {
            // Show progress inside the modal so it is visible even when the
            // page status bar is scrolled out of view.
            setModalStatus('Saving and probing…', '');
            let response;
            if (id) {
                response = await apiFetch(`/api/external-endpoints/${id}`, {
                    method: 'PUT',
                    body: JSON.stringify(payload),
                });
            } else {
                response = await apiFetch('/api/external-endpoints', {
                    method: 'POST',
                    body: JSON.stringify(payload),
                });
            }

            await loadEndpoints();
            window.SynthWebUI?.loadEnginesSummary?.();

            const probe = response.probe || {};
            if (probe.status === 'failed') {
                // Save succeeded — keep modal open with a warning
                const probeErr = probe.error || 'unknown error';
                setModalError(
                    'Saved! But the probe failed: ' + probeErr +
                    '\nThe endpoint is saved but may not be reachable. ' +
                    'Check that the base URL is reachable from where SyntH runs: ' +
                    'localhost when SyntH runs natively, host.docker.internal when ' +
                    'SyntH runs in Docker (with a host-gateway entry).'
                );
                setModalStatus('');
            } else {
                // Probe succeeded — close modal and show summary in status bar
                setModalStatus('');
                closeModal();
                const modelsCount = (probe.models || []).length;
                const pingEcho = probe.ping_echo ? ` | Ping reply: "${probe.ping_echo}"` : '';
                setStatus(
                    `Saved! ${modelsCount} model(s) found.${pingEcho}`,
                    'var(--success,#27ae60)'
                );
            }
        } catch (err) {
            setModalError('Error: ' + err.message);
            setModalStatus('');
        }
    }

    // -----------------------------------------------------------------------
    // Init
    // -----------------------------------------------------------------------

    function initEnginesTab() {
        // The route headings (Cortex, Vox, Auris, Iris, Live, Scope Overrides) carry their icon.
        document.querySelectorAll('[data-route-icon]').forEach((el) => {
            if (window.SynthProviderIcons && !el.firstChild) el.innerHTML = window.SynthProviderIcons.route(el.dataset.routeIcon, 20);
        });

        // "Advanced": the engine configuration is folded away, like a plugin's Advanced settings.
        const advToggle = document.getElementById('engine-config-advanced-toggle');
        const advBody = document.getElementById('engine-config-advanced-body');
        const advIcon = document.getElementById('engine-config-advanced-icon');
        if (advToggle && advBody) {
            advToggle.addEventListener('click', () => {
                const open = advBody.style.display !== 'none';
                advBody.style.display = open ? 'none' : '';
                if (advIcon) advIcon.style.transform = open ? '' : 'rotate(90deg)';
            });
        }

        const addBtn = document.getElementById('ext-ep-add-btn');
        if (addBtn) addBtn.addEventListener('click', openModalAdd);

        const refreshBtn = document.getElementById('ext-ep-refresh-btn');
        if (refreshBtn) refreshBtn.addEventListener('click', loadEndpoints);

        // Step 1 cancel
        const cancelStep1 = document.getElementById('ext-ep-modal-cancel-step1');
        if (cancelStep1) cancelStep1.addEventListener('click', closeModal);

        // Step 2 back
        const backBtn = document.getElementById('ext-ep-back-btn');
        if (backBtn) backBtn.addEventListener('click', () => showStep(1));

        // Step 2 cancel
        const cancelBtn = document.getElementById('ext-ep-modal-cancel');
        if (cancelBtn) cancelBtn.addEventListener('click', closeModal);

        // URL unlock button
        const unlockBtn = document.getElementById('ext-ep-url-unlock-btn');
        const urlInput = document.getElementById('ext-ep-form-url');
        if (unlockBtn && urlInput) {
            unlockBtn.addEventListener('click', () => {
                urlInput.readOnly = false;
                urlInput.style.opacity = '1';
                unlockBtn.style.display = 'none';
                urlInput.focus();
            });
        }

        const form = document.getElementById('ext-ep-form');
        if (form) form.addEventListener('submit', handleFormSubmit);

        // Close modal when clicking the backdrop
        const modal = document.getElementById('ext-ep-modal');
        if (modal) {
            modal.addEventListener('click', (e) => {
                if (e.target === modal) closeModal();
            });
        }

        loadEndpoints();

        // Trigger engine configuration UI (cortex selectors, plugin list, etc.)
        if (window.SynthWebUI && typeof window.SynthWebUI.loadEnginesSummary === 'function') {
            window.SynthWebUI.loadEnginesSummary();
        }
    }

    // Register with SynthWebUI — the init function name must match the pattern
    // 'init' + capitalize(section) + 'Tab' where section is the data-tab value.
    // For data-tab="engines" → initEnginesTab (handles both endpoint CRUD and engine configuration)
    window.SynthWebUI = window.SynthWebUI || {};
    window.SynthWebUI['initEnginesTab'] = initEnginesTab;
    // Public hook so other UI (e.g. the engine-config preset Apply handler in
    // main.js) can re-render the endpoint cards after a server-side change.
    window.SynthWebUI['refreshEndpoints'] = loadEndpoints;

    // If the tab is already visible, initialize now
    (function () {
        try {
            const panel = document.querySelector('[data-tab="engines"]');
            if (panel && panel.classList.contains('active')) initEnginesTab();
        } catch (e) { /* ignore */ }
    })();
})();
