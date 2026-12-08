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

    start();
})();
