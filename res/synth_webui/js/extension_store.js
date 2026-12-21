/* Plugins > Catalog and Repositories: extensions and where they come from (core/extensions/webui_store.py).
 * Everything that comes from a repository (names, descriptions, warnings) is shown with
 * textContent, never as HTML.
 */
(function () {
    'use strict';
    const BASE = '/api/extensions/store';

    async function call(path, body) {
        const opts = body === undefined
            ? { method: 'GET' }
            : { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) };
        const resp = await fetch(BASE + path, opts);
        if (!resp.ok) {
            let detail = '';
            try { detail = (await resp.json()).detail || ''; } catch (e) { /* not JSON */ }
            throw new Error('HTTP ' + resp.status + (detail ? ': ' + detail : ''));
        }
        return resp.json();
    }

    function el(tag, props, children) {
        const node = document.createElement(tag);
        Object.assign(node, props || {});
        (children || []).forEach((c) => node.appendChild(typeof c === 'string' ? document.createTextNode(c) : c));
        return node;
    }

    // Questions are a modal inside Synth (synth-dialog.js), never the browser's own box.
    function ask(options) {
        if (window.SynthDialog) return window.SynthDialog.confirm(options);
        return Promise.resolve(window.confirm([options.title, options.message, options.question].filter(Boolean).join('\n\n')));
    }

    function toast(message, isError) {
        if (window.showToast) window.showToast(message, !!isError);
    }

    // While an install or an update runs, the buttons give way to a bar in the highlight
    // colour with the percentage: the Core says how far it has got (GET /progress).
    async function withProgress(host, extensionId, run) {
        const saved = Array.from(host.childNodes);
        host.textContent = '';
        const track = el('div', {
            className: 'install-progress',
            style: 'position:relative;height:28px;min-width:260px;flex:1;border-radius:14px;overflow:hidden;background:rgba(255,255,255,0.12)',
        });
        track.setAttribute('role', 'progressbar');
        track.setAttribute('aria-valuemin', '0');
        track.setAttribute('aria-valuemax', '100');
        const fill = el('div', {
            style: 'position:absolute;top:0;bottom:0;left:0;width:0%;background:var(--accent);transition:width .25s ease',
        });
        const label = el('div', {
            style: 'position:relative;text-align:center;line-height:28px;font-size:.85rem;font-weight:700;color:#fff;text-shadow:0 0 3px rgba(0,0,0,.9),0 0 6px rgba(0,0,0,.6)',
            textContent: '0%',
        });
        track.appendChild(fill);
        track.appendChild(label);
        host.appendChild(track);
        const show = (percent, phase) => {
            const n = Math.max(0, Math.min(100, Math.round(percent)));
            fill.style.width = n + '%';
            track.setAttribute('aria-valuenow', String(n));
            label.textContent = n + '%' + (phase ? ' · ' + phase : '');
        };
        let busy = false;
        const timer = setInterval(async () => {
            if (busy) return;
            busy = true;
            try {
                const data = await call('/progress');
                const mine = (data.operations || {})[extensionId];
                if (mine) show(mine.percent, mine.phase);
            } catch (e) { /* the bar just stays where it was */ }
            busy = false;
        }, 300);
        let result;
        try {
            result = await run();
            return result;
        } finally {
            clearInterval(timer);
            if (result && result.ok) {
                show(100, 'Done');
            } else {
                host.textContent = '';
                saved.forEach((node) => host.appendChild(node));
            }
        }
    }

    // An update can declare capabilities the old version did not (a route, a window): nothing
    // of that works until they are granted, so the person is asked, as at install.
    async function askGrants(id, requested, name) {
        if (!requested || !requested.length) return;
        const yes = await ask({
            title: 'New permissions',
            message: (name || id) + ' now asks for:',
            details: requested,
            question: 'Grant these capabilities now?',
            confirmLabel: 'Grant',
            cancelLabel: 'Not now',
        });
        if (yes) {
            try {
                await call('/grant', { id, capabilities: requested });
                toast('Granted to ' + (name || id));
            } catch (e) {
                toast('Grant: ' + e.message, true);
            }
        }
    }

    async function act(path, body, root, confirmText, progressHost) {
        const tracked = progressHost && (path === '/install' || path === '/update') && body && body.id;
        const run = (b) => (tracked ? withProgress(progressHost, body.id, () => call(path, b)) : call(path, b));
        try {
            let result = await run(body);
            if (result.needs_confirmation) {
                const go = await ask({
                    title: 'Install from an untrusted repository?',
                    message: result.error,
                    question: confirmText || 'Continue?',
                    confirmLabel: 'Continue',
                });
                if (!go) return;
                result = await run(Object.assign({}, body, { confirm_untrusted: true }));
            }
            if (!result.ok) { toast(result.error || 'Failed', true); return; }
            (result.warnings || []).forEach((w) => toast(w, true));
            if (result.requested && result.requested.length && !(result.granted || []).length) {
                const granted = await ask({
                    title: 'Permissions',
                    message: 'This extension asks for:',
                    details: result.requested,
                    question: 'Grant these capabilities now?',
                    confirmLabel: 'Grant',
                    cancelLabel: 'Not now',
                });
                if (granted) await call('/grant', { id: body.id });
            }
            toast('Done');
            readAgain = true;
            // The Installed tab's update marks and the bar follow what was just done.
            await loadUpdates(false);
            // The Skins page lists what is installed too: it redraws itself.
            document.dispatchEvent(new CustomEvent('synth-extensions-changed'));
            watchStarting();
        } catch (e) {
            toast('Extensions: ' + e.message, true);
        }
        render(root);
    }

    function labelled(text, input) {
        return el('label', {}, [text, input]);
    }

    function repoForm(root, data) {
        const field = (placeholder) => el('input', { type: 'text', placeholder });
        const name = field('official');
        const location = field('folder, https:// URL, Git URL or github:owner/name');
        // A GitHub repository serves its catalog from a release, so what is typed here is the
        // release tag (``latest``, or ``latest-develop`` for a develop build); for a Git
        // repository it is a branch. The label says which, as soon as the address does.
        const branch = field('release tag, e.g. latest-develop');
        const branchLabel = el('span', { textContent: 'Release tag or branch' });
        const kindOf = () => {
            const where = location.value.trim();
            const github = where.startsWith('github:') || /^(https?:\/\/(www\.)?github\.com\/|git@github\.com:)/.test(where);
            const git = !github && (where.endsWith('.git') || where.startsWith('ssh://') || where.startsWith('git@'));
            branchLabel.textContent = github ? 'Release tag' : git ? 'Branch' : 'Release tag or branch';
            branch.placeholder = github ? 'latest, or latest-develop' : git ? 'main' : 'release tag (GitHub) or branch (Git)';
        };
        location.addEventListener('input', kindOf);
        const key = field('base64, empty: unsigned');
        const trusted = el('input', { type: 'checkbox' });
        const trustedLabel = el('label', { className: 'ext-check' }, [trusted, 'Trust this repository']);
        const add = el('button', {
            className: 'pill pill-accent', textContent: 'Add repository',
            onclick: () => act('/repo/add', {
                name: name.value, location: location.value, branch: branch.value,
                key: key.value, trusted: trusted.checked,
            }, root),
        });
        // The Synthetic Heart game on mod.io: one address, the same for everybody, so there is
        // nothing to type. Never trusted by default: mod.io signs nothing.
        const modio = el('button', {
            className: 'pill', textContent: 'Add mod.io',
            title: 'The community extensions published on mod.io/g/synthetic-heart',
            onclick: () => act('/repo/add', { name: 'modio', kind: 'modio' }, root),
        });
        const known = ((data && data.repositories) || []).some((r) => r.kind === 'modio');
        const card = el('div', { className: 'ext-section' });
        card.appendChild(el('div', { className: 'ext-section-title', textContent: 'Add a repository' }));
        if (!known) {
            card.appendChild(el('div', { style: 'display:flex;flex-wrap:wrap;align-items:center;gap:10px;margin-bottom:12px' }, [
                modio,
                el('span', { className: 'meta', textContent: 'Community extensions from mod.io, no address needed. Each install asks for your confirmation.' }),
            ]));
        }
        card.appendChild(el('div', { className: 'ext-form' }, [
            labelled('Name', name), labelled('Location', location),
            el('label', {}, [branchLabel, branch]),
            labelled('Publisher public key', key),
            trustedLabel, add,
        ]));
        return card;
    }

    // Edit a repository in place: the form replaces the card's details with the full values,
    // the publisher key included, which the list only shows as "Signed".
    async function editRepo(card, r, root) {
        if (card.querySelector('.ext-form')) return;
        let full = null;
        try {
            const data = await call('/repo?name=' + encodeURIComponent(r.name));
            if (!data.ok) { toast(data.error || 'Failed', true); return; }
            full = data.repository;
        } catch (e) {
            toast('Extensions: ' + e.message, true);
            return;
        }
        const input = (value) => el('input', { type: 'text', value: value || '' });
        const location = input(full.location);
        const branch = input(full.branch);
        const key = el('textarea', { rows: 3, spellcheck: false, placeholder: 'base64, empty: unsigned' });
        key.value = full.public_key || '';
        key.style.cssText = 'font-family:monospace;word-break:break-all;resize:vertical';
        const trusted = el('input', { type: 'checkbox' });
        trusted.checked = !!full.trusted;
        const form = el('div', { className: 'ext-form' }, [
            labelled('Location', location),
            labelled(full.kind === 'github' ? 'Release tag' : 'Release tag or branch', branch),
            labelled('Publisher public key', key),
            el('label', { className: 'ext-check' }, [trusted, 'Trust this repository']),
            el('div', { style: 'display:flex;gap:8px' }, [
                el('button', {
                    className: 'pill pill-accent', type: 'button', textContent: 'Save',
                    onclick: () => act('/repo/edit', {
                        name: r.name, location: location.value, branch: branch.value,
                        key: key.value.trim(), trusted: trusted.checked,
                    }, root),
                }),
                el('button', { className: 'pill', type: 'button', textContent: 'Cancel', onclick: () => render(root) }),
            ]),
        ]);
        card.appendChild(form);
    }

    function repoTable(data, root) {
        if (!data.repositories.length) {
            return el('div', { className: 'meta', textContent: 'No repository yet: add one below.' });
        }
        const offered = {};
        data.extensions.forEach((x) => { if (x.repo) offered[x.repo] = (offered[x.repo] || 0) + 1; });
        const list = el('div', { className: 'ext-repo-list' });
        data.repositories.forEach((r) => {
            const card = el('div', { className: 'ext-repo' });
            const head = el('div', { className: 'ext-repo-head' });
            head.appendChild(el('div', { className: 'ext-repo-name', textContent: r.name }));
            head.appendChild(badge(r.kind, 'muted'));
            card.appendChild(head);
            card.appendChild(el('div', { className: 'ext-repo-where', textContent: r.location + (r.branch ? ' @ ' + r.branch : '') }));
            const badges = el('div', { className: 'ext-badges', style: 'margin-top:0' });
            badges.appendChild(r.trusted ? badge('Trusted', 'ok', true) : badge('Not trusted', 'warn'));
            badges.appendChild(r.fingerprint ? badge('Signed', 'accent') : badge('Unsigned', 'muted'));
            if (r.builtin) badges.appendChild(badge('Built in', 'muted'));
            card.appendChild(badges);
            const foot = el('div', { className: 'ext-repo-foot' });
            const count = offered[r.name] || 0;
            foot.appendChild(el('span', { className: 'meta', textContent: count + (count === 1 ? ' extension offered' : ' extensions offered') }));
            if (!r.builtin) {
                foot.appendChild(el('button', {
                    className: 'pill', type: 'button', textContent: 'Edit',
                    onclick: () => editRepo(card, r, root),
                }));
                foot.appendChild(el('button', {
                    className: 'pill btn-danger', type: 'button', textContent: 'Remove',
                    onclick: async () => {
                        const yes = await ask({
                            title: 'Remove the repository "' + r.name + '"?',
                            message: 'What it installed stays installed.',
                            confirmLabel: 'Remove', danger: true,
                        });
                        if (yes) act('/repo/remove', { name: r.name }, root);
                    },
                }));
            }
            card.appendChild(foot);
            list.appendChild(card);
        });
        return list;
    }

    // ---- Catalog: like Installed, a list with icons on the left, the details on the right ----

    const LOGO = '/static/synth_logo_bg.png';
    // One state per catalog on the page: the Plugins one and the Skins one.
    const catalogState = { plugins: { selectedId: '', filter: '' }, skins: { selectedId: '', filter: '' } };

    // A skin is known by its picture, as in the Skins tab: its preview is the first picture the
    // repository (or its installed package) offers.
    function skinPicture(x, n) { return BASE + '/screenshot/' + x.id + '/' + n; }

    function iconFor(x) {
        const img = el('img', { className: 'plugin-banner-icon', alt: '' });
        if (x.kind === 'skins' && x.screenshots) img.style.objectFit = 'cover';
        img.src = x.kind === 'skins' && x.screenshots ? skinPicture(x, 0) : (x.installed ? BASE + '/icon/' + x.id : LOGO);
        img.onerror = () => { img.onerror = null; img.src = LOGO; };
        return img;
    }

    function tagsOf(x) {
        const tags = [];
        if (x.update) tags.push('update ' + x.installed + ' → ' + x.available);
        if (x.installed && !x.enabled) tags.push('off');
        if (!x.installed) tags.push('not installed');
        if (x.experimental) tags.push('experimental');
        if (x.default_install) tags.push('default');
        (x.renderers || []).forEach((f) => tags.push('for ' + f));
        return tags;
    }

    function listItem(x, select, selectedId) {
        const item = el('div', { className: 'plugin-banner' + (x.id === selectedId ? ' selected' : '') });
        item.setAttribute('role', 'option');
        item.tabIndex = 0;
        item.appendChild(iconFor(x));
        item.appendChild(el('span', { className: 'plugin-banner-name', textContent: x.name || x.id }));
        const controls = el('span', { className: 'plugin-banner-controls' });
        if (x.update) controls.appendChild(el('span', { className: 'plugins-update-count', textContent: '⬆' }));
        if (x.installed) {
            controls.appendChild(el('span', {
                className: 'plugin-led',
                title: x.enabled ? 'on' : 'off',
                style: 'width:10px;height:10px;border-radius:50%;display:inline-block;background:'
                    + (x.enabled ? 'var(--success,#18c98c)' : 'var(--muted,#888)'),
            }));
        }
        item.appendChild(controls);
        item.addEventListener('click', () => select(x.id));
        item.addEventListener('keydown', (ev) => {
            if (ev.key === 'Enter' || ev.key === ' ') { ev.preventDefault(); select(x.id); }
        });
        return item;
    }

    // The pictures a plugin comes with (the ``screenshots/`` folder of its package, in file
    // name order): a strip of thumbnails; a click shows one large.
    // A click on a picture shows it large.
    function zoom(url, alt) {
        const veil = el('div', {
            style: 'position:fixed;inset:0;z-index:2000;background:rgba(0,0,0,.85);display:flex;align-items:center;justify-content:center;cursor:zoom-out',
        });
        const big = el('img', { alt, style: 'max-width:92vw;max-height:92vh;border-radius:8px' });
        big.src = url;
        veil.appendChild(big);
        const close = () => { veil.remove(); document.removeEventListener('keydown', onKey); };
        const onKey = (ev) => { if (ev.key === 'Escape') close(); };
        veil.addEventListener('click', close);
        document.addEventListener('keydown', onKey);
        document.body.appendChild(veil);
    }

    // The preview of a skin, large, at the top of its details (like a card of the Skins tab).
    function skinPreview(x) {
        const img = el('img', {
            alt: (x.name || x.id) + ' preview', className: 'skin-preview-large',
            style: 'display:block;max-width:100%;max-height:380px;margin:12px 0;border-radius:10px;cursor:zoom-in;background:rgba(255,255,255,0.06)',
        });
        img.src = skinPicture(x, 0);
        img.onerror = () => { img.remove(); };
        img.addEventListener('click', () => zoom(img.src, img.alt));
        return img;
    }

    // ``from``: the first picture to list (a skin's first one is already shown large).
    function gallery(x, from) {
        const strip = el('div', {
            className: 'plugin-screenshots',
            style: 'display:flex;gap:10px;overflow-x:auto;margin:12px 0;padding-bottom:6px',
        });
        for (let n = from || 0; n < x.screenshots; n += 1) {
            const url = BASE + '/screenshot/' + x.id + '/' + n;
            const thumb = el('img', {
                alt: (x.name || x.id) + ' screenshot ' + (n + 1), loading: 'lazy',
                style: 'height:150px;border-radius:8px;cursor:zoom-in;flex:none;background:rgba(255,255,255,0.06)',
            });
            thumb.src = url;
            thumb.onerror = () => { thumb.remove(); };
            thumb.addEventListener('click', () => zoom(url, thumb.alt));
            strip.appendChild(thumb);
        }
        return strip;
    }

    function badge(text, kind, dot) {
        const node = el('span', { className: 'ext-badge' + (kind ? ' ' + kind : '') });
        if (dot) node.appendChild(el('span', { className: 'dot' }));
        node.appendChild(document.createTextNode(text));
        return node;
    }

    function fact(label, value) {
        return el('div', { className: 'ext-fact' }, [
            el('div', { className: 'ext-fact-label', textContent: label }),
            el('div', { className: 'ext-fact-value', textContent: value }),
        ]);
    }

    function detail(x, root) {
        const pane = el('div', { className: 'plugin-detail ext-card' });

        // Who it is: the icon, the name, the id, and what state it is in at a glance.
        const hero = el('div', { className: 'ext-hero' });
        const icon = iconFor(x);
        icon.className = 'ext-hero-icon';
        hero.appendChild(icon);
        const info = el('div', { className: 'ext-hero-info' });
        info.appendChild(el('h3', { className: 'ext-title', textContent: x.name || x.id }));
        info.appendChild(el('div', { className: 'ext-id', textContent: x.id }));
        if (x.authors && x.authors.length) {
            info.appendChild(el('div', { className: 'ext-by', textContent: 'By ' + x.authors.join(' and ') }));
        }
        const badges = el('div', { className: 'ext-badges' });
        if (x.installed) {
            badges.appendChild(badge(x.enabled ? 'Installed ' + x.installed : 'Installed ' + x.installed + ' · off', x.enabled ? 'ok' : 'muted', true));
        } else {
            badges.appendChild(badge('Not installed', 'muted'));
        }
        if (x.update) badges.appendChild(badge('Update ' + x.available, 'accent'));
        if (x.experimental) badges.appendChild(badge('Experimental', 'warn'));
        if (x.default_install) badges.appendChild(badge('Default', 'muted'));
        // A skin says which renderers (avatar formats) it works on; one is installed with it.
        (x.renderers || []).forEach((f) => badges.appendChild(badge('Works with ' + f, 'accent')));
        if (x.repo) badges.appendChild(badge(x.repo, 'muted'));
        info.appendChild(badges);
        hero.appendChild(info);
        pane.appendChild(hero);

        // What can be done: the main action first, in the highlight colour.
        const buttons = el('div', { className: 'ext-actions' });
        const button = (label, path, body, confirmText, className) => buttons.appendChild(el('button', {
            className: className || 'pill', type: 'button', textContent: label,
            onclick: () => act(path, body, root, confirmText, buttons),
        }));
        // Turning a plugin on or off is the toggle of the Installed tab, not a button here.
        if (!x.installed) {
            button('Install', '/install', { id: x.id }, undefined, 'pill pill-accent');
        } else {
            if (x.update) button('Update to ' + x.available, '/update', { id: x.id }, undefined, 'pill pill-accent');
            // Only when an update left the version before it to go back to.
            if (x.previous) button('Roll back to ' + x.previous, '/rollback', { id: x.id });
            button('Uninstall', '/remove', { id: x.id }, 'Its data is removed with it.', 'pill btn-danger');
        }
        pane.appendChild(buttons);

        pane.appendChild(el('div', { className: 'ext-desc', textContent: x.description || 'No description.' }));

        // A skin shows its own picture large; the strip holds the others.
        const isSkin = x.kind === 'skins' && x.screenshots > 0;
        if (isSkin) pane.appendChild(skinPreview(x));
        if (x.screenshots > (isSkin ? 1 : 0)) pane.appendChild(gallery(x, isSkin ? 1 : 0));

        const facts = el('div', { className: 'ext-facts' });
        facts.appendChild(fact('Installed', x.installed || 'No'));
        facts.appendChild(fact('Available', x.available || '–'));
        if (x.repo) facts.appendChild(fact('Repository', x.repo));
        if (x.previous) facts.appendChild(fact('Before the update', x.previous));
        pane.appendChild(facts);

        // What changed in the newest releases, from the manifest's changelog.
        if (x.changelog && x.changelog.length) {
            const news = el('div', { className: 'ext-section plugin-detail-news' });
            news.appendChild(el('div', { className: 'ext-section-title', textContent: 'What is new' }));
            x.changelog.forEach((r) => {
                const entry = el('div', { className: 'ext-release' });
                entry.appendChild(el('div', { className: 'ext-release-head' }, [
                    el('span', { className: 'ext-release-version', textContent: r.version }),
                    el('span', { className: 'ext-release-date', textContent: r.date || '' }),
                ]));
                const notes = el('ul');
                (r.notes || []).forEach((n) => notes.appendChild(el('li', { textContent: n })));
                entry.appendChild(notes);
                news.appendChild(entry);
            });
            pane.appendChild(news);
        }
        return pane;
    }

    // ``scope`` is "plugins" (everything but skins) or "skins" (only skins): the same list,
    // the same details, the same buttons, in two places of the WebUI.
    function catalogView(data, root, scope) {
        const state = catalogState[scope];
        const wantSkins = scope === 'skins';
        const all = data.extensions.filter((x) => (x.kind === 'skins') === wantSkins).sort((a, b) => (a.name || a.id).localeCompare(b.name || b.id));
        if (!state.selectedId || !all.some((x) => x.id === state.selectedId)) state.selectedId = all.length ? all[0].id : '';
        const noun = wantSkins ? 'skin' : 'extension';
        const wrap = el('div', { className: 'catalog-two-col' });
        const left = el('div', { className: 'catalog-col-left' });
        const search = el('input', {
            type: 'search', placeholder: 'Search the catalog…', value: state.filter,
            className: 'plugins-search-input', style: 'margin-bottom:10px;width:100%',
        });
        const list = el('div', { className: 'plugin-list', style: 'display:flex;flex-direction:column;gap:6px' });
        list.setAttribute('role', 'listbox');
        const right = el('div', { className: 'plugin-detail-pane' });
        const draw = () => {
            list.textContent = '';
            const needle = state.filter.trim().toLowerCase();
            const shown = all.filter((x) => !needle || (x.name + ' ' + x.id + ' ' + x.description).toLowerCase().includes(needle));
            // What can be installed comes before what already is.
            const groups = [['Updates', shown.filter((x) => x.update)],
                ['Available', shown.filter((x) => !x.installed)],
                ['Installed', shown.filter((x) => x.installed && !x.update)]];
            groups.forEach(([label, items]) => {
                if (!items.length) return;
                list.appendChild(el('div', { className: 'plugin-category-header', textContent: label, style: 'margin-top:6px' }));
                items.forEach((x) => list.appendChild(listItem(x, (id) => {
                    // On a phone the list and the details are two views, like in Plugins.
                    state.selectedId = id; state.detailOpen = true; draw();
                    try { wrap.scrollIntoView({ block: 'start' }); } catch (e) { /* ignore */ }
                }, state.selectedId)));
            });
            if (!shown.length) list.appendChild(el('div', { className: 'meta', textContent: 'Nothing matches.' }));
            right.textContent = '';
            wrap.classList.toggle('mobile-detail-open', !!state.detailOpen);
            const back = el('button', { type: 'button', className: 'pill plugin-detail-back' });
            back.appendChild(el('span', { className: 'plugin-detail-back-arrow', textContent: '←' }));
            back.appendChild(document.createTextNode(' All ' + noun + 's'));
            back.addEventListener('click', () => {
                state.detailOpen = false; draw();
                try { wrap.scrollIntoView({ block: 'start' }); } catch (e) { /* ignore */ }
            });
            right.appendChild(back);
            const current = all.find((x) => x.id === state.selectedId);
            right.appendChild(current ? detail(current, root) : el('div', { className: 'meta', textContent: 'Select a ' + noun + ' on the left to see what it is.' }));
        };
        search.addEventListener('input', () => { state.filter = search.value; draw(); });
        left.appendChild(search);
        left.appendChild(list);
        wrap.appendChild(left);
        wrap.appendChild(right);
        draw();
        return wrap;
    }

    // A change (install, update, remove, a repository added or removed) and the Refresh button
    // read the repositories' indexes again instead of the copy the Core kept.
    let readAgain = false;

    // Opening the Plugins section (or the Skins one) reads the repositories again by itself, but at
    // most once a minute: the kept copy is good enough between two visits, and every read goes out to
    // the network. The Refresh button and a change always read, whatever the last read was.
    const READ_COOLDOWN_MS = 60000;
    let lastRead = 0;
    function readIfDue() {
        const now = Date.now();
        if (now - lastRead < READ_COOLDOWN_MS) return false;
        lastRead = now;
        readAgain = true;
        return true;
    }

    // One read of the repositories serves every list drawn together (Catalog and Repositories ask at
    // the same time): the second one must not get the copy the first one is replacing.
    let readingNow = null;
    let lastError = '';

    async function overview(root, what) {
        try {
            if (readAgain) {
                readAgain = false;
                lastRead = Date.now();
                readingNow = call('?refresh=true').finally(() => { readingNow = null; });
            }
            return await (readingNow || call(''));
        } catch (e) {
            lastError = what + ' could not be read (' + e.message + ').';
            root.textContent = '';
            return null;
        }
    }

    function problems(data, root) {
        (data.problems || []).forEach((p) => root.appendChild(el('div', { className: 'component-error', textContent: p })));
    }

    // "Update all" of one list (the plugins, or the skins): the same call as the Installed tab's
    // bar, limited to what that list shows.
    async function updateAll(ids, button) {
        button.disabled = true;
        try {
            const result = await call('/update-all', { ids });
            const failed = (result.results || []).filter((r) => !r.ok);
            if (result.updated) toast('Updated ' + result.updated + (result.updated === 1 ? ' extension' : ' extensions'));
            failed.forEach((r) => toast(r.id + ': ' + (r.error || 'failed'), true));
            if (!result.updated && !failed.length) toast(result.error || 'Nothing to update', !!result.error);
            for (const r of (result.results || [])) if (r.ok) await askGrants(r.id, r.requested);
        } catch (e) {
            toast('Update all: ' + e.message, true);
        }
        document.dispatchEvent(new CustomEvent('synth-extensions-changed'));
        await loadUpdates(false);
        reloadComponents();
        watchStarting();
    }

    // The top right of Catalog and Repositories: how many of the listed extensions have a newer
    // version, "Update all" in the highlight colour, and the Refresh button. ``updatable`` is
    // what the list shows with an update (empty on Repositories, which lists no extension).
    function refreshBar(updatable) {
        const button = el('button', {
            type: 'button', className: 'pill', title: 'Refresh: read the repositories again',
            textContent: '🔄',
        });
        button.setAttribute('aria-label', 'Refresh');
        button.addEventListener('click', async () => {
            button.disabled = true;
            readAgain = true;
            start(true);
            await loadUpdates(true);
        });
        const parts = [];
        const count = (updatable || []).length;
        if (count) {
            parts.push(el('span', {
                className: 'plugins-update-count catalog-update-count',
                textContent: count + (count === 1 ? ' update available' : ' updates available'),
            }));
            parts.push(el('button', {
                type: 'button', className: 'pill pill-accent catalog-update-all', textContent: 'Update all',
                onclick: (ev) => updateAll(updatable.map((x) => x.id), ev.currentTarget),
            }));
        }
        parts.push(button);
        return el('div', { className: 'catalog-bar', style: 'display:flex;justify-content:flex-end;align-items:center;gap:10px;margin-bottom:8px' }, parts);
    }

    async function renderCatalog(root, scope) {
        const data = await overview(root, 'The catalog');
        if (!data) {
            root.appendChild(refreshBar());
            root.appendChild(el('div', { className: 'component-error', textContent: lastError }));
            return;
        }
        root.textContent = '';
        const offered = data.extensions.filter((x) => (x.kind === 'skins') === (scope === 'skins'));
        root.appendChild(refreshBar(offered.filter((x) => x.update)));
        problems(data, root);
        if (!offered.length) {
            root.appendChild(el('div', { className: 'meta', textContent: data.repositories.length
                ? 'Nothing is offered by your repositories.'
                : 'Nothing is offered yet: add a repository in the Repositories tab.' }));
            return;
        }
        root.appendChild(catalogView(data, root, scope));
    }

    async function renderRepositories(root) {
        const data = await overview(root, 'The repositories');
        if (!data) {
            // Say why, and keep the way to add a repository: that is what fixes it.
            root.appendChild(refreshBar());
            root.appendChild(el('div', { className: 'component-error', textContent: lastError }));
            root.appendChild(repoForm(root));
            return;
        }
        root.textContent = '';
        root.appendChild(refreshBar());
        problems(data, root);
        root.appendChild(repoTable(data, root));
        root.appendChild(repoForm(root, data));
    }

    // Both views read the same overview; an action redraws whichever are on the page.
    function render() { start(true); }

    // ---- Updates: "Update all" and the count on the Installed tab, a button per plugin ----

    const available = new Map();      // extension id -> { installed, available }
    const updateButtons = new Set();  // { id, node }
    const pending = new Map();        // extension id -> capabilities declared and not granted
    const grantButtons = new Set();   // { id, node }

    function refreshButtons() {
        updateButtons.forEach((entry) => {
            if (!entry.node.isConnected) { updateButtons.delete(entry); return; }
            const found = available.get(entry.id);
            entry.node.hidden = !found;
            if (found) entry.node.title = 'Update ' + entry.id + ' to ' + found.available + ' (now ' + found.installed + ')';
        });
        grantButtons.forEach((entry) => {
            if (!entry.node.isConnected) { grantButtons.delete(entry); return; }
            const caps = pending.get(entry.id) || entry.initial || [];
            entry.node.hidden = !caps.length;
            if (caps.length) entry.node.title = 'Waiting for permissions: ' + caps.join(', ') + ' (click to review)';
        });
    }

    function renderUpdateBar() {
        const bar = document.getElementById('plugins-update-bar');
        if (!bar) return;
        bar.textContent = '';
        const count = available.size;
        if (!count) return;
        bar.appendChild(el('span', {
            className: 'plugins-update-count',
            textContent: count + (count === 1 ? ' updatable plugin' : ' updatable plugins'),
        }));
        bar.appendChild(el('button', {
            type: 'button', className: 'pill pill-accent', textContent: 'Update all',
            onclick: async (ev) => {
                const button = ev.currentTarget;
                button.disabled = true;
                try {
                    const result = await call('/update-all', {});
                    const failed = (result.results || []).filter((r) => !r.ok);
                    if (result.updated) toast('Updated ' + result.updated + (result.updated === 1 ? ' plugin' : ' plugins'));
                    failed.forEach((r) => toast(r.id + ': ' + (r.error || 'failed'), true));
                    if (!result.updated && !failed.length) toast(result.error || 'Nothing to update', !!result.error);
                    for (const r of (result.results || [])) if (r.ok) await askGrants(r.id, r.requested);
                } catch (e) {
                    toast('Update all: ' + e.message, true);
                }
                await loadUpdates(true);
                reloadComponents();
            },
        }));
    }

    // The Plugins > Installed list, read again now and while the extension comes up: it is
    // listed as Booting at once, and turns Running (or Failed) without a page reload.
    function refreshInstalled() {
        const hub = window.SynthWebUI;
        if (hub && typeof hub.loadEnginesSummary === 'function') hub.loadEnginesSummary();
    }
    function watchStarting() {
        [0, 1500, 4000, 9000, 18000, 35000, 60000].forEach((ms) => setTimeout(refreshInstalled, ms));
    }

    function reloadComponents() {
        readAgain = true; // something changed: the indexes are read again, not the kept copy
        const hub = window.SynthWebUI;
        if (hub && typeof hub.loadEnginesSummary === 'function') hub.loadEnginesSummary();
        start(true);
    }

    async function loadUpdates(refresh) {
        try {
            const data = await call('/updates' + (refresh ? '?refresh=true' : ''));
            available.clear();
            (data.updates || []).forEach((u) => available.set(u.id, u));
            pending.clear();
            Object.keys(data.ungranted || {}).forEach((id) => pending.set(id, data.ungranted[id]));
            // What the server has just said wins over what the list was drawn with.
            grantButtons.forEach((entry) => { entry.initial = null; });
        } catch (e) { /* the page just shows no update */ }
        renderUpdateBar();
        refreshButtons();
    }

    // The button of one plugin: hidden until its extension has an update.
    function updateButton(extensionId) {
        const node = el('button', { type: 'button', className: 'plugin-banner-update', hidden: true });
        node.setAttribute('aria-label', 'Update ' + extensionId);
        node.innerHTML = '<svg viewBox="0 0 24 24" width="14" height="14" aria-hidden="true"><path d="M12 4l7 8h-4.5v8h-5v-8H5z" fill="currentColor"/></svg>';
        node.addEventListener('click', async (ev) => {
            ev.stopPropagation();
            node.disabled = true;
            try {
                const result = await call('/update', { id: extensionId });
                if (result.ok) {
                    // Say what really happened: the version it was and the one it is now.
                    toast(result.from && result.to && result.from === result.to
                        ? extensionId + ' is already at ' + result.to
                        : 'Updated ' + extensionId + (result.to ? ' to ' + result.to : ''));
                    await askGrants(extensionId, result.requested);
                }
                else toast(result.error || 'Update failed', true);
            } catch (e) {
                toast('Update: ' + e.message, true);
            }
            node.disabled = false;
            await loadUpdates(true);
            reloadComponents();
        });
        updateButtons.add({ id: extensionId, node });
        refreshButtons();
        return node;
    }

    // The marker of a plugin that declares permissions nobody granted (a new version asking for
    // more, or an install where they were declined): hidden until there is one, like the update
    // arrow. Clicking it opens the plugin, whose pane has the permissions to switch on or off.
    // ``initial`` is what the list was drawn with, so it shows before the first refresh.
    function grantButton(extensionId, initial) {
        const node = el('button', { type: 'button', className: 'plugin-banner-update plugin-banner-grant', hidden: true });
        node.setAttribute('aria-label', 'Permissions of ' + extensionId + ' are waiting');
        node.innerHTML = '<svg viewBox="0 0 24 24" width="14" height="14" aria-hidden="true"><path d="M12 2 4 5v6c0 5 3.4 9.7 8 11 4.6-1.3 8-6 8-11V5l-8-3zm-1 5h2v6h-2V7zm0 8h2v2h-2v-2z" fill="currentColor"/></svg>';
        grantButtons.add({ id: extensionId, node, initial: Array.isArray(initial) ? initial : null });
        refreshButtons();
        return node;
    }

    // The permissions of an installed extension, one switch each, as on a phone: what it
    // declares, what is allowed, and one button that applies the choice (and restarts it).
    function permissionsPanel(extensionId, name) {
        const box = el('div', { className: 'plugin-permissions ext-section' });
        box.appendChild(el('div', { className: 'ext-section-title', textContent: 'Permissions' }));
        const list = el('div', { style: 'display:flex;flex-direction:column;gap:8px;margin-top:6px' });
        const note = el('div', { className: 'meta' });
        const apply = el('button', { type: 'button', className: 'pill pill-accent', textContent: 'Apply', disabled: true });
        apply.style.marginTop = '10px';
        const switches = [];
        const changed = () => { apply.disabled = !switches.some((x) => x.box.checked !== x.was); };
        box.appendChild(list);
        box.appendChild(note);
        box.appendChild(apply);
        call('/permissions?id=' + encodeURIComponent(extensionId)).then((data) => {
            const rows = (data && data.permissions) || [];
            if (!rows.length) { note.textContent = 'It asks for no permissions.'; apply.hidden = true; return; }
            rows.forEach((row) => {
                const line = el('label', { style: 'display:flex;align-items:center;gap:10px;cursor:pointer' });
                const toggle = el('span', { className: 'plugin-toggle', style: 'display:inline-block' });
                const input = el('input', { type: 'checkbox' });
                input.checked = !!row.granted;
                toggle.appendChild(input);
                toggle.appendChild(el('span', { className: 'slider' }));
                const words = el('span', { style: 'display:flex;flex-direction:column' });
                words.appendChild(el('span', { textContent: row.name, style: 'font-weight:600' }));
                if (row.text) words.appendChild(el('span', { className: 'meta', textContent: row.text }));
                line.appendChild(toggle);
                line.appendChild(words);
                input.addEventListener('change', changed);
                list.appendChild(line);
                switches.push({ box: input, name: row.name, was: !!row.granted });
            });
            const all = el('button', { type: 'button', className: 'pill', textContent: 'Allow all', style: 'margin-top:10px;margin-right:8px' });
            all.addEventListener('click', () => { switches.forEach((x) => { x.box.checked = true; }); changed(); });
            box.insertBefore(all, apply);
        }).catch((e) => { note.textContent = 'The permissions could not be read (' + e.message + ').'; apply.hidden = true; });
        apply.addEventListener('click', async () => {
            apply.disabled = true;
            try {
                const result = await call('/permissions', { id: extensionId, granted: switches.filter((x) => x.box.checked).map((x) => x.name) });
                if (result.ok) toast('Permissions of ' + (name || extensionId) + ' saved' + (result.runtime ? ' (' + result.runtime + ')' : ''));
                else toast(result.error || 'Could not save the permissions', true);
            } catch (e) {
                toast('Permissions: ' + e.message, true);
            }
            await loadUpdates(true);
            reloadComponents();
            // Switching a permission restarts the extension: its menu entry follows.
            document.dispatchEvent(new CustomEvent('synth-extensions-changed'));
        });
        return box;
    }

    // The red button of the Installed detail pane: removes the extension and its data.
    function uninstallButton(extensionId, label) {
        const node = el('button', { type: 'button', className: 'pill btn-danger', textContent: 'Uninstall' });
        node.addEventListener('click', async () => {
            const what = label || extensionId;
            const yes = await ask({
                title: 'Uninstall ' + what + '?',
                message: 'Its files and its data are removed.',
                confirmLabel: 'Uninstall', danger: true,
            });
            if (!yes) return;
            node.disabled = true;
            try {
                const result = await call('/remove', { id: extensionId });
                if (result.ok) toast('Uninstalled ' + what);
                else toast(result.error || 'Uninstall failed', true);
            } catch (e) {
                toast('Uninstall: ' + e.message, true);
            }
            node.disabled = false;
            await loadUpdates(true);
            reloadComponents();
        });
        return node;
    }

    window.SynthExtensionUpdates = { button: updateButton, grantButton, permissionsPanel, refresh: loadUpdates, uninstallButton };
    window.SynthExtensionStore = { refresh: () => start(true) };

    // The Plugins section is drawn again on every visit: fill the bar whenever it appears.
    let barTimer = null;
    new MutationObserver(() => {
        clearTimeout(barTimer);
        barTimer = setTimeout(() => {
            const bar = document.getElementById('plugins-update-bar');
            if (bar && !bar.dataset.ready) {
                bar.dataset.ready = '1';
                renderUpdateBar();
                const fresh = readIfDue();
                start(false);
                loadUpdates(fresh);
            }
        }, 150);
    }).observe(document.documentElement, { childList: true, subtree: true });

    function start(refresh) {
        // The Skins page has its own catalog (skins only) and shows the same repositories.
        [['extension-catalog', (h) => renderCatalog(h, 'plugins')],
            ['skins-extension-catalog', (h) => renderCatalog(h, 'skins')],
            ['extension-repositories', renderRepositories],
            ['skins-extension-repositories', renderRepositories]].forEach(([id, draw]) => {
            const host = document.getElementById(id);
            if (host && (refresh || !host.dataset.ready)) { host.dataset.ready = '1'; draw(host); }
        });
    }
    document.addEventListener('DOMContentLoaded', () => start(false));
    // Opening either tab shows the current state, not what it was at page load.
    document.addEventListener('click', (ev) => {
        const t = ev.target;
        if (t && t.matches && t.matches('.plugins-subnav-btn[data-plugins-subtab="catalog"], .plugins-subnav-btn[data-plugins-subtab="repositories"], .skins-subnav-btn[data-skins-subtab="catalog"], .skins-subnav-btn[data-skins-subtab="repositories"], .nav-btn[data-tab="skins"]')) {
            readIfDue();
            setTimeout(() => start(true), 0);
        }
    });
    start(false);
})();
