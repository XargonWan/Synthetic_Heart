/* The stage slot of the chat page: where the avatar is drawn.
 *
 * The Core keeps the stage (``.home-vrm``, with its canvas) and knows nothing about model
 * formats. A renderer is an extension (``official/vrm_renderer``) that declares
 * ``provides.renderer``; this script asks the Core which one is running
 * (``/api/extensions/renderer``) and loads its module into this page, where it finds the
 * canvas and the Karada frames as before. With no renderer the stage is hidden: the chat page
 * shows no 3D environment, and Karada keeps running for whoever else listens.
 *
 * A renderer that is still starting (a first start installs it and boots it in the
 * background) is waited for a minute, with the stage hidden meanwhile (no "Summoning" screen
 * for something that may never come); one installed later needs a page reload.
 *
 * The viewer that used to live here (vrm-viewer.mjs and its helpers) was removed in commit
 * f00fbf15 and now ships in the vrm_renderer extension; find the old files with
 * ``git log --diff-filter=D -- res/synth_webui/js/vrm-viewer.mjs``.
 */
(function () {
    'use strict';
    const URL_RENDERER = '/api/extensions/renderer';
    const WAIT_STEPS_MS = [0, 1000, 2000, 3000, 5000, 5000, 8000, 10000, 15000];

    /* Model loading progress.
     *
     * The Karada owns it: a renderer (VRM today; Live2D, Inochi2D... tomorrow) only REPORTS how
     * far it is, with ``SynthKarada.reportLoading``, and the loading screen is drawn from the
     * ``avatar_loading`` frames the Karada sends to every client (and from its full state, for
     * a client that joins late). So every renderer shows the same progress, the same way.
     */
    const LOADING_LABELS = { download: 'Downloading', parse: 'Reading model', prepare: 'Preparing', ready: 'Ready' };
    const REPORT_MIN_INTERVAL_MS = 120;
    let lastReport = 0;
    let pendingReport = null;
    let pendingTimer = null;

    function applyLoading(frame) {
        const bar = document.getElementById('vrm-loading-bar');
        const label = document.getElementById('vrm-loading-stage');
        if (!bar || !frame) return;
        const fill = bar.querySelector('.vrm-loading-bar-fill');
        const known = typeof frame.progress === 'number' && isFinite(frame.progress);
        const percent = known ? Math.round(Math.min(1, Math.max(0, frame.progress)) * 100) : null;
        bar.classList.toggle('indeterminate', !known);
        if (known) {
            if (fill) fill.style.width = percent + '%';
            bar.setAttribute('aria-valuenow', String(percent));
        } else {
            bar.removeAttribute('aria-valuenow');
        }
        if (label) {
            const text = LOADING_LABELS[frame.stage] || '';
            label.textContent = known && frame.stage !== 'ready' ? text + ' · ' + percent + '%' : text;
        }
    }

    function sendReport(report) {
        lastReport = Date.now();
        try {
            fetch('/api/karada/loading', {
                method: 'POST',
                credentials: 'same-origin',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(report),
                keepalive: true,
            }).catch(() => {});
        } catch (err) { /* the bar is cosmetic */ }
    }

    /* Report ``{stage, progress, name}``; progress is the overall 0..1 or null if unknown. Bursts
     * are thinned (the latest wins) except a change of stage, which is always sent at once. */
    function reportLoading(stage, progress, name) {
        const report = { stage: stage, progress: progress == null ? null : progress, name: name || null };
        const stageChanged = !pendingReport || pendingReport.stage !== stage;
        pendingReport = report;
        const wait = REPORT_MIN_INTERVAL_MS - (Date.now() - lastReport);
        if (stageChanged || wait <= 0) {
            if (pendingTimer) { clearTimeout(pendingTimer); pendingTimer = null; }
            sendReport(report);
            return;
        }
        if (!pendingTimer) {
            pendingTimer = setTimeout(() => {
                pendingTimer = null;
                sendReport(pendingReport);
            }, wait);
        }
    }

    window.SynthKarada = Object.assign(window.SynthKarada || {}, {
        reportLoading: reportLoading,
        applyLoading: applyLoading,
    });

    async function catchUpLoading() {
        try {
            const response = await fetch('/api/karada/state', { credentials: 'same-origin', cache: 'no-store' });
            if (!response.ok) return;
            const state = await response.json();
            if (state && state.loading) applyLoading(state.loading);
        } catch (err) { /* nothing to catch up on */ }
    }

    function stage() {
        return document.querySelector('.home-vrm');
    }

    function showStage(visible) {
        const node = stage();
        if (!node) return;
        node.style.display = visible ? '' : 'none';
        document.body.classList.toggle('no-avatar-renderer', !visible);
    }

    async function ask() {
        try {
            const response = await fetch(URL_RENDERER, { credentials: 'same-origin' });
            if (!response.ok) return null;
            const data = await response.json();
            return data && data.renderer ? data.renderer : null;
        } catch (err) {
            return null;
        }
    }

    function pause(ms) {
        return new Promise((resolve) => setTimeout(resolve, ms));
    }

    async function start() {
        let renderer = null;
        for (const wait of WAIT_STEPS_MS) {
            if (wait) await pause(wait);
            renderer = await ask();
            if (renderer) break;
            showStage(false);
        }
        if (!renderer) {
            console.info('[renderer] no avatar renderer is running: the stage stays empty');
            window.__synth_renderer = null;
            return;
        }
        showStage(true);
        window.__synth_renderer = renderer;
        try {
            await import(renderer.module);
            console.info('[renderer] ' + renderer.extension_id + ' (' + renderer.format + ') loaded');
        } catch (err) {
            console.error('[renderer] ' + renderer.extension_id + ' could not be loaded', err);
            showStage(false);
        }
    }

    catchUpLoading();
    start();
})();
