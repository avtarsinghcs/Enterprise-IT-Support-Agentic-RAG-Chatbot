/* =========================================================
   Enterprise IT Copilot — frontend logic
   ========================================================= */
(() => {
    'use strict';

    const $ = (id) => document.getElementById(id);

    const chat = $('chat');
    const form = $('chatForm');
    const question = $('question');
    const sendBtn = $('sendBtn');
    const charCount = $('charCount');
    const trace = $('trace');
    const sourceUsed = $('sourceUsed');
    const statusText = $('statusText');
    const statusDot = document.querySelector('.topbar .status-dot');
    const workflow = $('workflow');

    const stats = { q: 0, kb: 0, web: 0 };
    let busy = false;
    let conversationId = null;
    let userKbNamespace = null;
    let userUploadedFiles = [];

    try {
        userKbNamespace = localStorage.getItem('itc-user-ns') || null;
        userUploadedFiles = JSON.parse(localStorage.getItem('itc-user-files') || '[]');
    } catch { /* ignore */ }

    /* ---------------- Utilities ---------------- */
    const escapeHtml = (s = '') =>
        String(s).replace(/[&<>'"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', "'": '&#39;', '"': '&quot;' }[c]));

    const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

    function toast(msg, icon = '✨', ms = 2600) {
        const el = document.createElement('div');
        el.className = 'toast';
        el.innerHTML = `<span>${icon}</span><span>${escapeHtml(msg)}</span>`;
        $('toastStack').appendChild(el);
        setTimeout(() => { el.classList.add('out'); setTimeout(() => el.remove(), 320); }, ms);
    }

    /* ---------------- Safe mini-markdown ---------------- */
    function inlineMd(s) {
        // s is already HTML-escaped
        return s
            .replace(/`([^`]+)`/g, '<code>$1</code>')
            .replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>')
            .replace(/__([^_]+)__/g, '<strong>$1</strong>')
            .replace(/(^|[^*])\*([^*\n]+)\*(?!\*)/g, '$1<em>$2</em>')
            .replace(/\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g, '<a href="$2" target="_blank" rel="noopener noreferrer">$1</a>')
            .replace(/(^|[\s(])(https?:\/\/[^\s<)]+)/g, '$1<a href="$2" target="_blank" rel="noopener noreferrer">$2</a>');
    }

    function renderMarkdown(src = '') {
        const lines = escapeHtml(src).replace(/\r\n/g, '\n').split('\n');
        const out = [];
        let i = 0;

        while (i < lines.length) {
            let line = lines[i];

            // fenced code block
            if (/^```/.test(line.trim())) {
                const buf = [];
                i++;
                while (i < lines.length && !/^```/.test(lines[i].trim())) { buf.push(lines[i]); i++; }
                i++;
                out.push(`<pre><code>${buf.join('\n')}</code></pre>`);
                continue;
            }

            // table
            if (/^\s*\|.*\|\s*$/.test(line) && i + 1 < lines.length && /^\s*\|?\s*:?-{2,}/.test(lines[i + 1])) {
                const row = (l) => l.trim().replace(/^\||\|$/g, '').split('|').map((c) => inlineMd(c.trim()));
                const head = row(line);
                i += 2;
                const body = [];
                while (i < lines.length && /^\s*\|.*\|\s*$/.test(lines[i])) { body.push(row(lines[i])); i++; }
                out.push(
                    `<table><thead><tr>${head.map((h) => `<th>${h}</th>`).join('')}</tr></thead><tbody>` +
                    body.map((r) => `<tr>${r.map((c) => `<td>${c}</td>`).join('')}</tr>`).join('') +
                    '</tbody></table>'
                );
                continue;
            }

            // headings
            const h = line.match(/^(#{1,4})\s+(.*)$/);
            if (h) { out.push(`<h${h[1].length}>${inlineMd(h[2])}</h${h[1].length}>`); i++; continue; }

            // horizontal rule
            if (/^\s*(-{3,}|\*{3,}|_{3,})\s*$/.test(line)) { out.push('<hr>'); i++; continue; }

            // unordered list
            if (/^\s*[-*•]\s+/.test(line)) {
                const items = [];
                while (i < lines.length && /^\s*[-*•]\s+/.test(lines[i])) { items.push(lines[i].replace(/^\s*[-*•]\s+/, '')); i++; }
                out.push(`<ul>${items.map((t) => `<li>${inlineMd(t)}</li>`).join('')}</ul>`);
                continue;
            }

            // ordered list
            if (/^\s*\d+[.)]\s+/.test(line)) {
                const items = [];
                while (i < lines.length && (/^\s*\d+[.)]\s+/.test(lines[i]) || /^\s{2,}[-*•]\s+/.test(lines[i]))) {
                    items.push(lines[i].replace(/^\s*\d+[.)]\s+/, '').replace(/^\s{2,}[-*•]\s+/, '— '));
                    i++;
                }
                out.push(`<ol>${items.map((t) => `<li>${inlineMd(t)}</li>`).join('')}</ol>`);
                continue;
            }

            // blank
            if (!line.trim()) { i++; continue; }

            // paragraph
            const para = [line];
            i++;
            while (i < lines.length && lines[i].trim() && !/^(#{1,4}\s|```|\s*[-*•]\s+|\s*\d+[.)]\s+|\s*\|)/.test(lines[i])) {
                para.push(lines[i]); i++;
            }
            out.push(`<p>${inlineMd(para.join('<br>'))}</p>`);
        }
        return out.join('');
    }

    /* ---------------- Source helpers ---------------- */
    const SOURCE_META = {
        user_kb: { cls: 'kb', label: 'Your Uploaded Data', icon: '📂' },
        private_kb: { cls: 'kb', label: 'Singh Company KB', icon: '🔒' },
        web_search: { cls: 'web', label: 'Web search', icon: '🌐' },
        web: { cls: 'web', label: 'Web search', icon: '🌐' },
        direct: { cls: 'direct', label: 'Direct reply', icon: '💬' },
        pending_approval: { cls: 'hitl', label: 'Pending Approval (HITL)', icon: '⏳' },
        guardrail_blocked: { cls: 'blocked', label: 'Guardrail Blocked', icon: '🛡️' },
        insufficient_evidence: { cls: 'none', label: 'Not enough evidence', icon: '⚠️' },
    };
    const sourceMeta = (s) => SOURCE_META[s] || { cls: 'none', label: s || 'Unknown', icon: '•' };

    /* ---------------- Messages ---------------- */
    function hideHero() {
        const hero = $('hero');
        if (hero) hero.remove();
    }

    function scrollToBottom() {
        requestAnimationFrame(() => { chat.scrollTop = chat.scrollHeight; });
    }

    function addUserMessage(text) {
        hideHero();
        const el = document.createElement('div');
        el.className = 'message user';
        el.innerHTML = `
            <div class="story-ring xs"><div class="avatar-inner">You</div></div>
            <div class="bubble">${escapeHtml(text).replace(/\n/g, '<br>')}</div>`;
        chat.appendChild(el);
        scrollToBottom();
    }

    function addTyping() {
        const el = document.createElement('div');
        el.className = 'message assistant';
        el.id = 'typingMsg';
        el.innerHTML = `
            <div class="story-ring xs"><div class="avatar-inner">AI</div></div>
            <div class="bubble"><span class="typing"><span></span><span></span><span></span></span><span class="typing-label" id="typingLabel">Routing your question…</span></div>`;
        chat.appendChild(el);
        scrollToBottom();
        return el;
    }

    function addAssistantMessage(text, source = '', citations = [], isError = false, latencyMs = 0) {
        const el = document.createElement('div');
        el.className = 'message assistant';

        let meta = '';
        if (!isError) {
            const m = sourceMeta(source);
            const seen = new Set();
            const cites = (citations || []).filter((c) => {
                const key = c.url || c.title;
                if (!key || seen.has(key)) return false;
                seen.add(key);
                return true;
            }).slice(0, 6).map((c) => {
                const title = escapeHtml((c.title || c.url || '').split(/[\\/]/).pop());
                return c.url
                    ? `<a class="cite" href="${escapeHtml(c.url)}" target="_blank" rel="noopener noreferrer" title="${escapeHtml(c.url)}"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round"><path d="M10 14a5 5 0 0 0 7 0l3-3a5 5 0 0 0-7-7l-1 1"/><path d="M14 10a5 5 0 0 0-7 0l-3 3a5 5 0 0 0 7 7l1-1"/></svg>${title}</a>`
                    : `<span class="cite" title="${title}"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round"><path d="M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8z"/><path d="M14 3v5h5"/></svg>${title}</span>`;
            }).join('');
            const latHtml = latencyMs ? `<span class="latency-tag">${Math.round(latencyMs)} ms</span>` : '';

            meta = `
                <div class="bubble-meta">
                    <span class="src-tag ${m.cls}">${m.icon} ${escapeHtml(m.label)}</span>
                    ${latHtml}
                    ${cites}
                    <div class="msg-actions">
                        <button type="button" class="like-btn" title="Helpful"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linejoin="round"><path d="M12 21s-7.5-4.6-9.5-9.3C1 8 3.4 4.5 7 4.5c2 0 3.6 1.1 5 3 1.4-1.9 3-3 5-3 3.6 0 6 3.5 4.5 7.2C19.5 16.4 12 21 12 21z"/></svg></button>
                        <button type="button" class="copy-btn" title="Copy"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><rect x="9" y="9" width="12" height="12" rx="2.5"/><path d="M5 15V5a2 2 0 0 1 2-2h10"/></svg></button>
                    </div>
                </div>`;
        }

        el.innerHTML = `
            <div class="story-ring xs"><div class="avatar-inner">AI</div></div>
            <div class="bubble ${isError ? 'error-bubble' : ''}">${isError ? escapeHtml(text) : renderMarkdown(text)}${meta}</div>`;

        const copy = el.querySelector('.copy-btn');
        if (copy) copy.addEventListener('click', async () => {
            try { await navigator.clipboard.writeText(text); toast('Answer copied', '📋'); }
            catch { toast('Copy failed', '⚠️'); }
        });
        const like = el.querySelector('.like-btn');
        if (like) like.addEventListener('click', async () => {
            like.classList.toggle('liked');
            if (like.classList.contains('liked')) {
                toast('Feedback saved!', '❤️');
                try {
                    await fetch('/api/feedback', {
                        method: 'POST',
                        headers: { 'Content-Type': 'application/json' },
                        body: JSON.stringify({ conversation_id: conversationId || '', rating: 1, note: 'helpful' }),
                    });
                } catch { /* ignore */ }
            }
        });

        chat.appendChild(el);
        scrollToBottom();
    }

    /* ---------------- Trace + workflow ---------------- */
    function stepFromTrace(t = '') {
        const s = t.toLowerCase();
        if (s.includes('input guardrail') || s.includes('hitl')) return 'guard';
        if (s.startsWith('router')) return 'route';
        if (s.includes('kb retrieval')) return 'retrieve';
        if (s.includes('evidence grade')) return 'grade';
        if (s.includes('web fallback')) return 'web';
        if (s.includes('answer generation') || s.includes('direct response') || s.includes('output guardrail') || s.startsWith('stopped')) return 'answer';
        return null;
    }

    function setWorkflow(state = {}) {
        workflow.querySelectorAll('li').forEach((li) => {
            li.classList.remove('active', 'done', 'skipped');
            const st = state[li.dataset.step];
            if (st) li.classList.add(st);
        });
    }

    function traceItemHtml(text, idx, running = false) {
        const [title, ...rest] = String(text).split('→');
        const value = rest.join('→').trim();
        const v = value.toLowerCase();
        const tone = v === 'good' ? 'good' : v === 'weak' ? 'weak' : '';
        return `<div class="trace-item ${tone} ${running ? 'running' : ''}">
            <span class="t-num">${running ? '…' : idx}</span>
            <div class="t-body"><span class="t-title">${escapeHtml(title.trim())}</span>${value ? `<span class="t-value">${escapeHtml(value)}</span>` : ''}</div>
        </div>`;
    }

    let thinkingTimer = null;
    function startThinking() {
        const phases = [
            ['route', 'Routing your question…'],
            ['retrieve', 'Searching the private knowledge base…'],
            ['grade', 'Grading the evidence…'],
            ['answer', 'Writing a grounded answer…'],
        ];
        let p = 0;
        trace.innerHTML = traceItemHtml('Running LangGraph workflow', 0, true);
        const tick = () => {
            const [step, label] = phases[Math.min(p, phases.length - 1)];
            const st = {};
            phases.forEach(([s], i) => { if (i < p) st[s] = 'done'; });
            st[step] = 'active';
            setWorkflow(st);
            const lbl = $('typingLabel');
            if (lbl) lbl.textContent = label;
            p++;
        };
        tick();
        thinkingTimer = setInterval(tick, 1700);
    }
    function stopThinking() { clearInterval(thinkingTimer); thinkingTimer = null; }

    async function revealTrace(items = []) {
        trace.innerHTML = '';
        if (!items.length) {
            trace.innerHTML = '<div class="empty"><div class="empty-icon">🫥</div><span>No trace returned.</span></div>';
            return;
        }
        const state = {};
        for (let i = 0; i < items.length; i++) {
            const step = stepFromTrace(items[i]);
            Object.keys(state).forEach((k) => { if (state[k] === 'active') state[k] = 'done'; });
            if (step) state[step] = 'active';
            setWorkflow(state);
            trace.insertAdjacentHTML('beforeend', traceItemHtml(items[i], i + 1));
            trace.scrollTop = trace.scrollHeight;
            await sleep(180);
        }
        Object.keys(state).forEach((k) => { state[k] = 'done'; });
        workflow.querySelectorAll('li').forEach((li) => { if (!state[li.dataset.step]) state[li.dataset.step] = 'skipped'; });
        setWorkflow(state);
    }

    function setBusy(on) {
        busy = on;
        sendBtn.disabled = on;
        sendBtn.classList.toggle('loading', on);
        statusDot.classList.toggle('busy', on);
        statusText.textContent = on ? 'Thinking…' : 'Online · Private KB first';
    }

    function updateStats(source) {
        stats.q++;
        if (source === 'private_kb' || source === 'user_kb') stats.kb++;
        if (source === 'web_search' || source === 'web') stats.web++;
        $('statQueries').textContent = stats.q;
        $('statKb').textContent = stats.kb;
        $('statWeb').textContent = stats.web;
    }

    /* ---------------- Ask ---------------- */
    async function askAgent(q) {
        if (busy || !q) return;
        addUserMessage(q);
        question.value = '';
        autoGrow();
        setBusy(true);
        sourceUsed.textContent = 'Running…';
        const typing = addTyping();
        startThinking();

        try {
            const res = await fetch('/api/chat', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    question: q,
                    conversation_id: conversationId,
                    kb_namespace: userKbNamespace || '',
                }),
            });
            let data = {};
            try { data = await res.json(); } catch { /* ignore */ }
            if (!res.ok) throw new Error(data.detail || `Request failed (${res.status})`);
            if (data.conversation_id) conversationId = data.conversation_id;

            stopThinking();
            typing.remove();
            addAssistantMessage(data.answer || '', data.source_used, data.citations || [], false, data.latency_ms || 0);
            await revealTrace(data.trace || []);
            sourceUsed.textContent = sourceMeta(data.source_used).label;
            updateStats(data.source_used);
        } catch (e) {
            stopThinking();
            typing.remove();
            addAssistantMessage(e.message, '', [], true);
            trace.innerHTML = traceItemHtml(`Request failed → ${e.message}`, '!');
            setWorkflow({});
            sourceUsed.textContent = 'Error';
        } finally {
            setBusy(false);
            question.focus();
        }
    }

    /* ---------------- Composer ---------------- */
    function autoGrow() {
        question.style.height = 'auto';
        question.style.height = Math.min(question.scrollHeight, 200) + 'px';
        charCount.textContent = `${question.value.length} / 3000`;
    }
    question.addEventListener('input', autoGrow);
    question.addEventListener('keydown', (e) => {
        if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) {
            e.preventDefault();
            form.requestSubmit();
        }
    });
    form.addEventListener('submit', (e) => {
        e.preventDefault();
        const q = question.value.trim();
        if (q.length < 2) { toast('Type a little more…', '✍️'); return; }
        askAgent(q);
    });

    function bindSuggestions() {
        document.querySelectorAll('.example').forEach((b) =>
            b.addEventListener('click', () => {
                const q = (b.querySelector('.sug-q')?.textContent || b.textContent).trim();
                askAgent(q);
            })
        );
    }
    bindSuggestions();

    /* ---------------- New chat ---------------- */
    const heroTemplate = $('hero') ? $('hero').outerHTML : '';
    $('newChatBtn').addEventListener('click', () => {
        if (busy) return;
        conversationId = null;
        chat.innerHTML = heroTemplate;
        bindSuggestions();
        trace.innerHTML = '<div class="empty"><div class="empty-icon">✨</div><span>Ask a question to watch the agent think.</span></div>';
        sourceUsed.textContent = '—';
        setWorkflow({});
        closePanels();
        question.focus();
    });

    /* ---------------- Theme ---------------- */
    const root = document.documentElement;
    const themeLabel = document.querySelector('.theme-label');
    function applyTheme(t) {
        root.dataset.theme = t;
        themeLabel.textContent = t === 'dark' ? 'Dark' : 'Light';
        document.querySelector('meta[name="theme-color"]').setAttribute('content', t === 'dark' ? '#0b0b12' : '#fafafa');
        try { localStorage.setItem('itc-theme', t); } catch { /* ignore */ }
    }
    let savedTheme = 'dark';
    try { savedTheme = localStorage.getItem('itc-theme') || (matchMedia('(prefers-color-scheme: light)').matches ? 'light' : 'dark'); } catch { /* ignore */ }
    applyTheme(savedTheme);
    $('themeToggle').addEventListener('click', () => applyTheme(root.dataset.theme === 'dark' ? 'light' : 'dark'));

    /* ---------------- Mobile panels ---------------- */
    const sidebar = $('sidebar');
    const tracePanel = $('tracePanel');
    const scrim = $('scrim');
    function closePanels() {
        sidebar.classList.remove('open');
        tracePanel.classList.remove('open');
        scrim.classList.remove('show');
    }
    $('toggleSidebar').addEventListener('click', () => { sidebar.classList.add('open'); scrim.classList.add('show'); });
    $('toggleTrace').addEventListener('click', () => {
        if (window.innerWidth > 1080) { toast('Agent trace is shown on the right →', '📡'); return; }
        tracePanel.classList.add('open'); scrim.classList.add('show');
    });
    $('closeTrace').addEventListener('click', closePanels);
    scrim.addEventListener('click', closePanels);

    /* =========================================================
       Knowledge Base, Multimodal Multi-File Upload, HITL & Observability
       ========================================================= */
    const adminModal = $('adminModal');
    const adminModalSub = $('adminModalSub');
    const uploadStatus = $('uploadStatus');
    const uploadBtn = $('uploadBtn');
    const fileInput = $('fileInput');
    const dropzone = $('dropzone');
    const progress = $('uploadProgress');
    const kbScopePill = $('kbScopePill');

    function setStatus(el, msg, tone = '') {
        el.textContent = msg;
        el.classList.remove('ok', 'err');
        if (tone) el.classList.add(tone);
    }

    function refreshKbScopeUI() {
        const bar = $('uploadedFilesBar');
        const list = $('uploadedFilesList');
        if (userKbNamespace && userUploadedFiles.length) {
            kbScopePill.innerHTML = `<span>Your Data (${userUploadedFiles.length} file${userUploadedFiles.length > 1 ? 's' : ''})</span>`;
            adminModalSub.textContent = `Answering strictly from your ${userUploadedFiles.length} uploaded file(s)`;
            statusText.textContent = 'Online · Your uploaded data only';
            bar.classList.remove('hidden');
            list.innerHTML = userUploadedFiles.map((f) =>
                `<div class="obs-row"><span>${escapeHtml(f.file)}</span><code>${f.chunks} chunks</code></div>`
            ).join('');
        } else {
            kbScopePill.innerHTML = '<span>Singh Company KB</span>';
            adminModalSub.textContent = 'Using Singh Company sample KB (upload files to switch to your own data)';
            statusText.textContent = 'Online · Singh Company KB';
            bar.classList.add('hidden');
        }
    }
    refreshKbScopeUI();

    function switchAdminTab(tab) {
        document.querySelectorAll('.admin-tab').forEach((b) => b.classList.toggle('active', b.dataset.tab === tab));
        $('tabUpload').classList.toggle('hidden', tab !== 'upload');
        $('tabApprovals').classList.toggle('hidden', tab !== 'approvals');
        $('tabObservability').classList.toggle('hidden', tab !== 'observability');
        if (tab === 'approvals') loadApprovals();
        if (tab === 'observability') loadObservability();
    }

    document.querySelectorAll('.admin-tab').forEach((btn) => {
        btn.addEventListener('click', () => switchAdminTab(btn.dataset.tab));
    });

    async function loadApprovals() {
        const list = $('approvalsList');
        list.innerHTML = '<div class="muted">Loading approvals…</div>';
        try {
            const r = await fetch('/api/approvals');
            const d = await r.json();
            if (!r.ok) throw new Error(d.detail || 'Failed to load approvals');
            const items = d.approvals || [];
            const pendingCount = items.filter((a) => a.status === 'pending').length;
            const badge = $('pendingBadge');
            badge.textContent = pendingCount;
            badge.classList.toggle('hidden', pendingCount === 0);

            if (!items.length) {
                list.innerHTML = '<div class="muted">No approval requests yet.</div>';
                return;
            }
            list.innerHTML = items.map((a) => `
                <div class="approval-card">
                    <div class="approval-top">
                        <strong>${escapeHtml(a.reason)}</strong>
                        <span class="approval-status ${escapeHtml(a.status)}">${escapeHtml(a.status)}</span>
                    </div>
                    <div>${escapeHtml(a.question)}</div>
                    <small class="muted">ID: ${escapeHtml(a.id.slice(0, 8))} · ${escapeHtml(a.created_at.replace('T', ' ').slice(0, 19))} UTC</small>
                    ${a.status === 'pending' ? `
                        <div class="approval-actions">
                            <button type="button" class="btn-approve" data-id="${escapeHtml(a.id)}" data-approve="true">✓ Approve</button>
                            <button type="button" class="btn-reject" data-id="${escapeHtml(a.id)}" data-approve="false">✕ Reject</button>
                        </div>` : `<small class="muted">Reviewed by ${escapeHtml(a.reviewer || 'reviewer')}</small>`}
                </div>
            `).join('');

            list.querySelectorAll('.btn-approve, .btn-reject').forEach((btn) => {
                btn.addEventListener('click', async () => {
                    const approve = btn.dataset.approve === 'true';
                    btn.disabled = true;
                    try {
                        const res = await fetch(`/api/approvals/${btn.dataset.id}/decision`, {
                            method: 'POST',
                            headers: { 'Content-Type': 'application/json' },
                            body: JSON.stringify({ approve }),
                        });
                        if (!res.ok) throw new Error('Decision failed');
                        toast(approve ? 'Request approved (recorded)' : 'Request rejected', approve ? '✅' : '🛑');
                        loadApprovals();
                    } catch (e) { toast(e.message, '⚠️'); btn.disabled = false; }
                });
            });
        } catch (err) {
            list.innerHTML = `<div class="upload-status err">${escapeHtml(err.message)}</div>`;
        }
    }

    async function loadObservability() {
        const box = $('obsContent');
        box.innerHTML = '<div class="muted">Loading metrics…</div>';
        try {
            const r = await fetch('/api/admin/observability');
            const d = await r.json();
            if (!r.ok) throw new Error(d.detail || 'Failed to load metrics');
            const guardTotal = (d.guardrails || []).reduce((acc, x) => acc + x.count, 0);
            const nodeRows = (d.node_latencies || []).map((n) =>
                `<div class="obs-row"><code>${escapeHtml(n.span)}</code><span>${n.avg_ms} ms (${n.calls}×)</span></div>`
            ).join('') || '<div class="muted">No spans yet.</div>';
            const guardRows = (d.guardrails || []).map((g) =>
                `<div class="obs-row"><code>${escapeHtml(g.action)}</code><span>${g.count}</span></div>`
            ).join('') || '<div class="muted">No guardrail blocks recorded.</div>';

            box.innerHTML = `
                <div class="obs-grid">
                    <div class="obs-kpi"><b>${d.total_queries}</b><small>Total queries</small></div>
                    <div class="obs-kpi"><b>${d.avg_latency_ms} ms</b><small>Avg latency</small></div>
                    <div class="obs-kpi"><b>${guardTotal}</b><small>Guardrail blocks</small></div>
                    <div class="obs-kpi"><b>${d.memory?.conversations || 0}</b><small>Conversations (${d.memory?.messages || 0} msgs)</small></div>
                </div>
                <div class="obs-block"><h4>Node Latencies (Avg)</h4>${nodeRows}</div>
                <div class="obs-block"><h4>Guardrail Events</h4>${guardRows}</div>
            `;
        } catch (err) {
            box.innerHTML = `<div class="upload-status err">${escapeHtml(err.message)}</div>`;
        }
    }

    $('refreshApprovals').addEventListener('click', loadApprovals);
    $('refreshObs').addEventListener('click', loadObservability);

    function openAdmin() {
        setStatus(uploadStatus, '');
        refreshKbScopeUI();
        loadApprovals();
        adminModal.classList.remove('hidden');
    }
    function closeAdmin() { adminModal.classList.add('hidden'); }

    $('openAdmin').addEventListener('click', () => { closePanels(); openAdmin(); });
    $('closeAdmin').addEventListener('click', closeAdmin);
    adminModal.addEventListener('click', (e) => { if (e.target === adminModal) closeAdmin(); });
    document.addEventListener('keydown', (e) => {
        if (e.key === 'Escape') { if (!adminModal.classList.contains('hidden')) closeAdmin(); else closePanels(); }
    });

    function resetDropzone() {
        fileInput.value = '';
        dropzone.classList.remove('has-file');
        $('dzTitle').textContent = 'Drop documents, policies, or chart images';
        $('dzSub').textContent = 'Select multiple files · PDF, DOCX, TXT, MD, PNG, JPG, WEBP';
    }

    function showFiles(fileList) {
        const arr = Array.from(fileList || []);
        if (!arr.length) { resetDropzone(); return; }
        dropzone.classList.add('has-file');
        const totalKb = (arr.reduce((s, f) => s + f.size, 0) / 1024).toFixed(1);
        $('dzTitle').textContent = arr.length === 1 ? arr[0].name : `${arr.length} files selected`;
        $('dzSub').textContent = `${arr.map((f) => f.name).slice(0, 3).join(', ')}${arr.length > 3 ? '…' : ''} (${totalKb} KB)`;
    }

    fileInput.addEventListener('change', () => showFiles(fileInput.files));
    ['dragenter', 'dragover'].forEach((ev) => dropzone.addEventListener(ev, (e) => { e.preventDefault(); dropzone.classList.add('drag'); }));
    ['dragleave', 'drop'].forEach((ev) => dropzone.addEventListener(ev, (e) => { e.preventDefault(); dropzone.classList.remove('drag'); }));
    dropzone.addEventListener('drop', (e) => {
        const dropped = Array.from(e.dataTransfer.files || []);
        if (!dropped.length) return;
        const dt = new DataTransfer();
        dropped.forEach((f) => dt.items.add(f));
        fileInput.files = dt.files;
        showFiles(dt.files);
    });

    $('resetKbBtn').addEventListener('click', () => {
        userKbNamespace = null;
        userUploadedFiles = [];
        conversationId = null;
        try { localStorage.removeItem('itc-user-ns'); localStorage.removeItem('itc-user-files'); } catch { /* ignore */ }
        refreshKbScopeUI();
        toast('Switched back to Singh Company Sample KB', '🏢');
    });

    uploadBtn.addEventListener('click', async () => {
        const selected = Array.from(fileInput.files || []);
        if (!selected.length) { setStatus(uploadStatus, 'Choose one or more files first.', 'err'); return; }
        if (selected.some((f) => f.size > 10 * 1024 * 1024)) {
            setStatus(uploadStatus, 'Each file must be 10 MB or smaller.', 'err');
            return;
        }

        uploadBtn.disabled = true;
        uploadBtn.classList.add('loading');
        progress.classList.remove('hidden');
        setStatus(uploadStatus, `Scanning & analyzing ${selected.length} file(s) (including charts/images)…`);

        const fd = new FormData();
        selected.forEach((f) => fd.append('files', f));
        if (userKbNamespace) fd.append('kb_namespace', userKbNamespace);

        try {
            const r = await fetch('/api/ingest', { method: 'POST', body: fd });
            let d = {};
            try { d = await r.json(); } catch { /* ignore */ }
            if (!r.ok) throw new Error(d.detail || 'Upload failed');

            userKbNamespace = d.namespace;
            userUploadedFiles = [...userUploadedFiles, ...(d.files || [])];
            conversationId = null;
            try {
                localStorage.setItem('itc-user-ns', userKbNamespace);
                localStorage.setItem('itc-user-files', JSON.stringify(userUploadedFiles));
            } catch { /* ignore */ }

            refreshKbScopeUI();
            setStatus(uploadStatus, `✓ Indexed ${d.files.length} file(s) (${d.total_chunks} chunks). Chatbot now answers strictly from your data!`, 'ok');
            toast('Your files are live — chatting with your data only', '📚');
            resetDropzone();
        } catch (e) {
            setStatus(uploadStatus, e.message, 'err');
        } finally {
            uploadBtn.disabled = false;
            uploadBtn.classList.remove('loading');
            progress.classList.add('hidden');
        }
    });

    autoGrow();
    question.focus();
})();
