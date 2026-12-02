/* Project author: Oluwamayowa — accessible documentation navigation and search */
(function () {
  'use strict';
  const inputs = Array.from(document.querySelectorAll('[data-doc-search-input]'));
  const indexNode = document.getElementById('docs-index-data');
  let articles = [];
  try { articles = JSON.parse(indexNode ? indexNode.textContent : '[]'); } catch (_) { articles = []; }
  const indexUrl = window.location.pathname.replace(/\/documentation(?:\/[^/]*)?\/?$/, '/documentation');
  const href = slug => indexUrl + '/' + encodeURIComponent(slug);
  const norm = value => String(value || '').toLowerCase().trim();

  inputs.forEach(input => {
    const wrap = input.closest('[data-docs-search-wrap]');
    const panel = wrap && wrap.querySelector('.docs-search-results');
    if (!panel) return;
    function render() {
      const query = norm(input.value);
      panel.replaceChildren();
      if (!query) { panel.hidden = true; input.setAttribute('aria-expanded', 'false'); return; }
      const words = query.split(/\s+/).filter(Boolean);
      const matching = articles.filter(item => words.every(w => norm(item.title + ' ' + item.description + ' ' + item.eyebrow).includes(w))).slice(0, 9);
      if (!matching.length) {
        const noResults = document.createElement('p');
        noResults.textContent = 'No matching guides. Try another keyword.';
        panel.appendChild(noResults);
      }
      matching.forEach(item => {
        const a = document.createElement('a'); a.href = href(item.slug);
        const title = document.createElement('strong'); title.textContent = item.title;
        const sub = document.createElement('span'); sub.textContent = item.description;
        a.append(title, sub); panel.appendChild(a);
      });
      panel.hidden = false; input.setAttribute('aria-expanded', 'true');
    }
    input.addEventListener('input', render);
    input.addEventListener('keydown', event => {
      if (event.key === 'Escape') { panel.hidden = true; input.setAttribute('aria-expanded', 'false'); input.blur(); }
      if (event.key === 'Enter' && !panel.hidden) { const first = panel.querySelector('a'); if (first) { event.preventDefault(); first.click(); } }
    });
    document.addEventListener('pointerdown', event => {
      if (!wrap.contains(event.target)) { panel.hidden = true; input.setAttribute('aria-expanded', 'false'); }
    });
  });

  document.addEventListener('keydown', event => {
    if (!inputs.length || event.altKey) return;
    const key = event.key.toLowerCase();
    const insideField = /INPUT|TEXTAREA|SELECT/.test(document.activeElement.tagName) || document.activeElement.isContentEditable;
    if ((!insideField && key === '/' && !event.ctrlKey && !event.metaKey) || ((event.ctrlKey || event.metaKey) && key === 'k')) {
      event.preventDefault();
      const preferred = window.innerWidth <= 850 ? inputs[inputs.length - 1] : inputs[0];
      preferred.focus();
    }
  });

  const toggle = document.getElementById('docs-nav-toggle');
  const sidebar = document.getElementById('docs-sidebar');
  if (toggle && sidebar) {
    toggle.addEventListener('click', () => {
      const active = sidebar.classList.toggle('is-open');
      toggle.setAttribute('aria-expanded', active ? 'true' : 'false');
    });
  }
  const toc = document.getElementById('docs-on-this-page');
  const sections = Array.from(document.querySelectorAll('#docs-article h2[id]'));
  if (toc) {
    sections.forEach(node => {
      const a = document.createElement('a'); a.href = '#' + encodeURIComponent(node.id);
      a.textContent = node.textContent; toc.appendChild(a);
    });
    if (sections.length && 'IntersectionObserver' in window) {
      const observer = new IntersectionObserver(entries => {
        entries.filter(e => e.isIntersecting).forEach(e => {
          toc.querySelectorAll('a').forEach(link => link.classList.toggle('is-active', link.hash === '#' + e.target.id));
        });
      }, {rootMargin:'-100px 0px -63% 0px', threshold:0});
      sections.forEach(heading => observer.observe(heading));
    }
  }
})();
