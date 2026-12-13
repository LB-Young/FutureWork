/* Render conversation Markdown, media and previews without trusting model-supplied HTML. */
(function () {
  'use strict';

  const allowedTags = new Set([
    'P', 'BR', 'H1', 'H2', 'H3', 'H4', 'H5', 'H6', 'UL', 'OL', 'LI', 'BLOCKQUOTE',
    'PRE', 'CODE', 'STRONG', 'EM', 'DEL', 'A', 'IMG', 'TABLE', 'THEAD', 'TBODY',
    'TR', 'TH', 'TD', 'HR'
  ]);
  const blockedTags = new Set(['SCRIPT', 'STYLE', 'IFRAME', 'OBJECT', 'EMBED', 'SVG', 'MATH', 'FORM', 'TEMPLATE']);
  const artifactPath = /^\/api\/v1\/artifacts\/(?:media|outputs|uploads)\/[A-Za-z0-9_.-]+$/;
  const imagePath = /\.(?:png|jpe?g|webp|gif)(?:[?#].*)?$/i;
  const videoPath = /\.(?:mp4|mov|webm)(?:[?#].*)?$/i;
  const bareArtifact = /\/api\/v1\/artifacts\/(?:media|outputs|uploads)\/[A-Za-z0-9_.-]+\.(?:png|jpe?g|webp|gif|mp4|mov|webm)/g;

  function safeUrl(raw, media = false) {
    if (!raw || typeof raw !== 'string') return null;
    const value = raw.trim();
    try {
      if (value.startsWith('/') && !value.startsWith('//')) {
        const local = new URL(value, location.origin);
        if (local.origin !== location.origin || (media && !artifactPath.test(local.pathname))) return null;
        return local.pathname + local.search + local.hash;
      }
      const parsed = new URL(value);
      if (parsed.protocol === 'https:' || (!media && parsed.protocol === 'http:')) return parsed.href;
    } catch { /* A malformed address stays plain text. */ }
    return null;
  }

  function mediaNode(url, alt) {
    if (imagePath.test(url)) {
      const image = document.createElement('img');
      image.src = url;
      image.alt = alt || '图片';
      image.loading = 'lazy';
      image.referrerPolicy = 'no-referrer';
      return image;
    }
    if (videoPath.test(url)) {
      const video = document.createElement('video');
      video.src = url;
      video.controls = true;
      video.preload = 'metadata';
      return video;
    }
    return null;
  }

  function clean(node) {
    if (node.nodeType === Node.TEXT_NODE) return document.createTextNode(node.textContent);
    if (node.nodeType !== Node.ELEMENT_NODE || blockedTags.has(node.tagName)) return document.createDocumentFragment();
    if (!allowedTags.has(node.tagName)) {
      const unwrapped = document.createDocumentFragment();
      for (const child of node.childNodes) unwrapped.append(clean(child));
      return unwrapped;
    }
    if (node.tagName === 'IMG') {
      const url = safeUrl(node.getAttribute('src'), true);
      return url && imagePath.test(url) ? mediaNode(url, node.getAttribute('alt'))
        : document.createTextNode(node.getAttribute('alt') || '图片地址不可用');
    }
    if (node.tagName === 'A') {
      const url = safeUrl(node.getAttribute('href'));
      if (!url) return document.createTextNode(node.textContent);
      const label = node.textContent.trim();
      const media = label === node.getAttribute('href') || label === url ? mediaNode(safeUrl(url, true), label) : null;
      const anchor = document.createElement('a');
      anchor.href = url;
      anchor.target = '_blank';
      anchor.rel = 'noopener noreferrer';
      if (media) anchor.append(media);
      else for (const child of node.childNodes) anchor.append(clean(child));
      return anchor;
    }
    const element = document.createElement(node.tagName.toLowerCase());
    if (node.tagName === 'CODE' && /^language-[a-z0-9_+-]+$/i.test(node.className)) {
      element.className = node.className;
    }
    for (const child of node.childNodes) element.append(clean(child));
    return element;
  }

  function embedBareArtifacts(root) {
    const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
    const candidates = [];
    while (walker.nextNode()) {
      const text = walker.currentNode;
      if (!text.parentElement?.closest('a, code, pre') && bareArtifact.test(text.textContent)) candidates.push(text);
      bareArtifact.lastIndex = 0;
    }
    for (const text of candidates) {
      const fragment = document.createDocumentFragment();
      let position = 0;
      for (const match of text.textContent.matchAll(bareArtifact)) {
        fragment.append(document.createTextNode(text.textContent.slice(position, match.index)));
        const url = safeUrl(match[0], true);
        const media = mediaNode(url, '生成的媒体');
        if (media) fragment.append(media);
        position = match.index + match[0].length;
      }
      fragment.append(document.createTextNode(text.textContent.slice(position)));
      text.replaceWith(fragment);
    }
  }

  function parsed(value) {
    const raw = String(value ?? '');
    const source = window.marked.parse(raw, { gfm: true, breaks: true });
    const tree = new DOMParser().parseFromString(source, 'text/html');
    const root = document.createElement('div');
    for (const child of tree.body.childNodes) root.append(clean(child));
    embedBareArtifacts(root);
    return root;
  }

  function render(value) {
    try { return parsed(value).innerHTML; }
    catch { return document.createTextNode(String(value ?? '')).textContent.replace(/[&<>"']/g,
      (char) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[char])).replace(/\n/g, '<br>'); }
  }

  function preview(value) {
    try {
      const root = parsed(value);
      for (const media of root.querySelectorAll('img, video')) {
        media.replaceWith(document.createTextNode(media.tagName === 'IMG' ? `[图片：${media.alt}]` : '[视频]'));
      }
      return root.textContent.replace(/\s+/g, ' ').trim();
    } catch { return String(value ?? ''); }
  }

  window.FutureWorkMessages = { render, preview };
}());
