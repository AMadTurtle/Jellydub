/*
 * JellyDub browser script.
 *  - JellyDub.mountManual(el): the "dub something now" search + queue widget, used by the plugin's
 *    settings page and by the Plugin Pages sidebar page.
 *  - When loaded into every page (via the File Transformation plugin), adds an admin-only Dub button
 *    to item pages and hides the JellyDub sidebar entry from non-admins.
 * Everything it does goes through JellyDub's admin-only API; this file itself holds no secrets.
 */
(function () {
    'use strict';
    if (window.JellyDub) {
        return;
    }

    const JD = {};
    window.JellyDub = JD;

    function esc(s) {
        return String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
    }

    function client() {
        return window.ApiClient && window.ApiClient.accessToken && window.ApiClient.accessToken() ? window.ApiClient : null;
    }

    /** Calls JellyDub's API. Rejects with a readable message. */
    JD.api = function (method, path, query, body) {
        const api = client();
        if (!api) {
            return Promise.reject(new Error('Not signed in.'));
        }
        const opts = { type: method, url: api.getUrl(path, query || {}) };
        if (method === 'GET' || method === 'POST') {
            opts.dataType = 'json';
        }
        if (body !== undefined) {          // secrets and other data go in the body, never in the URL
            opts.data = JSON.stringify(body);
            opts.contentType = 'application/json';
        }
        return api.ajax(opts).catch(function (err) {
            const status = err && (err.status || (err.response && err.response.status));
            let msg = 'Request failed';
            if (status === 401 || status === 403) msg = 'Only administrators can do that.';
            else if (status === 404) msg = 'Not found (is JellyDub installed and Jellyfin restarted?).';
            else if (status) msg = 'Server error ' + status + '.';
            else if (err && err.message) msg = err.message;
            throw new Error(msg);
        });
    };

    let adminPromise = null;
    let adminToken = null;
    JD.isAdmin = function () {
        const api = client();
        if (!api) {
            return Promise.resolve(false);
        }
        if (!adminPromise || adminToken !== api.accessToken()) {
            adminToken = api.accessToken();  // re-check after signing in as someone else
            adminPromise = api.getCurrentUser()
                .then(u => !!(u && u.Policy && u.Policy.IsAdministrator))
                .catch(function () { adminPromise = null; return false; });
        }
        return adminPromise;
    };

    function toast(text) {
        let el = document.getElementById('jellydubToast');
        if (!el) {
            el = document.createElement('div');
            el.id = 'jellydubToast';
            el.style.cssText = 'position:fixed;left:50%;bottom:5em;transform:translateX(-50%);z-index:99999;' +
                'background:rgba(20,20,20,.95);color:#fff;padding:.8em 1.2em;border-radius:.4em;' +
                'box-shadow:0 4px 16px rgba(0,0,0,.5);max-width:90vw;transition:opacity .3s';
            document.body.appendChild(el);
        }
        el.textContent = text;
        el.style.opacity = '1';
        clearTimeout(el._t);
        el._t = setTimeout(() => { el.style.opacity = '0'; }, 4000);
    }
    JD.toast = toast;

    function dub(itemId, redo) {
        return JD.api('POST', 'JellyDub/Items/' + itemId + '/Dub', { redo: !!redo }).then(function (r) {
            const n = r.Queued ?? r.queued ?? 0;
            const found = r.Found ?? r.found ?? 0;
            if (n) return 'Queued ' + n + ' item' + (n === 1 ? '' : 's') + ' for dubbing.';
            if (!found) return 'Nothing to dub here (no episode or movie files found).';
            return 'Already dubbed. Use Redo to replace the existing dub.';
        });
    }

    function cancel(itemId) {
        return JD.api('DELETE', 'JellyDub/Items/' + itemId + '/Dub');
    }

    // ------------------------------------------------------------------ manual dub widget

    /** Renders search + queue into el. Safe to call more than once on the same element. */
    JD.mountManual = function (el) {
        if (!el || el.dataset.jdMounted) {
            return;
        }
        el.dataset.jdMounted = '1';
        el.innerHTML =
            '<div class="inputContainer">' +
            '  <label class="inputLabel" style="display:block;margin-bottom:.3em">Search for a series, season, episode or movie</label>' +
            '  <input type="search" class="emby-input jdSearch" autocomplete="off" placeholder="Type at least 2 letters" style="width:100%" />' +
            '</div>' +
            '<label style="display:flex;align-items:center;gap:.5em;margin:.4em 0 1em">' +
            '  <input type="checkbox" class="jdRedo" /> <span>Redo: replace an existing AI dub</span></label>' +
            '<div class="jdResults"></div>' +
            '<h3 class="sectionTitle" style="margin-top:1.5em">Queue</h3>' +
            '<div class="jdQueue fieldDescription">Loading…</div>';

        const input = el.querySelector('.jdSearch');
        const results = el.querySelector('.jdResults');
        const queue = el.querySelector('.jdQueue');
        let timer = null;
        let seq = 0;

        function search() {
            const term = input.value.trim();
            const mine = ++seq;
            if (term.length < 2) {
                results.innerHTML = '';
                return;
            }
            results.innerHTML = '<div class="fieldDescription">Searching…</div>';
            JD.api('GET', 'JellyDub/Search', { term: term, limit: 25 }).then(function (items) {
                if (mine !== seq) return;
                results.innerHTML = (items || []).map(function (i) {
                    const what = (i.Kind === 'Series' || i.Kind === 'Season') ? 'Dub all episodes' : 'Dub';
                    const badge = i.State === 'Running' || i.State === 'Queued' ? ' · ' + esc(i.State.toLowerCase())
                        : (i.Dubbed ? ' · dubbed' : '');
                    return '<div style="padding:.4em 0;display:flex;align-items:center;gap:1em;flex-wrap:wrap">' +
                        '<span style="flex:1;min-width:12em">' + esc(i.Label) +
                        ' <span style="opacity:.6">(' + esc(i.Kind) + badge + ')</span></span>' +
                        '<button is="emby-button" type="button" class="raised button-submit emby-button" data-jd-dub="' + esc(i.Id) + '">' + what + '</button></div>';
                }).join('') || '<div class="fieldDescription">No matches.</div>';
            }).catch(function (e) {
                if (mine === seq) results.innerHTML = '<div class="fieldDescription" style="color:#e57373">Search failed: ' + esc(e.message) + '</div>';
            });
        }

        function refresh() {
            JD.api('GET', 'JellyDub/Status').then(function (jobs) {
                if (!jobs || !jobs.length) {
                    queue.textContent = 'Nothing queued.';
                    return;
                }
                queue.innerHTML = jobs.map(function (j) {
                    const active = j.State === 'Running' || j.State === 'Queued';
                    const detail = j.State === 'Running' ? esc(j.Stage) + ' · ' + Math.round(j.Progress) + '%' : esc(j.Message || '');
                    const btn = active ? '<button is="emby-button" type="button" class="emby-button" data-jd-cancel="' + esc(j.ItemId) + '" style="margin-left:1em">Cancel</button>' : '';
                    return '<div style="padding:.35em 0"><b>' + esc(j.State) + '</b> · ' + esc(j.Name) +
                        ' <span style="opacity:.7">' + detail + '</span>' + btn + '</div>';
                }).join('');
            }).catch(function (e) {
                queue.textContent = 'Could not load the queue: ' + e.message;
            });
        }

        input.addEventListener('input', function () {
            clearTimeout(timer);
            timer = setTimeout(search, 300);
        });

        el.addEventListener('click', function (e) {
            const d = e.target.closest('[data-jd-dub]');
            const c = e.target.closest('[data-jd-cancel]');
            if (d) {
                d.disabled = true;
                dub(d.dataset.jdDub, el.querySelector('.jdRedo').checked)
                    .then(msg => { toast(msg); refresh(); search(); })
                    .catch(err => toast('Dub failed: ' + err.message))
                    .finally(() => { d.disabled = false; });
            }
            if (c) {
                cancel(c.dataset.jdCancel).then(refresh, refresh);
            }
        });

        refresh();
        // Poll while the widget is on screen; stop once Jellyfin removes the page.
        const poll = setInterval(function () {
            if (!document.body.contains(el)) {
                clearInterval(poll);
                return;
            }
            if (el.offsetParent !== null) refresh();
        }, 4000);
    };

    // ------------------------------------------------------------------ item-page Dub button

    function currentDetailsId() {
        const h = window.location.hash || '';
        if (!/^#\/details\b/.test(h)) return null;
        const q = h.indexOf('?');
        return q < 0 ? null : new URLSearchParams(h.substring(q + 1)).get('id');
    }

    function closeMenu() {
        const m = document.getElementById('jellydubMenu');
        if (m) m.remove();
    }

    function openMenu(btn, itemId) {
        closeMenu();
        const menu = document.createElement('div');
        menu.id = 'jellydubMenu';
        menu.style.cssText = 'position:fixed;z-index:99998;min-width:16em;max-width:90vw;background:rgba(28,28,28,.98);' +
            'color:#fff;border-radius:.4em;box-shadow:0 6px 24px rgba(0,0,0,.6);padding:.5em 0';
        menu.innerHTML = '<div style="padding:.6em 1em;opacity:.7">Loading…</div>';
        const r = btn.getBoundingClientRect();
        menu.style.left = Math.max(8, Math.min(r.left, window.innerWidth - 280)) + 'px';
        menu.style.top = (r.bottom + 6) + 'px';
        document.body.appendChild(menu);

        JD.api('GET', 'JellyDub/Items/' + itemId + '/Info').then(function (info) {
            if (!info.Supported) {
                menu.innerHTML = '<div style="padding:.6em 1em">JellyDub can\'t dub this kind of item.</div>';
                return;
            }
            const several = info.Total > 1 || info.Kind === 'Series' || info.Kind === 'Season';
            let status = several
                ? info.Dubbed + ' of ' + info.Total + ' dubbed'
                : (info.Dubbed ? 'Has an AI dub' : 'No AI dub yet');
            if (info.State === 'Running') status += ' · dubbing now: ' + esc(info.Stage || '') + ' ' + Math.round(info.Progress || 0) + '%';
            else if (info.Active) status += ' · ' + info.Active + ' in the queue';
            else if (info.State === 'Failed' && info.Message) status += ' · last try failed: ' + esc(info.Message);

            const item = (act, label) => '<div data-jd-act="' + act + '" style="padding:.7em 1em;cursor:pointer" ' +
                'onmouseover="this.style.background=\'rgba(255,255,255,.1)\'" onmouseout="this.style.background=\'\'">' + label + '</div>';
            let html = '<div style="padding:.4em 1em .6em;opacity:.75;font-size:.9em;border-bottom:1px solid rgba(255,255,255,.1)"><b>JellyDub</b><br>' + status + '</div>';
            if (!info.Total) {
                html += '<div style="padding:.7em 1em;opacity:.7">No video files found to dub.</div>';
            } else {
                if (info.Dubbed < info.Total) html += item('dub', several ? 'Dub episodes that have no AI dub' : 'Dub');
                if (info.Dubbed > 0) html += item('redo', several ? 'Redo all AI dubs' : 'Redo the AI dub');
                if (info.Active || info.State === 'Running' || info.State === 'Queued') html += item('cancel', 'Cancel');
            }
            menu.innerHTML = html;
        }).catch(function (e) {
            menu.innerHTML = '<div style="padding:.6em 1em;color:#e57373">' + esc(e.message) + '</div>';
        });

        menu.addEventListener('click', function (e) {
            const act = e.target.closest('[data-jd-act]');
            if (!act) return;
            const a = act.dataset.jdAct;
            closeMenu();
            if (a === 'cancel') {
                cancel(itemId).then(() => toast('Cancelled.'), err => toast(err.message));
            } else {
                dub(itemId, a === 'redo').then(toast, err => toast('Dub failed: ' + err.message));
            }
        });
    }

    function ensureItemButton() {
        const id = currentDetailsId();
        const page = document.querySelector('.itemDetailPage:not(.hide)');
        const bar = page && page.querySelector('.mainDetailButtons');
        if (!id || !bar) return;
        const existing = bar.querySelector('.btnJellyDub');
        if (existing && existing.dataset.id === id) return;
        if (existing) existing.remove();

        // No server call here: this runs on every page change, and asking about a whole series each
        // time made series pages hang. The menu asks the server when it is opened.
        const btn = document.createElement('button');
        btn.setAttribute('is', 'emby-button');
        btn.type = 'button';
        btn.className = 'button-flat detailButton emby-button btnJellyDub';
        btn.title = 'JellyDub: AI English dub';
        btn.dataset.id = id;
        btn.innerHTML = '<div class="detailButton-content"><span class="material-icons detailButton-icon record_voice_over" aria-hidden="true"></span></div>';
        btn.addEventListener('click', function (e) {
            e.stopPropagation();
            openMenu(btn, id);
        });
        bar.appendChild(btn);
    }

    function hideSidebarEntry() {
        document.querySelectorAll('[data-plugin-pages][href*="JellyDub"]').forEach(a => a.remove());
    }

    function startPageHooks() {
        let scheduled = false;
        const tick = function () {
            scheduled = false;
            JD.isAdmin().then(function (admin) {
                if (admin) ensureItemButton();
                else hideSidebarEntry();
            });
        };
        const schedule = function () {
            if (!scheduled) {
                scheduled = true;
                setTimeout(tick, 250);
            }
        };
        new MutationObserver(schedule).observe(document.body, { childList: true, subtree: true });
        window.addEventListener('hashchange', function () { closeMenu(); schedule(); });
        document.addEventListener('click', function (e) {
            if (!e.target.closest('#jellydubMenu')) closeMenu();
        });
        schedule();
    }

    // Loaded from index.html (File Transformation): run the page hooks. Loaded on demand by the
    // settings page or the sidebar page: those only need mountManual.
    const me = document.currentScript;
    if (me && me.getAttribute('plugin') === 'JellyDub') {
        const go = function () {
            if (document.body) startPageHooks();
            else setTimeout(go, 100);
        };
        go();
    }

    /** Loads this script once from a page that doesn't have it yet. */
    JD.loaded = Promise.resolve(JD);
})();
