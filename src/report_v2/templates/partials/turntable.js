        // Shared SpinSleeve turntable player (APP-08); included by crate and album templates.
        // ===================== Turntable Player (APP-08 Phase 1) =====================
        const TT = {
            player: null, deviceId: null, ready: false, premium: false,
            currentUri: '', lastState: null, albumId: '', trackUris: [],
            activeDeviceId: null, stateTimer: null
        };
        const TT_PREFIX = window.location.pathname.startsWith('/beta') ? '/beta' : '';

        window.onSpotifyWebPlaybackSDKReady = () => {
            fetch(`${TT_PREFIX}/api/turntable/token`).then(r => (r.ok ? r.json() : null)).then(data => {
                if (!data || !data.access_token) return; // stay preview-only
                const player = new Spotify.Player({
                    name: 'SpinSleeve Turntable',
                    volume: 0.8,
                    getOAuthToken: cb => {
                        fetch(`${TT_PREFIX}/api/turntable/token`).then(r => r.json()).then(d => d.access_token && cb(d.access_token));
                    }
                });
                TT.player = player;
                player.addListener('ready', ({ device_id }) => {
                    TT.deviceId = device_id; TT.ready = true;
                });
                player.addListener('initialization_error', ({ message }) => console.warn('TT init:', message));
                player.addListener('authentication_error', ({ message }) => console.warn('TT auth:', message));
                player.addListener('player_state_changed', state => {
                    if (!state) return;
                    TT.lastState = state;
                    updateTurntableUI(state);
                    ttHighlightPlaying(state.track_window.current_track && state.track_window.current_track.uri);
                });
                player.connect();
            });
        };
        (function loadTTsdk() {
            const s = document.createElement('script');
            s.src = 'https://sdk.scdn.co/spotify-player.js'; s.async = true;
            document.body.appendChild(s);
        })();

        function fmtSecs(ms) {
            const m = Math.floor(ms / 60000), sec = Math.floor((ms % 60000) / 1000);
            return `${m}:${String(sec).padStart(2, '0')}`;
        }

        function updateTurntableUI(state) {
            const bar = document.getElementById('turntableBar');
            bar.classList.remove('-translate-y-40', 'opacity-0', 'pointer-events-none');
            const track = state.track_window.current_track;
            document.getElementById('ttTrack').innerText = track.name;
            document.getElementById('ttArtist').innerText = track.artists.map(a => a.name).join(', ');
            const art = document.getElementById('ttLabelArt');
            art.src = (track.album.images[track.album.images.length - 1] || {}).url || '';
            art.style.animation = state.paused ? 'none' : 'ttspin 1.8s linear infinite';
            document.getElementById('ttDuration').innerText = fmtSecs(state.duration);
            document.getElementById('ttElapsed').innerText = fmtSecs(state.position);
            document.getElementById('ttProgress').style.width = `${state.duration ? (state.position / state.duration) * 100 : 0}%`;
            document.getElementById('ttPlayIcon').innerText = state.paused ? '▶' : '❚❚';
        }

        async function spinAlbum(albumId, albumName, artistName, coverUrl) {
            if (!TT.ready || !TT.deviceId) return false;
            TT.albumId = albumId;
            TT.trackUris = [];
            document.getElementById('ttTracklistPanel').classList.add('hidden');
            const res = await fetch(`${TT_PREFIX}/api/turntable/play`, {
                method: 'POST', headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ album_id: albumId, device_id: TT.activeDeviceId || TT.deviceId })
            });
            if (!res.ok) return false;
            if (typeof stopPreview === 'function') stopPreview(); // turntable wins: kill any 30s snippet before it starts
            // Optimistic fill; player_state_changed confirms shortly after
            const bar = document.getElementById('turntableBar');
            bar.classList.remove('-translate-y-40', 'opacity-0', 'pointer-events-none');
            document.getElementById('ttTrack').innerText = albumName || 'Spinning…';
            document.getElementById('ttArtist').innerText = artistName || '';
            if (coverUrl) document.getElementById('ttLabelArt').src = coverUrl;
            return true;
        }

        async function ttToggleTracklist() {
            const panel = document.getElementById('ttTracklistPanel');
            if (!panel.classList.contains('hidden')) { panel.classList.add('hidden'); return; }
            panel.classList.remove('hidden');
            if (!TT.albumId) { panel.innerHTML = '<p class="text-xs text-gray-500 italic text-center py-3">No album spinning.</p>'; return; }
            panel.innerHTML = '<p class="text-xs text-gray-500 italic text-center py-3">Loading tracklist…</p>';
            try {
                const res = await fetch(`${TT_PREFIX}/api/album/${TT.albumId}/tracks`);
                const data = await res.json();
                if (data.status !== 'success' || !data.sides) throw new Error('no tracklist');
                ttRenderTracklist(data.sides);
            } catch (e) {
                panel.innerHTML = '<p class="text-xs text-gray-500 italic text-center py-3">Tracklisting unavailable.</p>';
            }
        }

        function ttRenderTracklist(sides) {
            const panel = document.getElementById('ttTracklistPanel');
            panel.innerHTML = '';
            TT.trackUris = [];
            for (const tracks of Object.values(sides)) {
                tracks.forEach(t => {
                    const idx = TT.trackUris.length;
                    TT.trackUris.push(t.uri);
                    const row = document.createElement('div');
                    row.className = 'tt-tl-row group flex items-center justify-between p-1.5 rounded-lg hover:bg-emerald-500/10 cursor-pointer transition';
                    row.onclick = () => ttPlayTrack(idx, t.name);
                    const left = document.createElement('div');
                    left.className = 'flex items-center gap-2.5 min-w-0 pr-2';
                    const num = document.createElement('span');
                    num.className = 'text-[10px] font-mono text-gray-500 w-4 text-right';
                    num.textContent = t.track_number;
                    const name = document.createElement('span');
                    name.className = 'text-xs font-medium text-gray-200 group-hover:text-emerald-400 truncate';
                    name.textContent = t.name;
                    left.append(num, name);
                    const dur = document.createElement('span');
                    dur.className = 'text-[10px] font-mono text-gray-500 shrink-0';
                    dur.textContent = t.duration_str || '';
                    row.append(left, dur);
                    panel.appendChild(row);
                });
            }
            ttHighlightPlaying(TT.lastState && TT.lastState.track_window.current_track && TT.lastState.track_window.current_track.uri);
        }

        async function ttPlayTrack(idx, name) {
            const uri = TT.trackUris[idx];
            if (!uri || !TT.albumId || !TT.deviceId) return;
            const res = await fetch(`${TT_PREFIX}/api/turntable/play`, {
                method: 'POST', headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ album_id: TT.albumId, device_id: TT.activeDeviceId || TT.deviceId, track_uri: uri })
            });
            if (!res.ok) return;
            // Optimistic; state confirmation comes from the SDK (this tab) or ttPollState (remote device)
            document.getElementById('ttTrack').innerText = name;
            ttHighlightPlaying(uri);
            setTimeout(ttPollState, 1500);
        }

        function ttHighlightPlaying(uri) {
            if (!uri) return;
            document.querySelectorAll('.tt-tl-row').forEach(row => row.classList.remove('bg-emerald-500/15', 'text-emerald-400'));
            const idx = TT.trackUris.indexOf(uri);
            if (idx >= 0) {
                const row = document.querySelectorAll('.tt-tl-row')[idx];
                if (row) row.classList.add('bg-emerald-500/15');
            }
        }


        function ttRemoteTransport(action) {
            // Remote Connect device: the Web Playback SDK only controls its own device
            return fetch(`${TT_PREFIX}/api/turntable/transport`, {
                method: 'POST', headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ action, device_id: TT.activeDeviceId })
            }).then(() => setTimeout(ttPollState, 800));
        }
        function ttTogglePlay() {
            if (TT.activeDeviceId) return ttRemoteTransport('toggle');
            if (TT.player) TT.player.togglePlay();
        }
        function ttNext() {
            if (TT.activeDeviceId) return ttRemoteTransport('next');
            if (TT.player) TT.player.nextTrack();
        }
        function ttPrevious() {
            if (TT.activeDeviceId) return ttRemoteTransport('previous');
            if (TT.player) TT.player.previousTrack();
        }
        function ttActive() { return Boolean(TT.lastState && !TT.lastState.paused); }


        document.addEventListener('click', e => {
            if (!e.target.closest('#ttDeviceMenu') && !e.target.closest('[onclick="ttDevicesMenu()"]'))
                document.getElementById('ttDeviceMenu').classList.add('hidden');
        });

        async function ttDevicesMenu() {
            const menu = document.getElementById('ttDeviceMenu');
            if (!menu.classList.contains('hidden')) { menu.classList.add('hidden'); return; }
            menu.classList.remove('hidden');
            menu.innerHTML = '<p class="px-3 py-2 text-[11px] text-gray-500">Looking for devices…</p>';
            try {
                const res = await fetch(`${TT_PREFIX}/api/turntable/devices`);
                const data = await res.json();
                if (!data.devices || !data.devices.length) {
                    menu.innerHTML = '<p class="px-3 py-2 text-[11px] text-gray-500">No active devices — open Spotify somewhere first.</p>';
                    return;
                }
                menu.innerHTML = data.devices.map(d => {
                    // Some devices (e.g. AVRs) report their id as name — show type instead
                    const label = (!d.name || d.name === d.id || /^[0-9a-f]{16,}/i.test(d.name)) ? `Unknown ${d.type || 'device'}` : d.name;
                    const isThisTab = d.id === TT.deviceId;
                    return `
                    <button onclick="ttTransfer('${d.id}')" class="w-full text-left px-3 py-2 text-xs hover:bg-white/5 flex justify-between gap-2">
                        <span class="truncate ${d.is_active ? 'text-emerald-400 font-bold' : 'text-gray-300'}">${label}${isThisTab ? ' (this tab)' : ''}</span>
                        <span class="text-[10px] text-gray-500 uppercase shrink-0">${d.type}</span>
                    </button>`;
                }).join('');
            } catch { menu.innerHTML = '<p class="px-3 py-2 text-[11px] text-gray-500">Could not load devices.</p>'; }
        }

        async function ttTransfer(deviceId) {
            document.getElementById('ttDeviceMenu').classList.add('hidden');
            await fetch(`${TT_PREFIX}/api/turntable/devices`, {
                method: 'POST', headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ device_id: deviceId })
            });
            // Playback moved off the browser device; the Web Playback SDK stops reporting state,
            // so poll /turntable/state until this tab is the active device again
            TT.activeDeviceId = deviceId === TT.deviceId ? null : deviceId;
            if (TT.activeDeviceId) {
                ttPollState();
                if (!TT.stateTimer) TT.stateTimer = setInterval(ttPollState, 5000);
            } else {
                clearInterval(TT.stateTimer); TT.stateTimer = null;
            }
        }

        async function ttPollState() {
            if (!TT.activeDeviceId) return;
            try {
                const res = await fetch(`${TT_PREFIX}/api/turntable/state`);
                const s = await res.json();
                if (!s || !s.name) return;
                TT.remoteDurationMs = s.duration_ms;
                document.getElementById('ttTrack').innerText = s.name;
                document.getElementById('ttArtist').innerText = s.artist;
                if (s.art) document.getElementById('ttLabelArt').src = s.art;
                document.getElementById('ttProgress').style.width = `${s.duration_ms ? (s.position_ms / s.duration_ms) * 100 : 0}%`;
                document.getElementById('ttElapsed').innerText = fmtSecs(s.position_ms);
                document.getElementById('ttDuration').innerText = fmtSecs(s.duration_ms);
                document.getElementById('ttPlayIcon').innerText = s.playing ? '❚❚' : '▶';
                document.getElementById('ttLabelArt').style.animation = s.playing ? 'ttspin 1.8s linear infinite' : 'none';
                ttHighlightPlaying(s.uri);
            } catch {}
        }

        function ttHideBar() {
            // Closing the bar is a stop, not a hide-behind-your-back — but only for this tab's
            // device; remote playback (WiiM etc.) keeps going, Spotify-style
            if (TT.player && !TT.activeDeviceId) TT.player.pause();
            clearInterval(TT.stateTimer); TT.stateTimer = null;
            const bar = document.getElementById('turntableBar');
            bar.classList.add('-translate-y-40', 'opacity-0', 'pointer-events-none');
        }
        function ttSeek(event) {
            const rect = event.currentTarget.getBoundingClientRect();
            const ratio = Math.min(1, Math.max(0, (event.clientX - rect.left) / rect.width));
            if (TT.activeDeviceId) {
                const pos = TT.remoteDurationMs ? Math.floor(ratio * TT.remoteDurationMs) : 0;
                if (!pos) return;
                fetch(`${TT_PREFIX}/api/turntable/transport`, {
                    method: 'POST', headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ action: 'seek', device_id: TT.activeDeviceId, position_ms: pos })
                }).then(() => setTimeout(ttPollState, 800));
                return;
            }
            if (!TT.player || !TT.lastState || !TT.lastState.duration) return;
            TT.player.seek(Math.floor(ratio * TT.lastState.duration));
        }

